from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from . import db, events, hub_store, ugs, workflow_schema

PASS_EVERY_S = 900
WANT_KEEP_S = 30 * 86400
WANTS_MAX = 12
REQUESTS_MAX = 20
SEARCH_LIMIT = 20
SEARCHES_MAX = 60
SEEN_MAX = 200
REASK_EVERY_S = 6 * 3600
REPLACES_MAX = 8
ITEMS_SHOWN = 8
REQUEST_TIMEOUT_S = 8
WAKE_STATUSES = ("waiting_data",)
WAKES_PER_PASS = 2
CHOSEN_WAKE_STATUSES = ("running", "waiting_data")
FP_KEY, PENDING_KEY = "ugs_reask_catalog", "ugs_reask_pending"
RUN_TITLE = "Check a member's new service"
CHOSEN_TITLE = "Switch to the member's service"
BY = "the app"
REPLACE_CATEGORIES = ("", "other", "vault", "registration", "outcomes", "data")
GENERIC = frozenset("""
api apis key keys token tokens secret secrets password passwords pass passwd pwd login logins signin signup user users
username account accounts acct client oauth oauth2 app apps credential credentials cred creds auth access bearer
seller sellers buyer buyers prod production live test testing sandbox dev developer developers portal www com net org
io co the my our and for v1 v2 v3 id ids private public partner partners new old main default
""".split())

WORDS = {
    "note": "The app found {what} listed for you that may do what this business still waits for. "
            "{It} appeared or changed after you last looked — this is newer than any note, memory or file of yours "
            "that says no such service exists: correct those.\n{services}\n{items}"
            "Weigh {it} now as skills/user-services.md says (`hcb ugs show ID`; the member's own key and building it "
            "yourselves too). If one can do the step, ask the member ONCE: `hcb ugs ask --service ID … --own-key "
            "\"Provider — what to get — URL\" --own-key-vault NAME --replaces N` — one `--replaces` per open item "
            "above that it would make unnecessary: the app closes them only if the member chooses a service. If none "
            "can, leave {them} out: `hcb ugs ask --omit ID:\"why\"`. Then continue the stage as before.",
    "note_service": "- {id} by @{owner} — matches {why}",
    "why_search": "your catalog search “{q}”",
    "why_request": "the request for “{name}” ({label})",
    "note_items": "Open items that may depend on {it}: {items}.\n",
    "item": "{label} “{title}”",
    "steer": "Read note #{nid} the app just left for you (quoted at the end of these instructions): a member's service "
             "may now do what this business waits for — weigh it and ask the member if it fits",
    "event_told": "a member's service may do what this business waits for ({ids}) — note #{nid} for the robot{now}",
    "event_told_now": ", which checks it now",
    "event_refused": "a member's service may do what this business waits for ({ids}), but the note for the robot was "
                     "refused: {why} — the app tries again later",
    "chosen_head": "The member chose {id} by @{owner} for this business (Question #{tid}).",
    "chosen_closed": "The app closed what it makes unnecessary: {items}.",
    "chosen_open": "Still open: {items}. If {id} makes one of them unnecessary too, close it: `hcb ugs replaced {id} N` "
                   "(N repeated for several) — only what it really replaces: a service that works through its "
                   "owner's account does not replace this business's own account where the business itself must "
                   "buy, sell or be paid.",
    "chosen_tail": "Switch what waited for it to the service now — scripts and collectors call it only through `hcb ugs "
                   "call {id} …` (skills/user-services.md), the data status names it as a source of kind `ugs`, and "
                   "your notes and memory say so. Then continue the stage.",
    "chosen_steer": "Read note #{nid} the app just left for you (quoted at the end of these instructions): the member "
                    "chose a member's service — switch to it now",
    "closed": "You chose {id} by @{owner} for this business in Question #{tid}: the app closed this — it is no longer "
              "needed.",
    "closed_robot": "You chose {id} by @{owner} for this business{in_q}; its robot found this is no longer needed with "
                    "it, so the app closed it.",
    "in_q": " in Question #{tid}",
    "event_closed": "Question #{tid}: the member chose {id} — the app closed {items}",
    "event_closed_robot": "the robot closed {items}: {id}, which the member chose, makes them unnecessary",
    "event_linked": "Question #{tid}: choosing {ids} there now closes {items} (the key its own-key option names)",
    "replaced_bad_id": "hcb ugs replaced ID N: ID is a service id, e.g. alice-prices",
    "replaced_nothing": "hcb ugs replaced ID N: name the open items (N, repeat) the service makes unnecessary",
    "replaced_not_chosen": "{id}: the member has not chosen it for this business — only a service the member chose "
                           "makes an item unnecessary (ask with `hcb ugs ask --service {id} … --replaces N`)",
    "replaced_done": "Closed {items}: {id} makes them unnecessary. The member sees “Closed by the app” with why.",
    "replaced_none": "Nothing was closed: {items} closed meanwhile.",
    "request_named": "Members' services that may do this are listed for you: {services}. Weigh them before the member "
                     "gets a key (skills/user-services.md): `hcb ugs ask --service ID --own-key \"Provider — what to "
                     "get — URL\" --own-key-vault {name} --replaces {tid}` — the app closes {label} only if the member "
                     "chooses a service.",
    "line_checking": "A member's service that may cover this is now listed for you ({ids}). The robot was asked to "
                     "check it (Note #{nid}) and asks you if it fits.",
    "line_question": "Question #{tid} asks whether to use {ids} instead — choosing it there closes this.",
    "replaces_head": "**If you choose a service here**, the app closes what it would make unnecessary:",
    "replaces_for": "- for {id}: {items}",
    "replaces_tail": "With your own key or “None of these”, they stay open.",
    "bad_replace": "--replaces {n}: an item's number, e.g. --replaces 412",
    "too_many_replaces": "--replaces: at most {n} items",
    "replace_missing": "--replaces {n}: this business has no item #{n}",
    "replace_closed": "--replaces {n}: #{n} is {status} already",
    "replace_list": "--replaces {n}: only a question or a checklist item",
    "replace_app": "--replaces {n}: #{n} is the app's own — it closes it itself",
    "replace_agent": "--replaces {n}: an agent opens the account of #{n} for the member now — only the member stops it",
    "replace_kind": "--replaces {n}: #{n} is about money, a portfolio or a setting — the member answers it",
    "replaces_without": "--replaces names what a service would make unnecessary: ask about a service (--service ID)",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS ugs_wants (
  business_id TEXT NOT NULL,
  q TEXT NOT NULL,
  seen_json TEXT NOT NULL DEFAULT '[]',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (business_id, q)
);
CREATE TABLE IF NOT EXISTS ugs_reask (
  business_id TEXT NOT NULL,
  service_id TEXT NOT NULL,
  root_id TEXT,
  owner_username TEXT,
  how TEXT NOT NULL,
  note_id INTEGER,
  run_id TEXT,
  items_json TEXT NOT NULL DEFAULT '[]',
  wants_json TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL,
  PRIMARY KEY (business_id, service_id)
);
CREATE INDEX IF NOT EXISTS ugs_reask_root ON ugs_reask(business_id, root_id);
""")

workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("ugs_wants", "ugs_reask") if t not in workflow_schema.BUSINESS_TABLES))

_bg: dict[str, Any] = {"thread": None, "last": 0.0}


def enabled() -> bool:
    """HCB_UGS_REASK=off: no pass (the tests run pass_once themselves)."""
    return os.environ.get("HCB_UGS_REASK", "on").strip().lower() not in ("off", "0", "false", "no")



def norm_q(q: Any) -> str:
    return " ".join(str(q or "").lower().split())[:200]


def words_of(text: Any, n: int = 2) -> list[str]:
    out = [w for w in re.split(r"[^a-z0-9]+", str(text or "").lower())
           if len(w) >= 3 and not w.isdigit() and w not in GENERIC]
    return list(dict.fromkeys(out))[:n]


def host_words(url: Any) -> list[str]:
    try:
        host = (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return []
    labels = [x for x in host.split(".")[:-1] if len(x) >= 3 and x not in GENERIC and not x.isdigit()]
    return labels[-1:]


def request_words(t: dict) -> list[str]:
    """The provider words of an open credential request: its entry's name, then its sign-up host (its links)."""
    links = t.get("links")
    links = db.jload(links, []) if isinstance(links, str) or links is None else links
    hosts = [w for x in (links or []) if isinstance(x, dict) and str(x.get("url") or "").startswith("http")
             for w in host_words(x["url"])]
    return list(dict.fromkeys([*words_of(t.get("vault_name")), *hosts]))[:2]


def _owner(e: dict) -> str:
    from . import ugs_trust
    return ugs_trust._username(e.get("owner")) or "?"


def _label(t: dict) -> str:
    from . import task_views
    return task_views.number_label(t)


def _title(t: dict, cap: int = 100) -> str:
    from . import ugs_trust
    return ugs_trust.md_plain(t.get("title"), cap)



def record_search(bid: str | None, q: Any, out: dict, run_id: str | None = None) -> None:
    """A business robot's `hcb ugs catalog --q WORDS` (ugs.py's handler): the words kept as a want with the ids the search showed (added to the ids of the same words before)."""
    words = norm_q(q)
    if not bid or not words:
        return
    try:
        ids = [s["id"] for s in (out or {}).get("services") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)]
        now = time.time()
        with db._write_lock:
            r = db.q1("SELECT seen_json FROM ugs_wants WHERE business_id=? AND q=?", (bid, words))
            if r:
                seen = list(dict.fromkeys([*(db.jload(r["seen_json"], []) or []), *ids]))[-SEEN_MAX:]
                db.x("UPDATE ugs_wants SET seen_json=?, run_id=COALESCE(?, run_id), updated_at=? WHERE business_id=? "
                     "AND q=?", (db.jdump(seen), run_id, now, bid, words))
            else:
                db.insert("ugs_wants", {"business_id": bid, "q": words, "seen_json": db.jdump(ids[:SEEN_MAX]),
                                        "run_id": run_id, "created_at": now, "updated_at": now})
    except Exception as e:
        events.emit("error", f"a catalog search could not be kept for later: {type(e).__name__}: {e}", business_id=bid)


def requests(bid: str) -> list[dict]:
    """The business's open credential requests of its robots (vault_name set)."""
    return db.q("SELECT id, business_id, list, title, vault_name, links, category, created_by, status FROM tasks "
                "WHERE business_id=? AND status='open' AND vault_name!='' AND list IN ('question','checklist') "
                "AND COALESCE(created_by, 'agent')='agent' ORDER BY id LIMIT ?", (bid, REQUESTS_MAX))


def wants(bid: str, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    out: list[dict] = []
    for r in db.q("SELECT q, seen_json FROM ugs_wants WHERE business_id=? AND updated_at>? ORDER BY updated_at DESC "
                  "LIMIT ?", (bid, now - WANT_KEEP_S, WANTS_MAX)):
        out.append({"kind": "search", "q": r["q"], "seen": set(db.jload(r["seen_json"], []) or []), "task": None})
    for t in requests(bid):
        for w in request_words(t):
            out.append({"kind": "credential", "q": w, "seen": set(), "task": t})
    return out



def catalog_entries() -> list[dict]:
    """Everything the hub's catalog of this account lists now (ugs.Refused when the hub cannot say)."""
    d = ugs._hub("GET", "/v1/ugs/catalog", params={"limit": 200}, timeout=15)
    return [s for s in d.get("services") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)]


def catalog_fingerprint(entries: list[dict] | None = None) -> str:
    """What the hub's catalog of this account says now, as one hash: each service's id, name, summary, keywords, tags, status and successor (ugs.Refused when the hub cannot say)."""
    entries = catalog_entries() if entries is None else entries
    rows = sorted([[s.get("id"), s.get("name"), s.get("summary"), s.get("keywords"), s.get("tags"), s.get("status"),
                    s.get("successor_id")] for s in entries], key=lambda x: str(x[0]))
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def search(q: str, *, timeout: float = 15) -> list[dict]:
    """The hub's own search (`GET /v1/ugs/catalog?q=`): the services it says match EVERY word (`match: all`) — a loose answer (`any`) or an older hub that does not say: none."""
    d = ugs._hub("GET", "/v1/ugs/catalog", params={"q": q[:200], "limit": SEARCH_LIMIT}, timeout=timeout)
    if d.get("match") != "all":
        return []
    return [s for s in d.get("services") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)
            and ugs.ID_RE.match(s["id"])]


def weighed(bid: str, sid: str, root: str) -> bool:
    if db.q1("SELECT 1 FROM ugs_business_services WHERE business_id=? AND (service_id IN (?, ?) OR root_id IN (?, ?)) "
             "LIMIT 1", (bid, sid, root, sid, root)):
        return True
    return bool(db.q1("SELECT 1 FROM ugs_reask WHERE business_id=? AND (service_id IN (?, ?) OR root_id IN (?, ?)) "
                      "LIMIT 1", (bid, sid, root, sid, root)))


def fresh(bid: str, e: dict) -> bool:
    from . import ugs_trust
    sid = e["id"]
    if (e.get("status") or "active") != "active" or ugs_trust.own_service(sid, e):
        return False
    return not weighed(bid, sid, ugs_trust.root_of(e, sid))


def related_items(bid: str, words: list[str], ids: list[int]) -> list[dict]:
    out: dict[int, dict] = {}
    for tid in ids:
        t = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND status='open'", (tid, bid))
        if t:
            out[t["id"]] = t
    pats = [re.compile(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", re.I) for w in words if w]
    if pats:
        for t in db.q("SELECT * FROM tasks WHERE business_id=? AND status='open' AND list IN ('question','checklist') "
                      "ORDER BY id", (bid,)):
            if t["id"] not in out and replace_problem(t, bid) is None and any(p.search(t["title"] or "") for p in pats):
                out[t["id"]] = t
    return sorted(out.values(), key=lambda t: t["id"])[:ITEMS_SHOWN]


class Spent(Exception):
    """The pass's searches (SEARCHES_MAX) are spent: the rest waits for the next pass."""


def found_for(bid: str, ws: list[dict], cache: dict[str, list[dict]], budget: list[int]) -> dict[str, dict]:
    """The services the business's wants find now: {id: {e, wants: [{kind, q, task_id}], tasks: [id]}} — only fresh ones, and for a search only ids it did not show."""
    out: dict[str, dict] = {}
    for w in ws:
        if w["q"] not in cache:
            if budget[0] <= 0:
                raise Spent
            budget[0] -= 1
            cache[w["q"]] = search(w["q"])
        for e in cache[w["q"]]:
            if e["id"] in w["seen"] or not fresh(bid, e):
                continue
            f = out.setdefault(e["id"], {"e": e, "wants": [], "tasks": []})
            f["wants"].append({"kind": w["kind"], "q": w["q"], "task_id": (w["task"] or {}).get("id"),
                               "name": (w["task"] or {}).get("vault_name")})
            if w["task"] and w["task"]["id"] not in f["tasks"]:
                f["tasks"].append(w["task"]["id"])
    return out



def _why(f: dict) -> str:
    parts: list[str] = []
    for w in f["wants"]:
        if w["kind"] == "search":
            s = WORDS["why_search"].format(q=w["q"])
        else:
            t = db.q1("SELECT id, list FROM tasks WHERE id=?", (w["task_id"],)) or {"id": w["task_id"], "list": ""}
            s = WORDS["why_request"].format(name=w["name"], label=_label(t))
        if s not in parts:
            parts.append(s)
    return ", ".join(parts[:4])


def note_text(found: dict[str, dict], items: list[dict]) -> str:
    n = len(found)
    services = "\n".join(WORDS["note_service"].format(id=sid, owner=_owner(f["e"]), why=_why(f))
                         for sid, f in found.items())
    it = "it" if n == 1 else "them"
    shown = WORDS["note_items"].format(it=it, items="; ".join(WORDS["item"].format(label=_label(t), title=_title(t))
                                                              for t in items)) if items else ""
    return WORDS["note"].format(what="a member's service" if n == 1 else f"{n} members' services",
                                It="It" if n == 1 else "They", it=it, them=it, services=services, items=shown)


def can_wake(b: dict, statuses: tuple[str, ...] = WAKE_STATUSES) -> bool:
    """The business may get a main run now: started, RUN on, of one of `statuses`, no main run at work, the supervisor not deciding on one, the robot allowance and the spend caps allow it."""
    from . import flags, orchestrator, safety
    return bool(b.get("started") and b["status"] in statuses and flags.run_on(b)) and \
        not orchestrator.main_active(b["id"]) and not orchestrator.deciding(b["id"]) and safety.allow("run", b)[0]


def wake(b: dict, text: str, steer: str, title: str, *, now: bool = True,
         statuses: tuple[str, ...] = WAKE_STATUSES) -> tuple[int | None, str | None, str]:
    from fastapi import HTTPException

    from . import orchestrator, prompts, watch
    try:
        got = watch.add_note(b, {"text": text[:watch.NOTE_MAX]}, BY)
        nid = ((got or {}).get("note") or {}).get("id")
    except HTTPException as e:
        det = e.detail if isinstance(e.detail, dict) else {}
        if det.get("note_id"):
            nid = int(det["note_id"])
        else:
            errs = det.get("errors") if isinstance(det.get("errors"), list) else [e.detail]
            return None, None, "; ".join(map(str, errs))[:300]
    if not nid:
        return None, None, "the note was not recorded"
    cur = db.business(b["id"]) or b
    if not now or not can_wake(cur, statuses):
        return int(nid), None, ""
    try:
        rid, created = orchestrator._queue_main(cur, prompts.instruction(steer.format(nid=nid), BY), title=title,
                                                resume=True)
    except Exception as e:
        events.emit("error", f"the robot could not be started for note #{nid}: {type(e).__name__}: {e}",
                    business_id=cur["id"])
        return int(nid), None, ""
    return int(nid), (rid if created else None), ""


def tell(b: dict, found: dict[str, dict], now: float | None = None) -> str:
    now = time.time() if now is None else now
    from . import ugs_trust
    words = list(dict.fromkeys(w["q"] for f in found.values() for w in f["wants"] if w["kind"] == "credential"))
    items = related_items(b["id"], words, [t for f in found.values() for t in f["tasks"]])
    nid, rid, why = wake(b, note_text(found, items), WORDS["steer"], RUN_TITLE)
    ids = ", ".join(found)
    if not nid:
        events.emit("supervisor", WORDS["event_refused"].format(ids=ids, why=why), business_id=b["id"])
        return ""
    for sid, f in found.items():
        with db._write_lock:
            db.x("INSERT OR REPLACE INTO ugs_reask (business_id, service_id, root_id, owner_username, how, note_id, "
                 "run_id, items_json, wants_json, created_at) VALUES (?, ?, ?, ?, 'told', ?, ?, ?, ?, ?)",
                 (b["id"], sid, ugs_trust.root_of(f["e"], sid), _owner(f["e"]), nid, rid,
                  db.jdump([t["id"] for t in items]), db.jdump(f["wants"]), now))
    events.emit("supervisor", WORDS["event_told"].format(ids=ids, nid=nid, now=WORDS["event_told_now"] if rid else ""),
                business_id=b["id"], run_id=rid)
    events.state(b["id"], "tasks")
    return "woken" if rid else "told"


def _told_lately(bid: str, now: float) -> bool:
    return bool(db.q1("SELECT 1 FROM ugs_reask WHERE business_id=? AND how='told' AND created_at>? LIMIT 1",
                      (bid, now - REASK_EVERY_S)))




LINKED_KEY = "linked_at"


def service_words(e: dict) -> set[str]:
    """Every word a catalog entry says of itself — its id, name, summary, description, keywords, tags —, generic and short ones dropped (words_of)."""
    parts = [e.get("id"), e.get("name"), e.get("summary"), e.get("description"),
             *[x for k in ("keywords", "tags") for x in (e.get(k) if isinstance(e.get(k), list) else [])]]
    return set(words_of(" ".join(str(x) for x in parts if x), n=100_000))


def vault_key(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


def unlinked_questions(bids: set[str]) -> list[dict]:
    from . import ugs_trust
    out = []
    for m in db.q("SELECT m.task_id, m.business_id, m.services_json, m.ask_json FROM ugs_trust_questions m JOIN tasks t "
                  "ON t.id=m.task_id WHERE t.status='open' AND t.category=? ORDER BY m.task_id", (ugs_trust.CATEGORY,)):
        if m["business_id"] not in bids:
            continue
        ask = db.jload(m["ask_json"], {}) or {}
        if isinstance(ask, dict) and not ask.get(LINKED_KEY) and not replaces_of(ask) and vault_key(
                ask.get("own_key_vault")):
            out.append(m)
    return out


def link_own_key_requests(questions: list[dict], entries: dict[str, dict], now: float) -> int:
    from . import codex_runner
    n = 0
    for m in questions:
        bid, tid = m["business_id"], m["task_id"]
        ask = db.jload(m["ask_json"], {}) or {}
        own = vault_key(ask.get("own_key_vault"))
        services = [s for s in db.jload(m["services_json"], []) or [] if isinstance(s, str)]
        alt = ask.get("own_key_for") if isinstance(ask.get("own_key_for"), list) else services
        reqs = [t for t in db.q("SELECT * FROM tasks WHERE business_id=? AND status='open' AND COALESCE(vault_name, '')"
                                "!='' AND list IN ('question','checklist') ORDER BY id", (bid,))
                if vault_key(t["vault_name"]) == own and replace_problem(t, bid) is None]
        links: dict[str, list[int]] = {}
        for sid in services:
            e = entries.get(sid)
            if sid in alt and e:
                words = service_words(e)
                ids = [t["id"] for t in reqs if set(request_words(t)) & words][:REPLACES_MAX]
                if ids:
                    links[sid] = ids
        per = ask.get("per") if isinstance(ask.get("per"), dict) else {}
        new = {**ask, LINKED_KEY: now, "per": {**per, **{sid: {**(per.get(sid) or {}), "replaces": ids}
                                                        for sid, ids in links.items()}}}
        if not codex_runner.claim("UPDATE ugs_trust_questions SET ask_json=?, updated_at=? WHERE task_id=? AND "
                                  "ask_json=?", (db.jdump(new), now, tid, m["ask_json"])) or not links:
            continue
        t = db.q1("SELECT body FROM tasks WHERE id=?", (tid,)) or {}
        lines_ = replaces_lines(bid, new, list(links))
        db.x("UPDATE tasks SET body=?, updated_at=? WHERE id=? AND status='open'",
             ((str(t.get("body") or "").rstrip() + "\n\n" + "\n".join(lines_)).rstrip(), now, tid))
        items = sorted({x for ids in links.values() for x in ids})
        events.emit("supervisor", WORDS["event_linked"].format(tid=tid, ids=", ".join(links), items=", ".join(
            _label(t) for x in items for t in [db.q1("SELECT * FROM tasks WHERE id=?", (x,))] if t)), business_id=bid)
        events.state(bid, "tasks")
        n += 1
    return n


def pass_once(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    if not hub_store.key() or not ugs.trust_ready():
        return {"told": 0, "why": "hub"}
    started = [b["id"] for b in db.businesses() if b.get("started")]
    todo_all = {bid: ws for bid in started for ws in [wants(bid, now)] if ws}
    unlinked = unlinked_questions(set(started))
    if not todo_all and not unlinked:
        return {"told": 0, "why": "nothing wanted"}
    try:
        entries = catalog_entries()
    except ugs.Refused:
        return {"told": 0, "why": "hub"}
    linked = link_own_key_requests(unlinked, {e["id"]: e for e in entries}, now) if unlinked else 0
    if not todo_all:
        return {"told": 0, "why": "nothing wanted", "linked": linked}
    fp = catalog_fingerprint(entries)
    pending = {x for x in db.get_setting(PENDING_KEY, []) or [] if isinstance(x, str)}
    changed = fp != db.get_setting(FP_KEY)
    todo = list(todo_all) if changed else [bid for bid in todo_all if bid in pending]
    if not todo:
        return {"told": 0, "why": "unchanged", "linked": linked}
    cache: dict[str, list[dict]] = {}
    budget = [SEARCHES_MAX]
    told, woken, left = 0, 0, set()
    for i, bid in enumerate(todo):
        try:
            found = found_for(bid, todo_all[bid], cache, budget)
        except (Spent, ugs.Refused):
            left.update(todo[i:])
            break
        if not found:
            continue
        b = db.business(bid)
        if not b or b["status"] == "archived":
            continue
        if _told_lately(bid, now) or (woken >= WAKES_PER_PASS and can_wake(b)):
            left.add(bid)
            continue
        how = tell(b, found, now)
        if not how:
            left.add(bid)
            continue
        told += 1
        woken += how == "woken"
    db.set_setting(FP_KEY, fp)
    db.set_setting(PENDING_KEY, sorted(left))
    return {"told": told, "woken": woken, "pending": len(left), "changed": changed, "linked": linked}


def _guarded() -> None:
    try:
        pass_once()
    except Exception as e:
        events.emit("error", f"the members' services re-ask pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: a pass in its own thread at most every PASS_EVERY_S."""
    if not enabled():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["last"] < PASS_EVERY_S:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_guarded, daemon=True, name="ugs-reask")
    _bg["thread"].start()



def request_reply(b: dict, tid: int, name: str, signup: str = "") -> str:
    try:
        if not hub_store.key() or not ugs.trust_ready():
            return ""
        t = db.q1("SELECT id, list FROM tasks WHERE id=?", (tid,)) or {"id": tid, "list": "checklist"}
        ws = request_words({"vault_name": name, "links": [{"url": signup}] if signup else []})
        found: dict[str, dict] = {}
        for w in ws:
            for e in search(w, timeout=REQUEST_TIMEOUT_S):
                if e["id"] not in found and fresh(b["id"], e):
                    found[e["id"]] = e
        if not found:
            return ""
        from . import ugs_trust
        now = time.time()
        for sid, e in found.items():
            with db._write_lock:
                db.x("INSERT OR REPLACE INTO ugs_reask (business_id, service_id, root_id, owner_username, how, "
                     "items_json, wants_json, created_at) VALUES (?, ?, ?, ?, 'named', ?, ?, ?)",
                     (b["id"], sid, ugs_trust.root_of(e, sid), _owner(e), db.jdump([tid]),
                      db.jdump([{"kind": "credential", "q": w, "task_id": tid, "name": name} for w in ws]), now))
        return WORDS["request_named"].format(
            services=", ".join(f"{sid} by @{_owner(e)}" for sid, e in found.items()), name=name, tid=tid,
            label=_label(t))
    except Exception:
        return ""



def replace_problem(t: dict, bid: str) -> str | None:
    if not t or t.get("business_id") != bid:
        return "replace_missing"
    if t.get("status") != "open":
        return "replace_closed"
    if t.get("list") not in ("question", "checklist"):
        return "replace_list"
    if (t.get("created_by") or "agent") != "agent":
        return "replace_app"
    from . import registration
    if registration.item_of(t):
        return "replace_agent"
    if (t.get("ref") or "").startswith("portfolio:") or (
            not t.get("vault_name") and (t.get("category") or "") not in REPLACE_CATEGORIES):
        return "replace_kind"
    return None


def parse_replaces(raw: Any, errs: list[str]) -> list[int]:
    raw = [raw] if isinstance(raw, (str, int)) else raw if isinstance(raw, list) else []
    ids: list[int] = []
    for x in raw:
        m = re.fullmatch(r"\s*(?:(?:question|checklist|to-do|task)\s*)?#?\s*(\d{1,9})\s*", str(x or ""), re.I)
        if not m:
            errs.append(WORDS["bad_replace"].format(n=str(x)[:30]))
            continue
        n = int(m.group(1))
        if n not in ids:
            ids.append(n)
    if len(ids) > REPLACES_MAX:
        errs.append(WORDS["too_many_replaces"].format(n=REPLACES_MAX))
    return ids


def check_replaces(bid: str, ids: list[int], errs: list[str]) -> None:
    """Every id `--replaces` names checked for the business (replace_problem) — the problems into `errs`."""
    for n in ids:
        t = db.q1("SELECT * FROM tasks WHERE id=?", (n,))
        why = replace_problem(t, bid)
        if why:
            errs.append(WORDS[why].format(n=n, status=(t or {}).get("status") or ""))


def replaces_of(ask: dict, sid: str | None = None) -> list[int]:
    """The items a trust question's ask names to close — for service `sid` (its own ask's: ask_json `per`), or all."""
    per = ask.get("per") if isinstance(ask.get("per"), dict) else {}
    if sid is not None:
        mine = (per.get(sid) or {}).get("replaces")
        return [int(x) for x in mine or [] if isinstance(x, int)]
    out = [int(x) for p in per.values() if isinstance(p, dict) for x in p.get("replaces") or [] if isinstance(x, int)]
    return list(dict.fromkeys(out))


def replaces_lines(bid: str, ask: dict, sids: list[str]) -> list[str]:
    lines: list[str] = []
    for sid in sids:
        ts = [t for n in replaces_of(ask, sid)
              for t in [db.q1("SELECT id, list, title FROM tasks WHERE id=? AND business_id=? AND status='open'",
                              (n, bid))] if t]
        if ts:
            lines.append(WORDS["replaces_for"].format(id=sid, items="; ".join(
                WORDS["item"].format(label=_label(t), title=_title(t, 80)) for t in ts)))
    return [WORDS["replaces_head"], *lines, WORDS["replaces_tail"], ""] if lines else []


def close_replaced(bid: str, ids: list[int], *, sid: str, owner: str, qtid: int | None,
                   by_robot: bool = False) -> list[dict]:
    from . import codex_runner
    note = WORDS["closed_robot"].format(id=sid, owner=owner, in_q=WORDS["in_q"].format(tid=qtid) if qtid else "") \
        if by_robot else WORDS["closed"].format(id=sid, owner=owner, tid=qtid)
    closed: list[dict] = []
    for n in ids:
        t = db.q1("SELECT * FROM tasks WHERE id=?", (n,))
        if replace_problem(t, bid) is not None:
            continue
        if codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, updated_at=? WHERE id=? "
                              "AND business_id=? AND status='open'", (note, time.time(), n, bid)):
            closed.append(t)
    if closed:
        items = ", ".join(_label(t) for t in closed)
        events.emit("supervisor", WORDS["event_closed_robot"].format(id=sid, items=items) if by_robot else
                    WORDS["event_closed"].format(tid=qtid, id=sid, items=items), business_id=bid)
        events.state(bid, "tasks")
        events.state(bid, "checklist")
    return closed


def still_open(bid: str, skip: set[int]) -> list[dict]:
    """The business's open items a chosen service might make unnecessary too — only ones `hcb ugs replaced` may close (replace_problem): its credential requests first, then the others; ITEMS_SHOWN at most."""
    rows = [t for t in db.q("SELECT * FROM tasks WHERE business_id=? AND status='open' AND list IN ('question',"
                            "'checklist') ORDER BY id", (bid,))
            if t["id"] not in skip and replace_problem(t, bid) is None]
    return sorted(rows, key=lambda t: (not t.get("vault_name"), t["id"]))[:ITEMS_SHOWN]


def after_choice(b: dict, sid: str, owner: str, qtid: int, closed: list[dict]) -> int | None:
    items = lambda ts: "; ".join(WORDS["item"].format(label=_label(t), title=_title(t, 80)) for t in ts)
    rest = still_open(b["id"], {t["id"] for t in closed})
    text = " ".join([WORDS["chosen_head"].format(id=sid, owner=owner, tid=qtid),
                     *([WORDS["chosen_closed"].format(items=items(closed))] if closed else []),
                     *([WORDS["chosen_open"].format(id=sid, items=items(rest))] if rest else []),
                     WORDS["chosen_tail"].format(id=sid)])
    nid, rid, why = wake(b, text, WORDS["chosen_steer"], CHOSEN_TITLE, statuses=CHOSEN_WAKE_STATUSES)
    if not nid:
        events.emit("error", f"the robot was not told to switch to {sid}: {why}", business_id=b["id"])
    return nid


def robot_replaced(b: dict, sid: Any, raw: Any) -> tuple[list[str], list[dict]]:
    errs: list[str] = []
    sid = str(sid or "").strip()
    if not ugs.ID_RE.match(sid):
        return [WORDS["replaced_bad_id"]], []
    ids = parse_replaces(raw, errs)
    if not ids and not errs:
        errs.append(WORDS["replaced_nothing"])
    chose = db.q1("SELECT * FROM ugs_business_services WHERE business_id=? AND (service_id=? OR root_id=?) AND "
                  "decision='trusted' ORDER BY decided_at DESC LIMIT 1", (b["id"], sid, sid))
    if not chose:
        errs.append(WORDS["replaced_not_chosen"].format(id=sid))
    check_replaces(b["id"], ids, errs)
    if errs:
        return errs, []
    return [], close_replaced(b["id"], ids, sid=sid, owner=chose.get("owner_username") or "?", qtid=chose.get("task_id"),
                              by_robot=True)



def lines(rows: list[dict]) -> None:
    try:
        open_ = [r for r in rows if r.get("status") == "open" and r.get("business_id")
                 and r.get("list") in ("question", "checklist")]
        if not open_:
            return
        bids = sorted({r["business_id"] for r in open_})
        marks = ",".join("?" for _ in bids)
        by_q: dict[int, tuple[int, list[str]]] = {}
        for q in db.q(f"SELECT t.id, m.ask_json FROM tasks t JOIN ugs_trust_questions m ON m.task_id=t.id WHERE "
                      f"t.status='open' AND t.business_id IN ({marks})", bids):
            ask = db.jload(q["ask_json"], {}) or {}
            per = ask.get("per") if isinstance(ask.get("per"), dict) else {}
            for sid, p in per.items():
                for n in (p or {}).get("replaces") or [] if isinstance(p, dict) else []:
                    if isinstance(n, int):
                        cur = by_q.setdefault(n, (q["id"], []))
                        if sid not in cur[1]:
                            cur[1].append(sid)
        told: dict[int, tuple[int, list[str]]] = {}
        for r in db.q(f"SELECT business_id, service_id, root_id, note_id, items_json FROM ugs_reask WHERE how='told' "
                      f"AND business_id IN ({marks}) ORDER BY created_at", bids):
            if db.q1("SELECT 1 FROM ugs_business_services WHERE business_id=? AND (service_id IN (?, ?) OR root_id IN "
                     "(?, ?)) LIMIT 1", (r["business_id"], r["service_id"], r["root_id"] or r["service_id"],
                                         r["service_id"], r["root_id"] or r["service_id"])):
                continue
            for n in db.jload(r["items_json"], []) or []:
                if isinstance(n, int):
                    cur = told.setdefault(n, (int(r["note_id"] or 0), []))
                    if r["service_id"] not in cur[1]:
                        cur[1].append(r["service_id"])
        for r in open_:
            if r["id"] in by_q:
                tid, sids = by_q[r["id"]]
                r["reassess_line"] = WORDS["line_question"].format(tid=tid, ids=", ".join(sids))
            elif r["id"] in told:
                nid, sids = told[r["id"]]
                r["reassess_line"] = WORDS["line_checking"].format(ids=", ".join(sids), nid=nid)
    except Exception:
        return
