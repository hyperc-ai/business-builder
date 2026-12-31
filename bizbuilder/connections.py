from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from typing import Any, Iterable, Iterator

from . import config, db, events, vault
from . import connect_oauth as O
from . import registration_records as R

SEALED_INFO = b"hcb-vault/connections/v1"
STATES = ("new", "ok", "broken", "off")
LEASE_S = 60.0
WAIT_S = 20.0
SOON_S = 90.0
EARLY_S = 300.0
EARLY_PART = 0.2
IDLE_S = 86400.0
GRANT_S = {"robot": 600.0, "member": 1800.0}
DOWN_WAITS_S = (60, 300, 900, 3600)
ENDING_S = 7 * 86400.0
ENDING_PART = 0.2
SHORT_S = 20 * 3600.0
ODD_S = 6 * 3600.0
STORE_AGAIN_S = 10.0
REFUSED_AGAIN_S = 60.0
PREV_S = 86400.0
NEW_KEEP_S = 30 * 86400
AT_ONCE = 4
TICK_S = 20.0
SAID_MAX = 300
LATER_SAID = {"temporarily_unavailable", "server_error", "slow_down"}

db.register_schema("""
CREATE TABLE IF NOT EXISTS registration_connections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL,
  business_id TEXT NOT NULL,
  way TEXT NOT NULL DEFAULT 'code',
  card TEXT NOT NULL DEFAULT '{}',
  adapter TEXT NOT NULL DEFAULT '',
  client_id TEXT NOT NULL DEFAULT '',
  app BLOB,
  keys BLOB,
  prev BLOB,
  old BLOB,
  back TEXT NOT NULL DEFAULT '',
  account TEXT NOT NULL DEFAULT '',
  login TEXT NOT NULL DEFAULT '',
  steps TEXT NOT NULL DEFAULT 'robot',
  state TEXT NOT NULL DEFAULT 'new',
  words TEXT NOT NULL DEFAULT '',
  expires_at REAL,
  ends_at REAL,
  renew_at REAL,
  renewing_until REAL,
  fails INTEGER NOT NULL DEFAULT 0,
  repairs INTEGER NOT NULL DEFAULT 0,
  fixed INTEGER NOT NULL DEFAULT 0,
  pages TEXT NOT NULL DEFAULT '[]',
  reg_id INTEGER,
  over INTEGER,
  over_reg INTEGER,
  given_at REAL,
  account_id TEXT NOT NULL DEFAULT '',
  odd_since REAL,
  tested_at REAL, renewed_at REAL,
  tried_at REAL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS registration_connections_name ON registration_connections(name)
  WHERE state IN ('ok','broken');
CREATE TABLE IF NOT EXISTS registration_grants (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  state_sha TEXT NOT NULL UNIQUE,
  connection_id INTEGER NOT NULL,
  reg_id INTEGER,
  business_id TEXT NOT NULL,
  verifier BLOB,
  back TEXT NOT NULL,
  by TEXT NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL,
  answer TEXT NOT NULL DEFAULT '',
  words TEXT NOT NULL DEFAULT ''
);
""")

WORDS: dict[str, str] = {
    "gone": "“{name}” is no connection any more",
    "off": "The access to {site} was ended by the member",
    "new": "The access to {site} is not ready yet: the agent is still setting it up",
    "broken": "{site} refuses the saved access. The app is getting a new one",
    "down": "{site} does not answer, and the last key has run out. Try again in a few minutes",
    "busy": "The key for {site} is being renewed. Try again in a moment",
    "no_key": "there is no key yet",
    "no_app": "there is no app id yet: `hcb connect secret --as client_id …`",
    "no_back": ("this workspace does not know its own web address yet. The member opens Business Builder once from the HyperC "
                "console, then it is known"),
    "way": "this site's way in is “{way}”: there is no approval page to open",
    "no_test": "the description names no address for a test",
    "need_test": ("the description names no address for a test, and the site gave no key to renew with: nothing shows that the key "
                  "works. Add “test”: an address of the site that only reads something small"),
    "other": ("this key is for the account “{now}”, and the access was for “{was}”. Sign in to {site} as “{was}”, or end the access "
              "first"),
    "short": ("{site} gave a key that ends soon and nothing to renew it with. Ask for the right that lets a program renew its key "
              "(sites call it “offline” or “refresh”), or use another way in"),
    "owner": "Open Business Builder signed in to HyperC, at its own address. Only you can decide this",
    "not_offered": "Business Builder does not get access to websites by itself here",
    "tested": "{site} took the key",
    "tested_as": "{site} took the key (account: {account})",
    "test_no": "{site} did not take the key: {why}",
    "closed": "The app keeps the access to {site}: this page is closed to robots. Read the key with `hcb vault get {name}`",
    "closed_other": "The app keeps the access to {site}: this page is closed to robots",
    "right": ("{site} takes the key for a plain read, so the key works. What was refused needs another right, or another "
              "request"),
    "unknown": "This address is not valid any more. Start again in Business Builder",
    "said_no": "{site} did not give access: {why}",
    "swap": "{site} gave its yes, but no key: {why}",
    "ok": "{site} gave access",
    "adapter": "the small program for {site} did not work: {why}",
    "note": "Kept by the app: the key in it changes by itself. Made on {day} for {site}.",
    "key_note": "The agent made this key at {site} on {day}.",
    "headers_note": " Send it as: {how}",
    "untried_note": " Nobody has tried it yet: the site names no page to try it on.",
    "before_note": " What was saved here before is kept as “{name}”.",
    "kept_note": "Saved as “{name}” before {day}. The agent wrote a new key there.",
}


class Unavailable(Exception):

    def __init__(self, words: str, retry_s: float = 60.0):
        super().__init__(words)
        self.words, self.retry_s = words, retry_s


class Overtaken(Exception):
    """This copy is not published: another job changed its access after the copy was made, and the copy lacks rights that the access has now (`missing`)."""

    def __init__(self, missing: list[str]):
        super().__init__("another job brought the access more rights meanwhile: " + ", ".join(missing))
        self.missing = missing


def offered() -> bool:
    if os.environ.get("HCB_CONNECTIONS", "").strip().lower() in ("off", "0", "false", "no"):
        return False
    return config.EDITION == "cloud"


def owner_refusal(request: Any, *, marked: bool = True) -> str | None:
    if not offered():
        return WORDS["not_offered"]
    from . import app_access, caller
    from .bot import api as edge
    if request is None or marked and caller.of(request)["agent"] or caller.says_agent(request):
        return WORDS["owner"]
    if not edge.gateway_present() or edge.edge_refusal(request) is not None or not app_access.header_viewer(request):
        return WORDS["owner"]
    who = app_access.viewer(request)
    return None if who["known"] and not who["guest"] else WORDS["owner"]


def owner_only(name: str, request: Any) -> None:
    if not offered():
        return
    row = vault.resolve(str(name or "").strip(), None)["row"]
    if row and row["kind"] in vault.APP_KINDS and (why := owner_refusal(request)) is not None:
        from fastapi import HTTPException
        raise HTTPException(403, why)


def words(key: str, **kw: Any) -> str:
    return WORDS[key].format(**kw)


def shown(text: Any, n: int = SAID_MAX) -> str:
    """A site's words as anybody may read them: known values and whatever looks like a key taken out, short."""
    s = vault.redact(" ".join(str(text or "").split()))
    return re.sub(r"[A-Za-z0-9_\-~+/=]{32,}", vault.MASK, s)[:n]



def _parse(r: dict | None) -> dict | None:
    if not r:
        return None
    card = db.jload(r.get("card"), None)
    return {**r, "card": card if isinstance(card, dict) else {}}


def get(cid: Any) -> dict | None:
    try:
        return _parse(db.q1("SELECT * FROM registration_connections WHERE id=?", (int(cid),)))
    except (TypeError, ValueError):
        return None


def rows(where: str = "1=1", args: Iterable[Any] = ()) -> list[dict]:
    return [_parse(r) for r in db.q(f"SELECT * FROM registration_connections WHERE {where} ORDER BY id", tuple(args))]


def of_name(name: str) -> dict | None:
    """The connection behind a Vault entry."""
    return next(iter(rows("name=? AND state IN ('ok','broken')", (name,))), None)


def holds_key(name: str) -> bool:
    """The access behind an entry gives programs a key now: it works, or the site refuses to renew it and its last key still lives (what `fresh` hands out)."""
    row = of_name(name)
    return bool(row) and (row["state"] == "ok" or _lives(row, SOON_S))


def of_job(reg: dict | None) -> dict | None:
    """The connection a job works on."""
    return get(((reg or {}).get("facts") or {}).get("access", {}).get("conn"))


def for_site(bid: str, site: str) -> dict | None:
    """The connection to a site that this business may use, the working one first."""
    for r in sorted(rows("site=? AND state IN ('ok','broken') ", (site,)), key=lambda r: r["state"] != "ok"):
        row = db.q1("SELECT * FROM vault WHERE name=?", (r["name"],))
        if row and vault._in_scope(row, bid):
            return r
    return None


def card_for(site: str) -> tuple[dict, str]:
    own = O.cards().get(site)
    if own:
        return own, "app"
    got = db.q1("SELECT * FROM registration_connections WHERE site=? AND state='ok' ORDER BY id DESC LIMIT 1", (site,))
    row = _parse(got)
    return ({"card": {k: v for k, v in row["card"].items() if k != "redirect_name"}, "adapter": row["adapter"]}, "earlier") \
        if row else ({}, "")


def pkce_was_refused(cid: int) -> bool:
    """An approval of this connection was tried and the site did not take it: only then may a robot's card do without PKCE."""
    return bool(db.q1("SELECT 1 FROM registration_grants WHERE connection_id=? AND answer IN ('refused','error')", (cid,)))


def page(cid: int, address: str) -> None:
    """A value was read from this page (host and path): no other robot opens it any more."""
    u = O.urllib.parse.urlsplit(address)
    row, at = get(cid), f"{(u.hostname or '').lower()}{u.path.rstrip('/')}"
    had = db.jload(row["pages"], []) if row else []
    if row and u.hostname and at not in had:
        put(cid, pages=json.dumps([*had, at][-20:]))


def closed_pages(bid: str) -> list[tuple[str, str]]:
    out = []

    def may(name: str) -> bool:
        e = db.q1("SELECT * FROM vault WHERE name=?", (name,))
        return bool(e) and vault._in_scope(e, bid)
    for r in rows("state!='off'"):
        mine, name = r["business_id"] == bid, r["name"] or (get(r["over"]) or {}).get("name") or ""
        if not mine and r["login"] and not may(r["login"]):
            continue
        own = O.cards().get(r["site"]) or {}
        at = [*db.jload(r["pages"], []), *(f"{u.hostname}{u.path.rstrip('/')}" for k in ("portal", "apps") if own.get(k)
                                           for u in [O.urllib.parse.urlsplit(own[k])])]
        said = words("closed", site=r["site"], name=name or "NAME") if mine or name and may(name) else words("closed_other", site=r["site"])
        out += [(x, said) for x in dict.fromkeys(at)]
    return out


def _seal(v: Any) -> bytes:
    return vault.sealer(SEALED_INFO).encrypt(json.dumps(v, ensure_ascii=False).encode())


def _open(b: Any) -> Any:
    """A sealed value, or None when there is none."""
    return json.loads(vault.sealer(SEALED_INFO).decrypt(bytes(b)).decode()) if b else None


def keys_of(row: dict) -> O.Keys | None:
    got = _open(row.get("keys"))
    return O.Keys(**got) if got else None


def _app(row: dict) -> dict:
    """The app at the site, as connect_oauth takes it."""
    out = {"id": row["client_id"], "secret": (_open(row.get("app")) or {}).get("secret") or ""}
    if row["adapter"]:
        def shape(step: str, values: dict) -> dict:
            from . import connect_adapter
            try:
                connect_adapter.count(row, values.get("step") or step)
                return connect_adapter.run(row["adapter"], step, values)
            except connect_adapter.Failed as e:
                raise (O.Down if e.later else O.Refused)(words("adapter", site=row["site"], why=str(e)), said="adapter") from None
        out["shape"] = shape
    return out


@contextlib.contextmanager
def _tx() -> Iterator[sqlite3.Connection]:
    """One transaction under the app's write lock (never db.x in it: that commits)."""
    try:
        with db._write_lock:
            conn = db.connect()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
    finally:
        vault.forget_known()


def _write(conn: sqlite3.Connection, cid: int, cols: dict, of: dict | None = None) -> bool:
    """False: the row is gone, or its access was ended meanwhile (an ended one never gets anything again)."""
    cols, held = {**cols, "updated_at": time.time()}, (of["keys"],) if of else ()
    return conn.execute(f"UPDATE registration_connections SET {','.join(f'{k}=?' for k in cols)} WHERE id=? AND state!='off'" +
                        (" AND keys IS ?" if of else ""), (*cols.values(), int(cid), *held)).rowcount > 0


def _store(row: dict, cols: dict, keys: O.Keys, more: Any = None) -> bool:
    """New keys, written while they are in this process's memory only: a write that fails is tried again for some seconds (`more(conn)`: what belongs to the same write)."""
    until = time.monotonic() + STORE_AGAIN_S
    while True:
        try:
            with _tx() as conn:
                kept = _write(conn, row["id"], cols)
                if kept and more:
                    more(conn)
            break
        except sqlite3.OperationalError:
            if time.monotonic() > until:
                raise
            time.sleep(0.25)
    if not kept:
        _dropped(row, keys)
    return kept


def _dropped(row: dict, keys: O.Keys | None) -> None:
    _hide(row, keys)
    if not rows("site=? AND client_id=? AND state IN ('ok','broken')", (row["site"], row["client_id"])):
        _tell_site(row, keys)


def _hide(row: dict, keys: O.Keys | None = None) -> None:
    """What goes from here may still be good at the site: it stays masked."""
    try:
        app = _open(row["app"]) or {}
    except Exception:
        app = {}
    for v in (*_secrets(app), keys and keys.refresh, keys and keys.access):
        vault.remember_generated(v or "", PREV_S)


def _tell_site(row: dict, keys: O.Keys | None) -> None:
    """The site hears that the keys are not used any more, in the background."""
    if not keys or not offered() or not row["card"].get("revoke"):
        return
    try:
        app = _app(row)
    except Exception:
        return
    threading.Thread(target=lambda: O.revoke(row["card"], app, keys), daemon=True, name="connection-revoke").start()


def put(cid: int, **cols: Any) -> dict | None:
    if isinstance(cols.get("card"), dict):
        cols["card"] = json.dumps(cols["card"], ensure_ascii=False)
    with _tx() as conn:
        _write(conn, cid, cols)
    return _tell(get(cid))


def _tell(row: dict | None) -> dict | None:
    if row:
        events.state(row["business_id"], "connections")
    return row


def copy(cid: int, *, business_id: str, login: str = "", rights: Iterable[str] = ()) -> dict | None:
    """A row for a job to work on in place of a working or broken access (`over`): its description and its app, no keys."""
    src, now = get(cid), time.time()
    if not src or src["state"] not in ("ok", "broken"):
        return None
    card, own = dict(src["card"]), O.cards().get(src["site"]) or {}
    if more := [r for r in rights if r in (own.get("rights") or {})]:
        card["scopes"] = list(dict.fromkeys([*(card.get("scopes") or []), *more]))
    new = db.insert("registration_connections", {
        "site": src["site"], "business_id": business_id, "way": src["way"], "card": json.dumps(card, ensure_ascii=False),
        "adapter": src["adapter"], "client_id": src["client_id"], "app": src["app"], "back": src["back"], "pages": src["pages"],
        "login": login, "state": "new", "over": src["id"], "over_reg": src["reg_id"], "created_at": now, "updated_at": now})
    return _tell(get(new))


def create(reg: dict, card: dict, *, adapter: str = "") -> dict:
    """The job's connection, made or described again: its card."""
    had = of_job(reg)
    way = card.get("way") or "code"
    if had:
        return put(had["id"], card=card, adapter=adapter, way=way, reg_id=reg["id"], **_kept_from(had, adapter))
    now = time.time()
    acc = (reg.get("facts") or {}).get("access") or {}
    cid = db.insert("registration_connections", {
        "site": reg["site"], "business_id": reg["business_id"], "way": way, "card": json.dumps(card, ensure_ascii=False),
        "adapter": adapter, "login": acc.get("login") or "", "steps": acc.get("steps") or "robot", "state": "new", "reg_id": reg["id"], "created_at": now,
        "updated_at": now})
    R.note(reg["id"], "access", {**acc, "conn": cid})
    return _tell(get(cid))


def _kept_from(row: dict, adapter: str) -> dict:
    """The columns that go when another small program is written for a connection: it never gets what was saved for the one before (connect_adapter.changed)."""
    from . import connect_adapter
    if not connect_adapter.changed(row["adapter"], adapter) or not (row["app"] or row["keys"]):
        return {}
    keys = keys_of(row)
    for v in ((_open(row["app"]) or {}).get("secret"), keys and keys.refresh):
        vault.remember_generated(v or "", PREV_S)
    left = _seal({**O.dataclasses.asdict(keys), "refresh": ""}) if keys and row["state"] in ("ok", "broken") else None
    return {"app": None, "keys": left, "renew_at": None}


def set_app(cid: int, client_id: str | None = None, client_secret: str | None = None, **more: Any) -> dict:
    """The app that was created at the site."""
    row = get(cid)
    app = _open(row["app"]) or {}
    cols: dict[str, Any] = {}
    if client_id is not None:
        cols["client_id"] = client_id
    if client_secret is not None:
        app["secret"] = client_secret
    app.update(more)
    with _tx() as conn:
        _write(conn, cid, {**cols, "app": _seal(app)})
    return _tell(get(cid))


def set_key(cid: int, value: str) -> dict:
    """The key that stood on the site's page (way `key`)."""
    row, keys = get(cid), O.Keys(access=value, refresh="", expires=None)
    _store(row, _key_cols(row, keys), keys)
    return _tell(get(cid))


def register_self(cid: int, name: str) -> dict:
    """The app this site lets a program register for itself."""
    row = get(cid)
    got = O.register_app(row["card"], back=back_of(row), name=name)
    return set_app(cid, client_id=got["id"], client_secret=got.get("secret") or "")


def back_of(row: dict) -> str:
    if row["back"]:
        return row["back"]
    from . import own_address
    back = own_address.back()
    if not back:
        raise O.Refused(WORDS["no_back"], said="no_back")
    put(row["id"], back=back)
    return back



def _sha(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def grant(cid: int, by: str, *, reg_id: int | None = None) -> dict:
    row = get(cid)
    if row["way"] != "code":
        raise O.Refused(words("way", way=row["way"]), said="way")
    if not row["client_id"]:
        raise O.Refused(WORDS["no_app"], said="no_app")
    back, state, verifier, now = back_of(row), O.new_state(), O.new_verifier(), time.time()
    url = O.authorize_url(row["card"], _app(row), state=state, verifier=verifier, back=back)
    with _tx() as conn:
        conn.execute("UPDATE registration_grants SET used_at=?, answer='ended' WHERE connection_id=? AND used_at IS NULL", (now, cid))
        gid = conn.execute(
            "INSERT INTO registration_grants (state_sha, connection_id, reg_id, business_id, verifier, back, by, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (_sha(state), cid, reg_id or row["reg_id"], row["business_id"], _seal(verifier), back, by, now,
                                           now + GRANT_S[by])).lastrowid
    vault.remember_generated(state, GRANT_S[by] + 600)
    return {"id": gid, "url": url, "back": back}


def grant_state(gid: int) -> dict:
    g = db.q1("SELECT answer, words, used_at, expires_at FROM registration_grants WHERE id=?", (gid,))
    if not g:
        return {"answer": "ended", "words": WORDS["unknown"]}
    if not g["used_at"] and g["expires_at"] < time.time():
        return {"answer": "late", "words": WORDS["unknown"]}
    return {"answer": g["answer"], "words": g["words"]}


def end_grant(gid: int) -> None:
    """Nobody waits for this approval any more: an answer that comes now is not taken."""
    db.x("UPDATE registration_grants SET used_at=?, answer='ended' WHERE id=? AND used_at IS NULL", (time.time(), gid))


def receive(query: dict, via: str, *, gid: int | None = None) -> dict:
    no = {"ok": False, "answer": "unknown", "words": WORDS["unknown"], "conn": None, "reg_id": None}
    try:
        q = {str(k): str(v) for k, v in (query or {}).items()}
        state = q.get("state") or ""
        if via == "browser" and gid is None:
            return no
        if not re.fullmatch(r"[A-Za-z0-9_\-]{43}", state):
            return no
        now = time.time()
        g = db.q1("SELECT * FROM registration_grants WHERE state_sha=?", (_sha(state),))
        if not g or gid is not None and g["id"] != gid or via == "page" and g["by"] != "member":
            return no
        from . import codex_runner
        if not codex_runner.claim("UPDATE registration_grants SET used_at=?, answer='error' WHERE id=? AND used_at IS NULL AND "
                                  "expires_at>?", (now, g["id"], now)):
            return no
        row = get(g["connection_id"])
        if not row or row["state"] == "off":
            return no
        got = _swap(row, g, q)
    except Exception as e:
        events.emit("error", f"an approval's answer could not be taken: {type(e).__name__}")
        return no
    db.x("UPDATE registration_grants SET answer=?, words=?, verifier=NULL WHERE id=?", (got["answer"], got["words"], g["id"]))
    _tell(get(row["id"]))
    out = {**got, "conn": row["id"], "reg_id": g["reg_id"]}
    _follow("received", out)
    return out


def _swap(row: dict, g: dict, q: dict) -> dict:
    card, app, site = row["card"], _app(row), row["site"]
    try:
        code = O.answer_of(card, q)
    except O.Trouble as e:
        return {"ok": False, "answer": "refused", "words": words("said_no", site=site, why=shown(e.words))}
    vault.remember_generated(code, 1800)
    try:
        keys = O.exchange(card, app, code=code, verifier=_open(g["verifier"]) or "", back=g["back"], query=q)
    except O.Trouble as e:
        return {"ok": False, "answer": "error", "words": words("swap", site=site, why=shown(e.words))}
    if not _store(row, _key_cols(row, keys), keys):
        return {"ok": False, "answer": "error", "words": WORDS["unknown"]}
    return {"ok": True, "answer": "ok", "words": words("ok", site=site)}


def _follow(what: str, *args: Any) -> None:
    """The member's side hears of it (connection_ask); what it meets never undoes what is stored here."""
    try:
        from . import connection_ask
        getattr(connection_ask, what)(*args)
    except Exception as e:
        events.emit("error", f"a connection's follow-up failed ({what}): {type(e).__name__}")


def machine(cid: int) -> dict | None:
    row = get(cid)
    keys = O.machine_key(row["card"], _app(row))
    return _tell(get(cid)) if _store(row, _key_cols(row, keys), keys) else None



def _renew_at(row: dict, keys: O.Keys, now: float) -> float | None:
    """When the timer renews: before the key's end, spread a little so that many do not go at once; and well before the approval's own end where a renewal gives a new one."""
    if keys.expires is None or not O.renewable(row["card"], keys):
        return None
    life = max(keys.expires - now, 0.0)
    at = keys.expires - min(max(EARLY_S, EARLY_PART * life), life / 2) - (int(row["id"]) * 37 % 100) / 100 * 0.05 * life
    if keys.refresh_expires and not row.get("fixed"):
        at = min(at, now + 0.8 * max(keys.refresh_expires - now, 0.0))
    return at


def _key_cols(row: dict, keys: O.Keys, renewal: bool = False) -> dict:
    """The columns of new keys: the only place that says what belongs together."""
    now = time.time()
    was = keys_of(row)
    fixed, since = 0, now - float(row["renewed_at"] or now)
    if renewal and was and keys.refresh_expires and was.refresh_expires:
        fixed = int(keys.refresh_expires - was.refresh_expires < since / 2) if since > 120 else int(row["fixed"] or 0)
    ends = keys.refresh_expires
    if keys.expires and not O.renewable(row["card"], keys):
        fixed, ends = 1, keys.expires
    row = {**row, "fixed": fixed}
    return {"keys": _seal(O.dataclasses.asdict(keys)), "expires_at": keys.expires, "ends_at": ends, "fixed": fixed,
            "renew_at": _renew_at(row, keys, now), "renewing_until": None, "fails": 0, "odd_since": None, "renewed_at": now,
            **({} if renewal else {"given_at": now, "tested_at": None}),
            **({"prev": _seal({"access": was.access, "until": now + PREV_S})} if was and was.access != keys.access else {})}


def _spec(row: dict, keys: O.Keys) -> dict:
    return {"site": row["site"], "account": row["account"], "expires_at": keys.expires, "connection": row["id"]}


def _save(row: dict, keys: O.Keys, **more: Any) -> dict | None:
    """New keys, here and in the Vault entry, in one write."""
    def entry(conn: sqlite3.Connection) -> None:
        if row["state"] in ("ok", "broken") and row["name"]:
            vault.set_connection_key(conn, row["name"], keys.access, _spec(row, keys))
    return _tell(get(row["id"])) if _store(row, {**_key_cols(row, keys, renewal=True), **more}, keys, entry) else None


_under_way: dict[str, Any] = {"n": 0, "stop": False}
_way_lock = threading.Condition()


def _take(cid: int, wait_s: float) -> str:
    """The lease of a row, for one renewal or for the change of its keys: '' it is ours now | off | busy (others held it all the time)."""
    from . import codex_runner
    asked = time.time()
    while True:
        now = time.time()
        if codex_runner.claim("UPDATE registration_connections SET renewing_until=? WHERE id=? AND state!='off' AND "
                              "(renewing_until IS NULL OR renewing_until<?)", (now + LEASE_S, cid, now)):
            return ""
        if (get(cid) or {"state": "off"})["state"] == "off":
            return "off"
        if now - asked > wait_s:
            return "busy"
        time.sleep(0.1)


def _let_go(cid: int) -> None:
    db.x("UPDATE registration_connections SET renewing_until=NULL WHERE id=?", (cid,))


def renew(cid: int, *, force: bool = False) -> dict:
    from . import codex_runner
    with _way_lock:
        if _under_way["stop"] or codex_runner.SHUTTING_DOWN.is_set():
            return {"ok": False, "state": "down", "words": WORDS["busy"].format(site="the site")}
        _under_way["n"] += 1
    try:
        asked = time.time()
        held = _take(cid, WAIT_S)
        row = get(cid)
        if held == "off" or not row:
            return {"ok": False, "state": "off", "words": words("gone", name=(row or {}).get("name") or "it")}
        if held:
            return {"ok": False, "state": "down", "words": words("busy", site=row["site"])}
        try:
            if (row["renewed_at"] or 0) >= asked or not force and _lives(row, SOON_S):
                return {"ok": True, "state": row["state"], "words": ""}
            if not force and row["fails"] and (row["renew_at"] or 0) > time.time():
                return {"ok": False, "state": "down", "words": row["words"]}
            return _renew(row)
        finally:
            _let_go(cid)
    finally:
        with _way_lock:
            _under_way["n"] -= 1
            _way_lock.notify_all()


def _lives(row: dict, margin: float = 0.0) -> bool:
    return bool(row["keys"]) and (row["expires_at"] is None or row["expires_at"] - margin > time.time())


def _renew(row: dict) -> dict:
    """The renewal itself, under its lease."""
    now = time.time()
    try:
        keys = keys_of(row)
        if not keys and row["way"] != "client":
            raise O.Dead(WORDS["no_key"])
        got = O.renew(row["card"], _app(row), keys or O.Keys("", "", None))
    except O.Trouble as e:
        odd = not isinstance(e, O.Down) and not _final(e)
        since = float(row["odd_since"] or now) if odd else row["odd_since"]
        if _final(e) or odd and now - since > ODD_S:
            return _break(row, shown(e.words))
        n = int(row["fails"] or 0)
        wait = max(DOWN_WAITS_S[min(n, len(DOWN_WAITS_S) - 1)], min(e.retry_s or 0, 6 * 3600))
        put(row["id"], fails=n + 1, renew_at=now + wait, tried_at=now, words=shown(e.words), odd_since=since)
        return {"ok": False, "state": "down", "words": shown(e.words)}
    healed = row["state"] == "broken"
    if not _save(row, got, words="", **({"state": "ok"} if healed else {})):
        return {"ok": False, "state": "off", "words": words("off", site=row["site"])}
    if healed:
        _follow("review", time.time())
    return {"ok": True, "state": "ok" if healed else row["state"], "words": ""}


def _final(e: O.Trouble) -> bool:
    """The site's own no: only that breaks an access at once."""
    if isinstance(e, O.Dead):
        return True
    if isinstance(e, O.Down) or e.status in (408, 425) or 300 <= e.status < 400:
        return False
    return e.status == 401 or bool(e.said) and not e.said.isdigit() and e.said not in LATER_SAID


def _break(row: dict, why: str, **more: Any) -> dict:
    """The site does not take what we have: programs wait, and a repair is due."""
    cols = {"words": why, "renew_at": None, **({"state": "broken"} if row["state"] == "ok" else {}), **more}
    with _tx() as conn:
        ours = _write(conn, row["id"], cols, row)
    if not ours:
        return {"ok": False, "state": "down", "words": words("busy", site=row["site"])}
    _tell(get(row["id"]))
    if row["state"] == "ok":
        events.emit("supervisor", f"{row['site']} refuses the saved access “{row['name']}”: {why}", business_id=row["business_id"])
        _follow("broke", get(row["id"]))
    return {"ok": False, "state": "broken", "words": why}


def ending(now: float | None = None) -> list[dict]:
    """Working connections whose approval ends soon and that no renewal prolongs: a new approval is due while the old one works."""
    return rows("state='ok' AND fixed=1 AND ends_at IS NOT NULL AND ends_at-?<min(?, ?*(ends_at-coalesce(given_at, created_at)))",
                (now or time.time(), ENDING_S, ENDING_PART))


def _broken_words(row: dict) -> str:
    """Whether it is being repaired, or whom it waits for (connection_ask knows)."""
    try:
        from . import connection_ask
        return connection_ask.broken_words(row)
    except Exception:
        return words("broken", site=row["site"])


def fresh(row: dict, refused: str = "") -> dict:
    row = get(row["id"]) or row
    site = row["site"]
    if row["state"] == "off":
        raise Unavailable(words("off", site=site), 3600)
    k = keys_of(row)
    same = bool(refused) and (not re.fullmatch(r"[0-9a-f]{16}", refused) or bool(k) and
                              hashlib.sha256(k.access.encode()).hexdigest()[:16] == refused)
    if row["state"] == "ok" and same and k and not O.renewable(row["card"], k) and _look(row):
        row = get(row["id"]) or {**row, "state": "broken"}
    if row["state"] == "broken" and (same or not _lives(row, SOON_S)):
        raise Unavailable(_broken_words(row), 600)
    again = same and _may_force(row) and bool(k) and O.renewable(row["card"], k)
    if again or not _lives(row, SOON_S):
        got = renew(row["id"], force=again)
        if again and got["state"] == "broken":
            _spent(row["id"])
        row = get(row["id"])
        if not got["ok"] and (row["state"] == "broken" or not _lives(row)):
            raise Unavailable(_broken_words(row), 600) if row["state"] == "broken" else Unavailable(words("down", site=site), 60)
    k = keys_of(row)
    if not k:
        raise Unavailable(words("broken", site=site), 600)
    return {"secret": k.access, "expires_at": k.expires, "valid_for": int(k.expires - time.time()) if k.expires else None,
            "headers": O.headers(row["card"], _app(row), k), **({"client_id": row["client_id"], "client_secret": _app(row)["secret"]}
                                                                if row["card"].get("signs") else {})}


def _may_force(row: dict) -> bool:
    return time.time() - max(float(row["renewed_at"] or 0), float(row["tried_at"] or 0)) > REFUSED_AGAIN_S


_looked: dict[int, float] = {}


def _look(row: dict) -> bool:
    """A program says the site refuses a key that nothing can renew: the app tries it itself."""
    now = time.time()
    if now - _looked.get(row["id"], 0.0) < REFUSED_AGAIN_S:
        return False
    _looked[row["id"]] = now
    refused(row["name"])
    return (get(row["id"]) or row)["state"] == "broken"


def _spent(cid: int) -> dict:
    """`test` of a key that somebody calls refused."""
    for _ in range(3):
        row, t = get(cid), test(cid)
        if t["status"] not in (401, 403) or not row:
            break
        why = row["state"] == "broken" and row["words"] or t["words"]
        if _break(row, why, expires_at=time.time())["state"] == "broken":
            break
    return t


def refused(name: str, why: str = "") -> dict:
    """A robot says that the site refuses its key: one renewal, then the app looks itself."""
    row = of_name(name)
    if not row:
        return {"ok": False, "words": words("gone", name=name)}
    if row["state"] != "ok":
        return {"ok": False, "words": words("broken", site=row["site"])}
    if O.renewable(row["card"], keys_of(row)):
        got = renew(row["id"], force=_may_force(row))
        if not got["ok"]:
            if got["state"] == "broken":
                _spent(row["id"])
            return {"ok": False, "words": got["words"] or words("down", site=row["site"])}
    t = _spent(row["id"])
    if t["ok"] is False and (t["status"] in (0, 401, 403, 408, 425, 429) or t["status"] >= 500):
        return {"ok": False, "words": t["words"]}
    return {"ok": True, "words": words("right", site=row["site"])}


def test(cid: int) -> dict:
    row = get(cid)
    keys = keys_of(row) if row else None
    if not keys:
        return {"ok": False, "status": 0, "words": WORDS["no_key"], "account": ""}
    if not row["card"].get("test"):
        return {"ok": None, "status": 0, "words": WORDS["no_test"], "account": ""}
    site = row["site"]
    try:
        got = O.probe(row["card"], _app(row), keys)
    except O.Trouble as e:
        return {"ok": False, "status": e.status, "words": shown(e.words), "account": ""}
    account = shown(got["account"], 80)
    if got["ok"]:
        with _tx() as conn:
            _write(conn, cid, {"tested_at": time.time()}, row)
        _tell(get(cid))
    return {"ok": got["ok"], "status": got["status"], "account": account, "account_id": got["account_id"],
            "words": words("test_no", site=site, why=shown(got["why"])) if not got["ok"] else
            words("tested_as", site=site, account=account) if account else words("tested", site=site)}


def _other(was: dict, now: dict) -> bool:
    a, b = (was["account_id"] or "").partition(" "), (now.get("account_id") or "").partition(" ")
    if a[2] and b[2] and a[0] == b[0]:
        return a[2] != b[2]
    a, b = (" ".join(str(x["account"] or "").split()).casefold() for x in (was, now))
    return bool(a and b) and a != b


def prove(cid: int) -> dict:
    """The last look before a connection is handed over: the key works, one renewal works, and the renewed key works."""
    row = get(cid)
    site = row["site"] if row else "the site"
    if row and row["way"] == "client" and not row["keys"]:
        try:
            row = machine(cid)
        except O.Trouble as e:
            return {"ok": False, "words": shown(e.words)}
    if not row or row["state"] == "off":
        return {"ok": False, "words": words("off", site=site)}
    keys, renewed = keys_of(row), False
    if keys and not _lives(row) and O.renewable(row["card"], keys):
        got = renew(cid, force=True)
        if not got["ok"]:
            return {"ok": False, "words": got["words"]}
        row, renewed = get(cid) or row, True
    first = test(cid)
    if first["ok"] is False:
        return {"ok": False, "words": first["words"]}
    was = get(row["over"]) or row
    if _other(was, first):
        now_, was_ = first["account"], was["account"]
        if now_ == was_ or not was_:
            now_, was_ = first["account_id"].partition(" ")[2], was["account_id"].partition(" ")[2]
        return {"ok": False, "words": words("other", site=row["site"], now=now_, was=was_), "other": True}
    if keys and keys.expires and not O.renewable(row["card"], keys) and keys.expires - time.time() < SHORT_S:
        return {"ok": False, "words": words("short", site=row["site"])}
    if not renewed and keys and O.renewable(row["card"], keys):
        got = renew(cid, force=True)
        if not got["ok"]:
            return {"ok": False, "words": got["words"]}
        renewed = True
        if first["ok"] and not (again := test(cid))["ok"]:
            return {"ok": False, "words": again["words"]}
    if first["account"]:
        put(cid, account=first["account"], account_id=first["account_id"])
    if not renewed and first["ok"] is None:
        return {"ok": True, "words": WORDS["no_test"], "unproven": True} if row["way"] == "key" else \
            {"ok": False, "words": WORDS["need_test"]}
    return {"ok": True, "words": first["words"], "renewed": renewed}



def _entry_name(row: dict, asked: str, bid: str, replace: bool) -> tuple[str, dict | None]:
    """(the Vault entry a connection is read by, that entry when it is there and may be written over)."""
    want = row["name"] or asked or re.sub(r"[^a-z0-9]+", "-", row["site"].lower()).strip("-")
    had = db.q1("SELECT * FROM vault WHERE name=?", (want,))
    if not had:
        taken = any(want in vault.aliases_of(e) for e in db.q("SELECT answers_to FROM vault"))
        return (want if not taken or row["name"] else vault.own_name(want, (db.business(bid) or {}).get("name") or row["site"])), None
    if row["name"] == want or had["kind"] != "connection" and vault._in_scope(had, bid) and not vault.is_shared(had) and \
            not had.get("readonly") and (replace or not vault._has_value(had)):
        return want, had
    return vault.own_name(want, (db.business(bid) or {}).get("name") or row["site"]), None


def publish(cid: int, reg: dict, *, asked: Iterable[str] = (), replace: bool = False) -> str:
    """The Vault entry programs read, written while the job finishes (registration.complete): its name, which is the same when a crash makes the finish begin again."""
    row = get(cid)
    if not row or not row["keys"]:
        return ""
    if row["over"]:
        return _publish_over(row, reg, asked)
    keys, day, bid = keys_of(row), time.strftime("%Y-%m-%d", time.gmtime()), reg["business_id"]
    home = f"https://{row['site']}/"
    names = [n for n in dict.fromkeys([reg.get("vault_name") or "", *asked]) if n]
    want, had = _entry_name(row, names[0] if names else "", bid, replace)
    scope = (had or {}).get("scope") or bid
    also = _answers(names, want, had, scope, bid)
    if row["way"] == "key":
        return want if _publish_key(row, want, had, scope, also) else ""
    old = row["old"]
    if had and had["kind"] != "connection" and vault._has_any(had):
        old = _seal(_whole(had))
    with _tx() as conn:
        if not _write(conn, cid, {"name": want, "state": "ok", "old": old, "words": "", "renew_at": _renew_at(row, keys, time.time())}):
            return ""
        vault.put_connection(conn, want, username=row["account"] or row["login"], url=home, secret=keys.access,
                             spec=_spec(row, keys), scope=scope, answers_to=also, notes=words("note", site=row["site"], day=day))
    _tell(get(cid))
    return want


def _answers(names: list[str], want: str, had: dict | None, scope: str, bid: str) -> list[str]:
    also = list(vault.aliases_of(had))
    for n in names:
        if n != want and n not in also and vault.entry_state(n, bid) != "saved" and not vault.alias_conflict(want, [*also, n], scope):
            also.append(n)
    return also


def _whole(entry: dict) -> dict:
    """An entry of the member's as it is, to be sealed (`old`)."""
    return {k: entry[k] for k in ("kind", "username", "url", "notes", "scope", "answers_to")} | {
        "secret": vault._dec_for(entry["kind"], entry["secret"]), "spec": vault.spec_of(entry)}


def _publish_key(row: dict, want: str, had: dict | None, scope: str, also: list[str]) -> bool:
    """The ordinary entry of a plain key, with how to send it: what an access has in its headers stands in the entry's note here (`sent_as` reads it)."""
    keys, day, site, note = keys_of(row), time.strftime("%Y-%m-%d", time.gmtime()), row["site"], ""
    if had and had["kind"] != "connection" and vault._has_value(had) and vault._dec_for(had["kind"], had["secret"]) != keys.access:
        note = words("before_note", name=_aside(want, _whole(had)))
    how = ", ".join(f"{k}: {v}" for k, v in O.headers(row["card"], {"id": row["client_id"]}, O.Keys("…", "", None)).items()) \
        if row["card"].get("headers") or row["tested_at"] else ""
    cid, over = row["id"], row["over"]
    with _tx() as conn:
        rows_ = conn.execute("SELECT COUNT(*) FROM registration_connections WHERE id IN (?,?) AND state!='off'", (cid, over)).fetchone()[0]
        entry = conn.execute("SELECT kind FROM vault WHERE name=?", (want,)).fetchone()
        if rows_ < (2 if over else 1) or over and (not entry or entry[0] != "connection"):
            return False
        vault.put_connection(conn, want, kind="api_key", username=row["client_id"] or (had or {}).get("username") or "", secret=keys.access,
                             url=f"https://{site}/", spec={}, scope=scope, answers_to=also, notes=words("key_note", site=site, day=day) +
                             (words("headers_note", how=how) if how else "") + ("" if row["tested_at"] else WORDS["untried_note"]) + note)
        conn.execute("DELETE FROM registration_grants WHERE connection_id IN (?,?)", (cid, over))
        conn.execute("DELETE FROM registration_connections WHERE id IN (?,?)", (cid, over))
    return True


def sent_as(entry: dict) -> dict[str, str]:
    """The headers a program sends with a plain key: as its note says (`_publish_key`), else the usual way."""
    key, usual = str(entry.get("secret") or ""), {"Authorization": "Bearer …"}
    if not key:
        return {}
    how = str(entry.get("notes") or "").partition(WORDS["headers_note"].partition("{how}")[0].strip() + " ")[2].split("\n")[0]
    for after in ("untried_note", "before_note"):
        how = how.partition(WORDS[after].partition("{")[0])[0]
    parts = [p.partition(": ") for p in re.split(r", (?=[A-Za-z0-9\-]{1,60}: )", how.strip())]
    said = {k: v for k, _, v in parts if v and not O.bad_header(k)}
    send = said if len(said) == len(parts) and any("…" in v for v in said.values()) else usual
    return {k: v.replace("…", key) for k, v in send.items()}


def _aside(name: str, old: dict) -> str:
    """An entry of before, kept under a free name when its own is taken: that name (the same one when it was done already)."""
    base, n = f"{name}-before", 1
    while had := db.q1("SELECT * FROM vault WHERE name=?", (out := base if n == 1 else f"{base}-{n}",)):
        if had["kind"] == old["kind"] and vault._dec_for(had["kind"], had["secret"]) == old["secret"]:
            return out
        n += 1
    now, day = time.time(), time.strftime("%Y-%m-%d", time.gmtime())
    db.insert("vault", {
        "name": out, "kind": old["kind"], "username": old["username"], "url": old["url"], "scope": old.get("scope") or "*",
        "secret": vault._enc_for(old["kind"], old["secret"]) if old["secret"] else None, "created_at": now, "updated_at": now,
        "saved_at": now, "notes": " ".join(x for x in (old["notes"], words("kept_note", name=name, day=day)) if x),
        "spec": json.dumps(old["spec"], sort_keys=True, ensure_ascii=False) if old.get("spec") else ""})
    vault.forget_known()
    return out


_COPIED = ("card", "adapter", "way", "client_id", "app", "keys", "back", "login", "steps", "business_id", "expires_at", "ends_at",
           "given_at", "renewed_at", "tested_at", "fixed", "reg_id")


def _publish_over(new: dict, reg: dict, asked: Iterable[str]) -> str:
    """A proved copy takes its access's place, in one write and under the access's lease: a renewal of the old keys that is under way ends first."""
    cid = new["over"]
    if held := _take(cid, LEASE_S + 5):
        if held == "busy":
            raise RuntimeError("the access is being renewed")
        return ""
    try:
        row = get(cid)
        entry = db.q1("SELECT * FROM vault WHERE name=? AND kind='connection'", (row["name"],))
        if not entry or row["state"] not in ("ok", "broken"):
            return ""
        missing = [s for s in row["card"].get("scopes") or [] if s not in (new["card"].get("scopes") or [])]
        if missing and row["reg_id"] != new["over_reg"]:
            raise Overtaken(missing)
        name, day, bid = row["name"], time.strftime("%Y-%m-%d", time.gmtime()), new["business_id"]
        names = [n for n in dict.fromkeys([reg.get("vault_name") or "", *asked]) if n]
        also, keys, was = _answers(names, name, entry, entry["scope"], bid), keys_of(new), keys_of(row)
        if new["way"] == "key":
            if row["old"]:
                _aside(name, _open(row["old"]))
            if not _publish_key(new, name, entry, entry["scope"], also):
                return ""
            _hide(row, was)
            return name
        pages = list(dict.fromkeys([*db.jload(row["pages"], []), *db.jload(new["pages"], [])]))[-20:]
        now, who = time.time(), new["account"] or row["account"]
        cols = {**{k: new[k] for k in _COPIED}, "card": json.dumps(new["card"], ensure_ascii=False), "pages": json.dumps(pages),
                "account": who, "account_id": new["account_id"] or row["account_id"], "state": "ok", "words": "", "fails": 0,
                "odd_since": None, "renew_at": _renew_at({**new, "id": cid}, keys, now),
                **({"prev": _seal({"access": was.access, "until": now + PREV_S})} if was and was.access != keys.access else {})}
        with _tx() as conn:
            there = conn.execute("SELECT 1 FROM vault WHERE name=? AND kind='connection'", (name,)).fetchone()
            if not there or not _write(conn, cid, cols):
                return ""
            vault.put_connection(conn, name, username=who or new["login"], url=entry["url"], secret=keys.access,
                                 spec=_spec({**row, "account": who}, keys), scope=entry["scope"], answers_to=also,
                                 notes=words("note", site=row["site"], day=day))
            conn.execute("DELETE FROM registration_grants WHERE connection_id=? AND used_at IS NULL", (new["id"],))
            conn.execute("DELETE FROM registration_connections WHERE id=?", (new["id"],))
        _hide(row, was)
        _tell(get(cid))
        return name
    finally:
        _let_go(cid)


def removed(name: str) -> None:
    readers = _readers(db.q1("SELECT * FROM vault WHERE name=?", (name,)))
    for row in rows("name=? AND state!='off'", (name,)):
        _end(row, readers=readers)


def disconnect(cid: int, *, member: bool = True) -> dict | None:
    from . import connection_ask
    row = get(cid)
    if not row or row["state"] == "off":
        return None
    entry = db.q1("SELECT * FROM vault WHERE name=?", (row["name"],)) if row["name"] else None
    readers = _readers(entry)
    if entry and entry["kind"] == "connection":
        with _tx() as conn:
            conn.execute("DELETE FROM vault WHERE name=? AND kind='connection'", (row["name"],))
            if member:
                connection_ask.write_no(conn, row["site"], readers or [row["business_id"]])
        _bring_back(row, entry)
    _end(row, readers=readers, member=member)
    return get(cid)


def _bring_back(row: dict, entry: dict | None = None) -> None:
    """The entry that an access had replaced is there again: under its name, or beside it when something else stands there now."""
    try:
        old = _open(row["old"])
    except Exception:
        return
    if not old:
        return
    name, scope = row["name"], (entry or old).get("scope") or row["business_id"]
    if there := db.q1("SELECT * FROM vault WHERE name=?", (name,)):
        if vault._dec_for(there["kind"], there["secret"]) != old["secret"]:
            _aside(name, {**old, "scope": scope})
        return
    kw = {"kind": old["kind"], "username": old["username"], "secret": old["secret"] or None, "url": old["url"], "notes": old["notes"],
          "scope": scope}
    try:
        vault.put(name, **kw, answers_to=vault.aliases_of(entry or old))
    except ValueError:
        _aside(name, {**old, "scope": scope})


def saved_over(name: str) -> None:
    """The member saved an entry of their own over one of these while the feature is switched off (vault.put, after its write): the access is over, and what it had replaced is kept beside the new entry."""
    for row in rows("name=? AND state!='off'", (name,)):
        _bring_back(row)
        _end(row, readers=_readers(db.q1("SELECT * FROM vault WHERE name=?", (name,))))


def _readers(entry: dict | None) -> list[str]:
    """The businesses that may use an entry."""
    return [b["id"] for b in db.businesses() if vault._in_scope(entry, b["id"])] if entry else []


def _end(row: dict, readers: Iterable[str] = (), *, member: bool = True) -> None:
    """The access is over."""
    from . import connection_ask
    bids = (list(readers) or [row["business_id"]]) if member else []
    with _tx() as conn:
        had = conn.execute("SELECT keys FROM registration_connections WHERE id=?", (row["id"],)).fetchone()
        _write(conn, row["id"], {"state": "off", "app": None, "keys": None, "prev": None, "old": None, "renew_at": None})
        conn.execute("UPDATE registration_grants SET used_at=?, answer='ended', verifier=NULL WHERE connection_id=? AND used_at IS NULL",
                     (time.time(), row["id"]))
        connection_ask.write_no(conn, row["site"], bids)
    keys = _keys_or_none({"keys": had[0]}) if had else None
    _hide(row, keys)
    _tell(get(row["id"]))
    _follow("disconnected", get(row["id"]), bids)
    _tell_site(row, keys)


def end_all(why: str = "") -> int:
    from . import connection_ask
    begun = [(r, _keys_or_none(r)) for r in rows("state='new' AND keys IS NOT NULL")]
    n = connection_ask.end_jobs()
    for row in rows("state IN ('ok','broken')"):
        disconnect(row["id"], member=False)
        n += 1
    for row in rows("state='new'"):
        wipe(row["id"])
    for row, keys in begun:
        if row["over"]:
            _dropped(row, keys)
    if n:
        events.emit("supervisor", f"{n} kept accesses to websites, and jobs for one, were ended. {why}".strip())
    return n


def forget_business(b: dict) -> None:
    """The business is deleted: what was begun for it goes; what other businesses still read is repaired in one of theirs."""
    for row in rows("business_id=? AND state!='off'", (b["id"],)):
        entry = db.q1("SELECT scope FROM vault WHERE name=?", (row["name"],)) if row["name"] else None
        if row["state"] == "new":
            wipe(row["id"])
            continue
        ids = [] if not entry else [x["id"] for x in db.businesses()] if vault.is_all(entry["scope"]) else vault.scope_ids(entry["scope"])
        other = next((x for x in ids if x != b["id"] and db.business(x)), None)
        if other:
            put(row["id"], business_id=other, login="")
        else:
            disconnect(row["id"], member=False)


def wipe(cid: int | None) -> None:
    if cid is None or not (row := get(cid)) or row["state"] != "new":
        return
    with _tx() as conn:
        had = conn.execute("SELECT keys FROM registration_connections WHERE id=? AND state='new'", (cid,)).fetchone()
        if not had:
            return
        conn.execute("DELETE FROM registration_grants WHERE connection_id=?", (cid,))
        conn.execute("DELETE FROM registration_connections WHERE id=?", (cid,))
    _dropped(row, _keys_or_none({"keys": had[0]}))


def _keys_or_none(row: dict) -> O.Keys | None:
    try:
        return keys_of(row)
    except Exception:
        return None


def _secrets(app: dict) -> list[str]:
    return [v for k, v in app.items() if k == "secret" or k != "client_id" and isinstance(v, str) and len(v) >= 8]


def secret_values() -> list[str]:
    """Every value kept here, masked wherever a Vault value is (vault.KNOWN_SOURCES)."""
    if not db.q1("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registration_connections'"):
        return []
    out, now = set(), time.time()
    for r in db.q("SELECT id, app, keys, prev, old FROM registration_connections WHERE app IS NOT NULL OR keys IS NOT NULL OR "
                  "prev IS NOT NULL OR old IS NOT NULL"):
        for col in ("app", "keys", "prev", "old"):
            try:
                v = _open(r[col]) or {}
            except Exception:
                continue
            if col == "prev" and float(v.get("until") or 0) < now:
                continue
            out |= {str(v.get(k) or "") for k in ("secret", "access", "refresh")} | set(_secrets(v) if col == "app" else ())
            out |= set(str(v.get("secret") or "").split()) if col == "old" else set()
    for g in db.q("SELECT verifier FROM registration_grants WHERE verifier IS NOT NULL AND used_at IS NULL AND expires_at>?", (now,)):
        try:
            out.add(_open(g["verifier"]) or "")
        except Exception:
            continue
    return sorted((v for v in out if len(v) >= 6), key=len, reverse=True)



_ticked = {"at": 0.0}


def due() -> bool:
    if not offered() or time.time() - _ticked["at"] < TICK_S:
        return False
    _ticked["at"] = time.time()
    return True


def _wanted(row: dict, now: float) -> bool:
    """A connection the timer renews now: one that something read lately, or that was not renewed for a day (so that the site's no is heard, and the approval does not lapse)."""
    entry = db.q1("SELECT scope, last_used_at FROM vault WHERE name=?", (row["name"],))
    if not entry:
        return False
    ids = vault.scope_ids(entry["scope"])
    if not vault.is_all(entry["scope"]) and not any(db.business(b) for b in ids):
        return False
    idle = now - float(entry["last_used_at"] or 0) > IDLE_S
    lapses = row["ends_at"] and row["ends_at"] - now < 3 * IDLE_S
    return not idle or bool(lapses) or now - float(row["renewed_at"] or 0) >= IDLE_S


def tick(now: float | None = None) -> None:
    """The supervisor's pass: the renewals that are due."""
    if not offered():
        return
    now = now or time.time()
    todo = [r for r in rows("state='ok' AND renew_at IS NOT NULL AND renew_at<=? AND (renewing_until IS NULL OR renewing_until<?)",
                            (now, now)) if _wanted(r, now)]
    if todo:
        with concurrent.futures.ThreadPoolExecutor(AT_ONCE, thread_name_prefix="connection-renew") as pool:
            for f in [pool.submit(renew, r["id"], force=True) for r in todo]:
                try:
                    f.result()
                except Exception as e:
                    events.emit("error", f"a connection could not be renewed: {type(e).__name__}")
    if db.q1("SELECT 1 FROM registration_grants WHERE expires_at<?", (now - 7 * 86400,)):
        db.x("DELETE FROM registration_grants WHERE expires_at<?", (now - 7 * 86400,))


def stop(wait_s: float = WAIT_S) -> None:
    """The app ends: no renewal begins any more, and the ones under way store what the site gave them."""
    until = time.time() + wait_s
    with _way_lock:
        _under_way["stop"] = True
        while _under_way["n"] and (left := until - time.time()) > 0:
            _way_lock.wait(left)


def review(now: float, apply: bool = True) -> list[dict]:
    """[{check, problem, evidence, fix, applied}]: rows nothing moves on (reconcile)."""
    out = []

    def say(row: dict, problem: str, fix: str, fn: Any = None) -> None:
        if apply and fn:
            fn()
        out.append({"check": "connections", "problem": problem, "evidence": f"connection {row['id']} ({row['site']})", "fix": fix,
                    "applied": bool(apply and fn)})
    for r in rows("state='new' AND updated_at<?", (now - NEW_KEEP_S,)):
        if not R.rows("id=? AND ended_at IS NULL", (r["reg_id"],)):
            say(r, "an access that was never finished still keeps its values", "wiped", lambda r=r: wipe(r["id"]))
    for r in rows("state IN ('ok','broken')"):
        entry = db.q1("SELECT kind FROM vault WHERE name=?", (r["name"],))
        if not entry or entry["kind"] != "connection":
            say(r, "the Vault entry of an access is gone", "the access is ended, what it had replaced is there again",
                lambda r=r: (_bring_back(r), _end(r, member=False)))
        elif r["renew_at"] and r["renew_at"] < now - 6 * 3600 and not r["fails"] and offered() and _wanted(r, now):
            say(r, "a renewal is hours late", "none: the next pass renews it")
    for e in db.q("SELECT name FROM vault WHERE kind='connection'"):
        if not rows("name=? AND state IN ('ok','broken')", (e["name"],)):
            fn = lambda n=e["name"]: (db.x("DELETE FROM vault WHERE name=? AND kind='connection'", (n,)),
                                      vault.forget_known())
            say({"id": "none", "site": e["name"]}, "a Vault entry of an access that is over", "deleted", fn)
    return out
