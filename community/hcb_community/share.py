"""What the member agrees to send, to improve HyperC's models: asked first, shown, held back for a day (DESIGN.md section 12).

One switch, off, stands for all that is sent to HyperC to improve its models. Three kinds are made here: the businesses' descriptions,
the programs robots wrote, and robots' conversations. The app sends the other three itself (seeds.PRIVACY). An item is one JSON document. It is built and masked here (share_mask.py), waits HOLD_S in the outbox, where the
member can read and remove it, and then goes to HyperC under a random number: never the account, never the install's id.

Nothing is built that must not be sent: what a model of HOLD_SOURCES made or may have made, what nobody knows the maker of, a
business on another member's market, the Business chat, HyperC Bot, partners' letters, and what cannot be masked for certain. While HyperC does not take such
data, the choice is kept and nothing is built."""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import sqlite3
import sys
import threading
import time
from typing import Any, Iterable

from fastapi import APIRouter, Body, HTTPException, Request, Response

from . import VERSION, seeds, share_mask, shared

router = APIRouter()

KINDS = ("description", "code", "conversation")
# A wider text raises it: an older yes no longer counts, and the page asks again. 2 (2026-12-28): how long HyperC keeps it, who reads it,
# and that its models may be published. The first published text; 1 was in builds for tests only.
CONSENT_VERSION = 2
HOLD_SOURCES = {"openai", "anthropic"}  # whose terms restrict training other companies' models on their output
KNOWN = {"hyperc", "local", "openai", "anthropic"}         # ("other": nobody read its maker's terms, so it is held as well)
FILE, STORE = "share.json", "share.sqlite"
AUTHORS = "authors.json"                # what the member made on their own page, by its id (`_note`)
PATH = "/v1/community-data"
FEATURE = "community_data"
DAY = 86400.0
HOLD_S = DAY                            # an item waits this long before it is sent
QUIET_S = 3600.0                        # a changed text or program is taken once it stayed the same for so long
ASK_S = 6 * 3600.0                      # how often HyperC is asked whether it takes the data by now
FIRST_S, PASS_S = 60.0, 600.0
KEEP_S = 30 * DAY                       # a sent item can be read here for so long
AGAIN_S = (600.0, 3600.0, 21600.0, DAY)
GIVE_UP_S = 7 * DAY
ITEM_MAX = 1_000_000
DAILY_MAX, WAITING_MAX = 20_000_000, 200_000_000
TEXT_MAX, FILE_MAX, FILES_MAX, EVENT_MAX = 64_000, 200_000, 200, 8_000

HELD = {
    "provider": "Items made with ChatGPT or Claude are not sent. The terms of OpenAI and Anthropic restrict training other companies' "
                "models on what their models write.",
    "unknown": "Items are not sent when the app does not know who or which model made them, or whether its maker allows this.",
    "market": "Businesses on another member's market are not sent. Its texts and programs belong to that member.",
    "letters": "Conversations in which a robot worked with a supplier's permission or letter are not sent.",
    "unsafe": "Items the app could not check for passwords and keys are not sent.",
}
NOT_OFFERED = "HyperC does not take descriptions, code and conversations now, so none of them is sent. Your choice is saved."
NOT_ASKED = ("HyperC could not be asked yet whether it takes descriptions, code and conversations. None of them is sent before it says yes. "
             "Your choice is saved.")
DAMAGED = ("The list of what waits and what was sent was damaged, so everything here was turned off. HyperC is asked to delete what it has. "
           "You can turn it on again. Items you removed before are then made again.")
ONLY_MEMBER = "Only you can do this, on this app's own page."

_lock = threading.RLock()
_worker: tuple[threading.Thread, threading.Event, threading.Event] | None = None


# ---------------------------------------------------------------------------------------------------------------------
# the choice, and the outbox
# ---------------------------------------------------------------------------------------------------------------------

def _state() -> dict:
    s = shared.read_json(FILE, {})
    return s if isinstance(s, dict) else {}


def _save(**kv: Any) -> dict:
    with _lock:
        s = {**_state(), "v": 1, **kv}
        s = {k: v for k, v in s.items() if v is not None}
        shared.write_json(FILE, s)
        return s


def _given_up(s: dict) -> dict:
    """All off, and the number is on the list of those HyperC is asked to delete."""
    ask = [*(s.get("forget") or [])]
    if s.get("share_id") and s.get("asked"):
        ask.append({"share_id": s["share_id"], "token": s["token"]})
    return {"consent": None, "share_id": None, "token": None, "since": None, "asked": None, "forget": ask or None}


def _kinds(s: dict) -> dict[str, bool]:
    c = s.get("consent") or {}
    now = c.get("version") == CONSENT_VERSION
    return {k: now and (c.get("kinds") or {}).get(k) is True for k in KINDS}


SCHEMA = """
CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, kind TEXT NOT NULL, business_id TEXT NOT NULL, ref TEXT NOT NULL,
  sha TEXT NOT NULL, body BLOB, bytes INTEGER NOT NULL, masked TEXT NOT NULL, made_at REAL NOT NULL, send_after REAL NOT NULL,
  state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, error TEXT, sent_at REAL,
  there INTEGER NOT NULL DEFAULT 0, anew INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS seen (kind TEXT, business_id TEXT, sha TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(kind, business_id));
CREATE TABLE IF NOT EXISTS held (kind TEXT, ref TEXT, why TEXT NOT NULL, PRIMARY KEY(kind, ref));
"""
# items.state: ready | sent | refused | removing (HyperC is asked to delete it) | removed (stays, so that it is never made again)
# items.there: HyperC has it, or may have it. items.anew: once HyperC deleted it, it may be made again


def _open(p: pathlib.Path) -> sqlite3.Connection:
    if not p.exists():
        os.close(os.open(p, os.O_CREAT | os.O_RDWR, 0o600))
    c = sqlite3.connect(p, timeout=20)
    try:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA secure_delete=ON")           # (a removed item leaves nothing in the file)
        c.executescript(SCHEMA)
    except BaseException:
        c.close()
        raise
    return c


def _damaged(e: sqlite3.Error) -> bool:
    return (getattr(e, "sqlite_errorcode", None) or 0) & 255 in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT)


def _start_over(p: pathlib.Path) -> None:
    """The outbox is damaged: a new one, and no copy of the old one's texts. What the member had removed is no longer known,
    so nothing goes on by itself: all is off, and HyperC is asked to delete what it has, as with `forget`."""
    s = _state()
    if s.get("share_id"):
        _save(**_given_up(s), problem=DAMAGED)
        seeds.agree(False)
    for f in (p, p.with_name(p.name + "-journal")):
        f.unlink(missing_ok=True)


@contextlib.contextmanager
def _db():
    p = shared.base() / STORE
    with _lock:
        try:
            c = _open(p)
        except sqlite3.DatabaseError as e:
            if not _damaged(e):
                raise
            _start_over(p)
            c = _open(p)
        try:
            with c:
                yield c
        except sqlite3.DatabaseError as e:
            if _damaged(e):                            # (deeper in the file: the next call finds a new one)
                c.close()
                _start_over(p)
            raise
        finally:
            c.close()


def _rows(sql: str, *args: Any) -> list[dict]:
    with _db() as c:
        return [dict(r) for r in c.execute(sql, args)]


def _do(sql: str, *args: Any) -> int:
    with _db() as c:
        return c.execute(sql, args).rowcount


# ---------------------------------------------------------------------------------------------------------------------
# who made it
# ---------------------------------------------------------------------------------------------------------------------

_THEIRS = ((re.compile(r"(?i)claude|anthropic"), "anthropic"),
           (re.compile(r"(?i)(?<![a-z0-9])(?:gpt-?(?!oss)[\w.]|chatgpt|o[1-9](?![0-9a-z])|openai/(?!gpt-oss)|text-davinci)"), "openai"))
_LOCAL = {"ollama", "lmstudio", "vllm"}


def _by_name(source: str, model: str) -> str:
    """The same models are also sold by others (OpenRouter, HyperC): the name says so."""
    return next((s for rx, s in _THEIRS if rx.search(model or "")), source)


def _of_run(run: dict) -> str:
    from . import agents_own
    ask = getattr(agents_own, "source_of", None)
    try:
        said = ask(run) if ask else None
    except Exception:  # noqa: BLE001 - not known is an answer: the item is held
        said = None
    return _by_name(said if said in KNOWN else "unknown", str(run.get("model") or ""))


def _of_model(model: str) -> str:
    """Of a call beside a robot's own: the supervisor's, a title, a chat turn."""
    source = "hyperc"
    if model.startswith("own/"):
        from .models import registry
        t = registry.find(model)
        kind = t.provider["kind"] if t else ""
        source = "unknown" if not t else {"openai": "openai", "chatgpt": "openai", "anthropic": "anthropic"}.get(kind, "local" if kind in _LOCAL else "other")
    return _by_name(source, model)


RUN = "id, business_id, thread_id, kind, role, stage, status, signal, model, runtime, meta, prompt, summary, error, tokens_in, tokens_out, created_at, started_at, ended_at"


def _sources(bid: str, run: dict | None = None, seen: frozenset[str] = frozenset()) -> set[tuple[str, str]]:
    """{(source, model)} of everything that made a business what it is, or of one run with what the app asked beside it."""
    from bizbuilder import db
    runs = [run] if run else db.q("SELECT id, business_id, kind, role, runtime, model, meta, created_at, started_at FROM runs WHERE business_id=? "
                                  "AND started_at IS NOT NULL AND kind NOT IN ('collector','scheduler')", (bid,))
    asked = db.q("SELECT DISTINCT model FROM usage WHERE run_id=?", (run["id"],)) if run else \
        db.q("SELECT DISTINCT model FROM usage WHERE business_id=?", (bid,))
    out = {(_of_run(r), str(r.get("model") or "")) for r in runs}
    out |= {(_of_model(str(u["model"] or "")), str(u["model"] or "")) for u in asked}
    return out if run else out | _handed_on(bid, seen | {bid})


UNKNOWN = ("unknown", "")


def _handed_on(bid: str, seen: frozenset[str]) -> set[tuple[str, str]]:
    """What came into a business without a run of its own: from the one it is a copy of or was merged with, from the Business
    chat, from an outside agent. UNKNOWN when the app cannot say who wrote what it began with, or a later text of it."""
    from bizbuilder import db
    b = db.business(bid)
    if not b:
        return {UNKNOWN}                               # (deleted, and who made it went with it)
    meta, noted = b["meta"] or {}, _authors().get(bid)
    source = meta.get("clone_of")
    out = set()
    if noted is False or not noted and (not source or meta.get("variant_of")):     # (a variant may begin with a text of its own)
        out.add(UNKNOWN)
    by = [(meta.get(k) or {}).get("by") for k in ("description_changed", "market_summary")]
    by += [r["by"] for r in db.q("SELECT DISTINCT by FROM p34_descriptions WHERE business_id=? AND reason!='copied'", (bid,))]
    if not all(_known_hand(x) for x in by):
        out.add(UNKNOWN)
    froms = [source] if source else []
    froms += [((db.jload(r["plan"], {}) or {}).get("source") or {}).get("id") or "" for r in
              db.q("SELECT plan FROM market_merges WHERE business_id=? AND purpose='business'", (bid,))]
    for x in froms:
        if x not in seen:
            out |= _sources(x, seen=seen)
    for r in db.q("SELECT id, business_id, kind, role, runtime, model, meta, created_at, started_at FROM runs WHERE role='biz_chat' AND started_at IS NOT NULL "
                  "AND CASE WHEN json_valid(meta) THEN json_extract(meta, '$.chat.business_id') END=?", (bid,)):
        out |= _sources(bid, r)
    return out


def _known_hand(by: Any) -> bool:
    """The member's own, or a robot's of this business, whose run says more. Not an agent's, nor an assistant's reply the member
    brought in ("member (from the reviewed .md)")."""
    by = str(by or "").lower().removeprefix("the ")
    return by in ("", "member") or by.startswith("robot") and "reviewed .md" not in by


# how the app's prompts name who an instruction or an answer is from, when that is not the member (caller.third_person)
_AGENTS_WORDS = re.compile(r"(?i)the member's (?:agent|market store robot) \(|an agent that did not name itself")


def _authors() -> dict:
    """{id: True, a market's created_at, or False once an agent wrote into the business}."""
    a = shared.read_json(AUTHORS, {})
    return a if isinstance(a, dict) else {}


def _note(what: str, value: Any) -> None:
    with _lock:
        shared.write_json(AUTHORS, {**_authors(), what: value})


def _noted(what: str, value: Any) -> None:
    """The same for what is made already: without the note it is held, and that is no reason to fail."""
    with contextlib.suppress(OSError):
        _note(what, value)


def _why_held(sources: Iterable[tuple[str, str]]) -> str:
    s = {x for x, _ in sources}
    return "provider" if s & HOLD_SOURCES else "unknown" if s - KNOWN else ""


# ---------------------------------------------------------------------------------------------------------------------
# an item
# ---------------------------------------------------------------------------------------------------------------------

class Held(Exception):
    """This must not be sent; `why` is a key of HELD."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


# the member's own talks, partners' letters, a service's builder, a website's sign-up with the owner's papers, suppliers' letters,
# buyers' messages and orders.
# What the app calls private stands in a module that this edition does not have: a test in HyperC's repository compares the two
PRIVATE_ROLES = {"bot_codex", "biz_chat", "process_talk", "ugs_builder", "register", "listings", "live_watch"}
PRIVATE_PREFIXES = ("bot", "chat", "register:")
SAID = ("message", "reasoning", "plan", "command", "tool", "file_change", "supervisor", "error")
SKIP_DIRS = {"data", "fits", "menu_runs", "skills", "node_modules", "venv", "env", "site-packages", "tmp", "cache", "raw", "images", "letters"}
_NAMED = re.compile(r"[\w./\\-]+\.(?:py|sh|bash|js|mjs|ts|sql)\b")


def _market(b: dict) -> str:
    """HyperC's market by its id, "own" for the member's; another member's is not theirs to give."""
    from bizbuilder import markets
    mid = str(b["market_id"] or "")
    if mid.startswith("byom-"):
        return "own"
    if any(m.get("id") == mid and m.get("owner") == "hyperc" for m in markets._bundled().get("markets") or []):
        return mid
    raise Held("market")


def _inside(folder: str, p: pathlib.Path) -> bool:
    """A file of its own below `folder`: no link, neither it nor a folder above it."""
    try:
        rel = p.relative_to(folder)
        return p.is_file() and not p.is_symlink() and os.path.realpath(p) == os.path.join(os.path.realpath(folder), *rel.parts)
    except (OSError, ValueError):
        return False


def _read(folder: str, p: pathlib.Path, limit: int) -> str | None:
    try:
        if not _inside(folder, p) or p.stat().st_size > limit:
            return None
        return p.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _description(b: dict) -> dict:
    folder = pathlib.Path(b["folder"])
    text = _read(b["folder"], folder / "business_description.md", 4 * TEXT_MAX) or b["description"] or ""
    summary = _read(b["folder"], folder / "market_summary.md", 4 * TEXT_MAX) or ""
    return {k: v for k, v in (("description", text.strip()), ("summary", summary.strip())) if v}


def _code(b: dict) -> dict:
    """The programs below collectors/ and monitors/ and those the app starts, with how often it does."""
    from bizbuilder import db
    folder = pathlib.Path(b["folder"])
    jobs = [{"kind": "collector", "name": r["name"], "command": r["command"], "every_minutes": r["every_minutes"]}
            for r in db.q("SELECT name, command, every_minutes FROM collectors WHERE business_id=? ORDER BY name", (b["id"],))]
    jobs += [{"kind": "monitor", "name": r["name"], "every_minutes": r["every_minutes"], **{k: r[k] for k in ("script", "prompt") if r[k]}}
             for r in db.q("SELECT name, script, prompt, every_minutes FROM monitors WHERE business_id=? ORDER BY name", (b["id"],))]
    found: set[pathlib.Path] = set()
    for top in ("collectors", "monitors"):
        for at, dirs, names in os.walk(folder / top):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith((".", "__"))]
            found |= {pathlib.Path(at, n) for n in names}
    for j in jobs:
        for n in _NAMED.findall(f"{j.get('command') or ''} {j.get('script') or ''}"):
            found.add(pathlib.Path(os.path.normpath(folder / n.replace("\\", "/"))))
    files = {}
    for p in sorted(found):
        if p.suffix.lower() not in share_mask.CODE or not _inside(b["folder"], p) or len(files) >= FILES_MAX:
            continue
        rel = p.relative_to(folder)
        if any(d in SKIP_DIRS or d.startswith(".") for d in rel.parts[:-1]):
            continue
        text = _read(b["folder"], p, FILE_MAX)
        if text and text.strip():
            files[rel.as_posix()] = {"path": rel.as_posix(), "language": share_mask.CODE[p.suffix.lower()], "text": text}
    return {"jobs": jobs, "files": list(files.values())} if files else {}


def _conversation(run: dict, quiet: bool) -> dict:
    """What the robot was told, thought, did and said. What its commands printed stays here: that is collected data.
    `quiet`: without the prompt, in which the app may quote what an earlier model wrote."""
    from bizbuilder import db
    said = []
    for e in db.q(f"SELECT kind, text, data FROM events WHERE run_id=? AND kind IN ({','.join('?' * (len(SAID) + 1))}) ORDER BY id LIMIT 20000",
                  (run["id"], *SAID, "output")):
        if e["kind"] == "output":
            code = (db.jload(e["data"], {}) or {}).get("exit_code")
            said.append({"kind": "output", "exit_code": code if isinstance(code, int) else None, "bytes": len((e["text"] or "").encode())})
        elif (e["text"] or "").strip():
            said.append({"kind": e["kind"], "text": e["text"]})
    if not any(e["kind"] in ("message", "reasoning") for e in said):
        return {}
    facts = {k: run[k] for k in ("kind", "role", "stage", "status", "signal", "tokens_in", "tokens_out")}
    texts = {k: run[k] for k in ("prompt", "summary", "error") if run[k] and not (quiet and k == "prompt")}
    return {**facts, "seconds": round((run["ended_at"] or 0) - (run["started_at"] or 0)), **({"prompt_left_out": True} if quiet else {}), **texts, "events": said}


def _short(s: str, limit: int) -> str:
    """The first three quarters of what fits, and the end."""
    raw = s.encode()
    if len(raw) <= limit:
        return s
    a = limit * 3 // 4
    return raw[:a].decode(errors="ignore") + f"\n… [{len(raw) - limit} bytes left out]\n" + raw[len(raw) - (limit - a):].decode(errors="ignore")


def _masked(m: share_mask.Masker, kind: str, content: dict) -> dict:
    """`content` without secrets. A program that cannot be read is not in it."""
    if kind != "code":
        return m.obj(content)
    files = []
    for f in content["files"]:
        text = m.file(f["text"], f["language"])
        if text is not None:
            files.append({"path": m.text(f["path"]), "language": f["language"], "text": text})
    return {"jobs": m.obj(content["jobs"]), "files": files} if files else {}


def _again(m: share_mask.Masker, item: dict) -> dict:
    """A finished item once more, just before it is sent: the Vault may have a new entry."""
    c = item["content"]
    if item["kind"] != "code":
        return m.obj(c)
    return {"jobs": m.obj(c["jobs"]), "files": [{**f, "path": m.text(f["path"]), "text": m.text(f["text"], f["language"] != "shell")} for f in c["files"]]}


def _fit(kind: str, content: dict, room: int) -> bool:
    """Cut `content` to `room` bytes. True when something was left out."""
    size = lambda x: len(json.dumps(x, ensure_ascii=False).encode()) + 2          # noqa: E731
    cut = False
    if kind == "code":
        files = content["files"]
        while files and size(content) > room:
            files.remove(max(files, key=lambda f: len(f["text"])))
            cut = True
        return cut
    for k, v in content.items():
        if isinstance(v, str) and len(v.encode()) > TEXT_MAX:
            content[k], cut = _short(v, TEXT_MAX), True
    events = content.get("events") or []
    for e in events:
        if len(e.get("text", "").encode()) > EVENT_MAX:
            e["text"], cut = _short(e["text"], EVENT_MAX), True
    left = room - size({**content, "events": []})
    sizes = [size(e) for e in events]
    if sum(sizes) > left:
        head, n = 0, 0
        while head < len(events) and n + sizes[head] <= left / 4:
            n += sizes[head]
            head += 1
        tail = len(events)
        while tail > head and n + sizes[tail - 1] <= left - 100:
            tail -= 1
            n += sizes[tail]
        content["events"], cut = [*events[:head], {"kind": "left_out", "events": tail - head}, *events[tail:]], True
    return cut


def _masker(b: dict | None, s: dict) -> share_mask.Masker:
    return share_mask.from_app((s.get("token") or "", s.get("share_id") or ""), {b["folder"]: "<business>", os.path.realpath(b["folder"]): "<business>"} if b else None)


def _tag(bid: str, token: str) -> str:
    return hmac.new(token.encode(), bid.encode(), hashlib.sha256).hexdigest()[:16]


def _make(kind: str, b: dict, content: dict, sources: set[tuple[str, str]], s: dict, now: float) -> tuple[bytes, dict] | None:
    """(the bytes that are sent, what was taken out). None when nothing is left to send."""
    market = _market(b)
    m = _masker(b, s)
    content = _masked(m, kind, content)
    if not content:
        return None
    models = [{"source": src, "model": m.text(re.sub(r"^own/[^/]+/", "", model))} for src, model in sorted(sources)][:20]
    item = {"v": 1, "consent": CONSENT_VERSION, "kind": kind, "business": _tag(b["id"], s["token"]), "market": market,
            "made_at": datetime.datetime.fromtimestamp(now, datetime.UTC).date().isoformat(), "app": VERSION,
            "platform": {"win32": "windows", "darwin": "mac"}.get(sys.platform, "linux"), "models": models, "masked": dict(m.counts), "cut": False, "content": content}
    item["cut"] = _fit(kind, content, ITEM_MAX - 6000)
    body = json.dumps(item, ensure_ascii=False).encode("utf-8", "replace")
    if len(body) > ITEM_MAX or kind == "code" and not content["files"]:
        return None
    return body, dict(m.counts)


# ---------------------------------------------------------------------------------------------------------------------
# the outbox is filled
# ---------------------------------------------------------------------------------------------------------------------

def _businesses(s: dict) -> list[dict]:
    from bizbuilder import db
    out = set(s.get("excluded") or [])
    return [b for b in db.businesses() if b["id"] not in out]


def _id(s: dict, kind: str, ref: str) -> str:
    return hashlib.sha256(f"{s['share_id']}:{kind}:{ref}".encode()).hexdigest()[:32]


def _hold(kind: str, ref: str, why: str) -> None:
    _do("INSERT OR REPLACE INTO held VALUES(?,?,?)", kind, ref, why)


def _put(kind: str, b: dict, ref: str, sha: str, content: dict, sources: set, s: dict, now: float) -> None:
    try:
        made = _make(kind, b, content, sources, s, now)
    except Held as e:
        return _hold(kind, ref, e.why)
    except Exception:  # noqa: BLE001 - whatever stopped the check for secrets: no check, no item
        return _hold(kind, ref, "unsafe")
    if made is None:
        return None
    body, masked = made
    with _lock, _db() as c:
        has = _state()                                 # (the member may have changed their mind meanwhile)
        if has.get("share_id") != s["share_id"] or not _kinds(has)[kind] or b["id"] in (has.get("excluded") or []):
            return None
        c.execute("DELETE FROM held WHERE kind=? AND ref=?", (kind, ref))
        c.execute("INSERT INTO items(id, kind, business_id, ref, sha, body, bytes, masked, made_at, send_after, state) VALUES(?,?,?,?,?,?,?,?,?,?,'ready') "
                  "ON CONFLICT(id) DO UPDATE SET sha=excluded.sha, body=excluded.body, bytes=excluded.bytes, masked=excluded.masked, made_at=excluded.made_at, "
                  "send_after=excluded.send_after, state='ready', attempts=0, next_at=0, error=NULL, anew=0",
                  (_id(s, kind, ref), kind, b["id"], ref, sha, body, len(body), json.dumps(masked), now, now + HOLD_S))
    return None


def _build_text(kind: str, b: dict, s: dict, now: float) -> None:
    """A description or the programs of a business: made once, and again when they changed and stayed so for a while."""
    old = _rows("SELECT sha, state FROM items WHERE id=?", _id(s, kind, b["id"]))
    if old and old[0]["state"] in ("removed", "removing"):
        return
    try:
        _market(b)
        sources = _sources(b["id"])
        why = _why_held(sources)
        if why:
            raise Held(why)
    except Held as e:
        _unqueue("id=?", _id(s, kind, b["id"]))
        return _hold(kind, b["id"], e.why)
    content = _description(b) if kind == "description" else _code(b)
    if not content:
        return
    sha = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    seen = _rows("SELECT sha, at FROM seen WHERE kind=? AND business_id=?", kind, b["id"])
    if old and old[0]["sha"] == sha:
        return
    if old or seen:
        _unqueue("id=?", _id(s, kind, b["id"]))        # (what waits is what was just changed: it does not go)
        if not seen or seen[0]["sha"] != sha:
            _do("INSERT OR REPLACE INTO seen VALUES(?,?,?,?)", kind, b["id"], sha, now)
            return
        if now - seen[0]["at"] < QUIET_S:
            return
    _put(kind, b, b["id"], sha, content, sources, s, now)


def _unqueue(where: str, *args: Any) -> None:
    """Items that wait do not go any more, and can be made again. An earlier version that HyperC has stays there; what may have
    arrived although no answer came is taken back."""
    with _db() as c:
        c.execute(f"DELETE FROM items WHERE state='ready' AND there=0 AND {where}", args)
        c.execute(f"UPDATE items SET state='sent', sha='', body=NULL, error=NULL WHERE state='ready' AND sent_at IS NOT NULL AND {where}", args)
        c.execute(f"UPDATE items SET state='removing', anew=1, body=NULL, next_at=0, attempts=0 WHERE state='ready' AND {where}", args)


def _runs(bid: str, since: float, limit: int) -> list[dict]:
    """The newest first: the app deletes what robots said after 30 days."""
    from bizbuilder import db
    marks = ",".join("?" * len(PRIVATE_ROLES))
    return [r for r in db.q(f"SELECT {RUN} FROM runs WHERE business_id=? AND created_at>=? AND started_at IS NOT NULL AND ended_at IS NOT NULL "
                            f"AND status IN ('done','failed','stopped','interrupted') AND kind NOT IN ('collector','scheduler') AND role NOT IN ({marks}) "
                            f"ORDER BY created_at DESC LIMIT ?", (bid, since, *sorted(PRIVATE_ROLES), limit)) if not r["role"].startswith(PRIVATE_PREFIXES)]


_RIGHTS = re.compile(r"\bhcb\b[^\n;|&]*?\brights\b")


def _letters(run: dict) -> bool:
    """Whether the robot had a supplier's letter before it, in this run or earlier in the same conversation: it writes the
    letter's sentences and names into its commands and thoughts, where nobody can tell them from its own words."""
    from bizbuilder import db
    said = db.q("SELECT e.text FROM events e JOIN runs r ON r.id=e.run_id WHERE (r.id=? OR r.thread_id=?) AND e.kind IN ('command','tool') "
                "AND e.text LIKE '%rights%'", (run["id"], run["thread_id"]))
    return any(_RIGHTS.search(e["text"] or "") for e in said)


def _talk(b: dict, run: dict, quiet: bool) -> tuple[dict, set]:
    """(content, sources) of one run. Held when a model of HOLD_SOURCES took part."""
    from bizbuilder import db
    _market(b)
    sources = _sources(b["id"], run)
    why = _why_held(sources) or ("letters" if _letters(run) else None)
    if why:
        raise Held(why)
    asked_by = (db.jload(run["meta"], {}) or {}).get("by")          # (an agent's words stand in the prompt)
    return _conversation(run, quiet or not _known_hand(asked_by) or bool(_AGENTS_WORDS.search(run["prompt"] or ""))), sources


def build(now: float) -> None:
    """Fill the outbox with what the member agreed to and what is new."""
    s = _state()
    on = _kinds(s)
    if not s.get("share_id") or not any(on.values()):
        return
    _do("DELETE FROM held")
    for b in _businesses(s):
        for kind in ("description", "code"):
            if on[kind] and not _stopping():
                _build_text(kind, b, s, now)
        if on["conversation"] and s.get("since"):
            quiet = bool(_why_held(_sources(b["id"])))
            had = {r["ref"] for r in _rows("SELECT ref FROM items WHERE kind='conversation' AND business_id=?", b["id"])}
            for run in _runs(b["id"], s["since"], 2000):
                if run["id"] in had or _stopping():
                    continue
                try:
                    content, sources = _talk(b, run, quiet)
                except Held as e:
                    _hold("conversation", run["id"], e.why)
                    continue
                if content:
                    _put("conversation", b, run["id"], "", content, sources, s, now)
    over = _rows("SELECT COALESCE(SUM(bytes),0) AS n FROM items WHERE state='ready'")[0]["n"] - WAITING_MAX
    for r in _rows("SELECT id, bytes FROM items WHERE state='ready' AND kind='conversation' ORDER BY made_at") if over > 0 else []:
        if over <= 0:
            break
        _do("UPDATE items SET state='refused', body=NULL, error=? WHERE id=?", "Too much was waiting, so this was left out.", r["id"])
        over -= r["bytes"]


# ---------------------------------------------------------------------------------------------------------------------
# sending
# ---------------------------------------------------------------------------------------------------------------------

def _ask(now: float, force: bool = False) -> bool:
    """Whether HyperC takes the data. Without an answer, what it said last."""
    from bizbuilder import hub_store
    s = _state()
    if not force and not s.get("offered") and now - (s.get("asked_at") or 0) < ASK_S:
        return False
    try:
        doc = hub_store.health_doc()
    except Exception:  # noqa: BLE001 - no answer
        doc = {"down": True}
    if doc.get("down"):
        return bool(s.get("offered"))
    f = doc.get("features")
    yes = bool(isinstance(f, dict) and f.get(FEATURE))
    if yes != s.get("offered") or now - (s.get("asked_at") or 0) >= ASK_S:
        _save(offered=yes, asked_at=now)
    return yes


def _headers(share: dict) -> dict:
    return {"X-HCB-Share": share["share_id"], "X-HCB-Share-Token": share["token"], "Content-Type": "application/json"}


def _call(method: str, path: str, share: dict, body: bytes | None = None) -> None:
    """Without the account, also when the member is signed in: key="" names nobody."""
    from bizbuilder import hub_store
    hub_store.call(method, f"{PATH}/{path}", key="", headers=_headers(share), timeout=60, **({"content": body} if body is not None else {}))


def _missing(e: Exception) -> bool:
    return bool(getattr(e, "missing", False))


def _send(row: dict, s: dict, now: float) -> bool:
    """One item. False: no other one now."""
    from bizbuilder import db, hub_store
    b = db.business(row["business_id"])
    try:
        item = json.loads(row["body"])
        content = _again(_masker(b, s), item)
        if content != item["content"]:
            body = json.dumps({**item, "content": content}, ensure_ascii=False).encode()
            _do("UPDATE items SET body=?, bytes=? WHERE id=?", body, len(body), row["id"])
            row["body"] = body
    except Exception:  # noqa: BLE001 - no check, no sending
        _do("UPDATE items SET next_at=?, error=? WHERE id=?", now + 3600, HELD["unsafe"], row["id"])
        return False
    if not s.get("asked"):
        _save(asked=True)
    if not _do("UPDATE items SET there=1 WHERE id=? AND state='ready'", row["id"]):
        return True                                    # (removed a moment ago)
    try:
        _call("PUT", row["id"], s, row["body"])
    except hub_store.HubError as e:
        if e.status in (413, 422):
            _do("UPDATE items SET state='refused', there=?, error=? WHERE id=? AND state='ready'", row["there"], "HyperC did not take this one.", row["id"])
            return True
        if e.status == 409:
            _save(problem="HyperC knows this sharing number with another key, so no more descriptions, code or conversations are sent. Delete everything that was sent, then turn it on again.")
            return False
        wait = 0
        with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
            wait = float(e.data["detail"]["retry_after"])
        _later(row, now, wait)
        return False
    except hub_store.HubDown as e:
        if not row["there"] and not e.maybe_received:
            _do("UPDATE items SET there=0 WHERE id=? AND state='ready'", row["id"])
        if _missing(e):
            _save(offered=False, asked_at=now)
        else:
            _later(row, now)
        return False
    _do("UPDATE items SET state='sent', sent_at=?, error=NULL WHERE id=? AND state='ready'", now, row["id"])
    return True


def _later(row: dict, now: float, wait: float = 0) -> None:
    if now - row["send_after"] > GIVE_UP_S:
        _do("UPDATE items SET state='refused', body=NULL, error=CASE WHEN there THEN ? ELSE ? END WHERE id=?",
            "HyperC did not confirm it for a week, and it may have arrived. Remove it to have it deleted there.",
            "HyperC could not be reached for a week.", row["id"])
        return
    n = row["attempts"]
    _do("UPDATE items SET attempts=?, next_at=?, error=? WHERE id=?", n + 1, now + max(60.0, min(wait, DAY) or AGAIN_S[min(n, len(AGAIN_S) - 1)]),
        "HyperC did not answer. The app tries again.", row["id"])


def send_due(now: float) -> None:
    """Send what waited long enough. The switches are read again before every item."""
    from bizbuilder import db
    while not _stopping():
        s = _state()
        on = _kinds(s)
        if not s.get("share_id") or not s.get("offered") or s.get("problem") or not any(on.values()):
            return
        kinds = [k for k in KINDS if on[k]]
        row = _rows(f"SELECT * FROM items WHERE state='ready' AND send_after<=? AND next_at<=? AND kind IN ({','.join('?' * len(kinds))}) "
                    "ORDER BY send_after, id LIMIT 1", now, now, *kinds)
        if not row:
            return
        r = row[0]
        if not db.business(r["business_id"]) or r["business_id"] in (s.get("excluded") or []):
            _do("DELETE FROM items WHERE id=? AND there=0", r["id"])
            _do("UPDATE items SET state='removing', body=NULL, next_at=0 WHERE id=?", r["id"])
            continue
        if _rows("SELECT COALESCE(SUM(bytes),0) AS n FROM items WHERE sent_at>?", now - DAY)[0]["n"] + r["bytes"] > DAILY_MAX:
            return
        if not _send(r, s, now):
            return


def _take_back(now: float) -> None:
    """Ask HyperC to delete: everything under a number the member gave up, and single items."""
    from bizbuilder import hub_store
    s = _state()
    left = []
    for share in s.get("forget") or []:
        if now >= share.get("next_at", 0):
            try:
                _call("DELETE", "all", share)
                continue
            except (hub_store.HubDown, hub_store.HubError) as e:
                share = {**share, "next_at": now + (DAY if share.get("tries") or _missing(e) else 600), "tries": share.get("tries", 0) + 1}
        left.append(share)
    if s.get("forget") and left != s["forget"]:
        _save(forget=left or None)
    for r in _rows("SELECT * FROM items WHERE state='removing' AND next_at<=?", now) if s.get("share_id") else []:
        try:
            _call("DELETE", r["id"], s)
        except (hub_store.HubDown, hub_store.HubError):
            _do("UPDATE items SET attempts=attempts+1, next_at=? WHERE id=?", now + AGAIN_S[min(r["attempts"], len(AGAIN_S) - 1)], r["id"])
            break
        _gone(r)


def _gone(r: dict) -> None:
    """HyperC has it no more. What the member removed stays known here, so that it is not made again."""
    if r["anew"]:
        _do("DELETE FROM items WHERE id=?", r["id"])
    else:
        _do("UPDATE items SET state='removed', there=0, body=NULL, error=NULL WHERE id=?", r["id"])


def work(now: float | None = None) -> None:
    """One pass: take back, build, send."""
    now = time.time() if now is None else now
    s = _state()
    if not s:
        return
    _take_back(now)
    if not any(_kinds(s).values()):
        return
    if not _ask(now):
        return
    if _kinds(s)["conversation"] and not s.get("since"):
        _save(since=now)
    _do("UPDATE items SET body=NULL WHERE state='sent' AND sent_at<?", now - KEEP_S)
    build(now)
    send_due(now)


def _stopping() -> bool:
    return bool(_worker and _worker[1].is_set())


def _loop(end: threading.Event, wake: threading.Event) -> None:
    wait = FIRST_S
    while not end.is_set():
        wake.wait(wait)
        wake.clear()
        if end.is_set():
            return
        try:
            work()
        except Exception as e:  # noqa: BLE001 - the next pass tries again
            print(f"shared data: {type(e).__name__}", file=sys.stderr, flush=True)
        wait = PASS_S


def start() -> None:
    global _worker
    if _worker is None:
        end, wake = threading.Event(), threading.Event()
        t = threading.Thread(target=_loop, args=(end, wake), daemon=True, name="shared-data")
        _worker = (t, end, wake)
        t.start()


def stop() -> None:
    global _worker
    w = _worker
    if w:
        w[1].set()
        w[2].set()
        w[0].join(3)
        _worker = None


def _wake() -> None:
    if _worker:
        _worker[2].set()


# ---------------------------------------------------------------------------------------------------------------------
# what the member does
# ---------------------------------------------------------------------------------------------------------------------

def choose(on: bool) -> None:
    """The one switch: all of it, or none. One choice at a time, so the last one stands."""
    with _lock:
        if on:
            try:
                new = _consent(dict.fromkeys(KINDS, True))
                if all(_kinds(_state()).values()):     # (a damaged outbox turns all off)
                    seeds.agree(True)
            except Exception:
                try:
                    _consent(dict.fromkeys(KINDS, False))      # (its first step keeps the no, whatever fails after it)
                finally:
                    seeds.agree(False)
                raise
        else:
            seeds.agree(False)
            new = _consent(dict.fromkeys(KINDS, False))
    _begin(new)


def set_consent(kinds: dict[str, bool]) -> None:
    """To the three kinds that are made here."""
    _begin(_consent(kinds))


def _consent(kinds: dict[str, bool]) -> bool:
    """Whether there is something new to send."""
    with _lock:
        s = _state()
        was = _kinds(s)
        more: dict[str, Any] = {"consent": {"version": CONSENT_VERSION, "at": time.time(), "kinds": {k: kinds[k] for k in KINDS}}}
        if any(kinds.values()) and not s.get("share_id"):
            more |= {"share_id": secrets.token_hex(16), "token": secrets.token_urlsafe(32), "problem": None, "asked": None}
        if not kinds["conversation"] or not was["conversation"]:
            more["since"] = None                       # (from the next pass on, never what was said before)
        _save(**more)
        for k in KINDS:
            if not kinds[k]:
                _unqueue("kind=?", k)
                _do("DELETE FROM seen WHERE kind=?", k)
        _do("DELETE FROM held")
    return any(kinds[k] and not was[k] for k in KINDS)


def _begin(new: bool) -> None:
    if new:
        t = threading.Thread(target=_ask, args=(time.time(), True), daemon=True)
        t.start()
        t.join(3)
    _wake()


def remove(iid: str) -> bool:
    """One item, for good: what waits is dropped, what was sent is deleted at HyperC."""
    n = _do("UPDATE items SET state=CASE WHEN there THEN 'removing' ELSE 'removed' END, anew=0, body=NULL, next_at=0, attempts=0, error=NULL "
            "WHERE id=? AND state IN ('ready','sent','refused')", iid)
    _wake()
    return bool(n)


def exclude(bid: str, out: bool) -> None:
    with _lock:
        kept = [x for x in _state().get("excluded") or [] if x != bid]
        _save(excluded=[*kept, bid] if out else kept)
        if out:
            _do("DELETE FROM items WHERE business_id=? AND there=0 AND state!='removed'", bid)
            _do("UPDATE items SET state='removing', anew=1, body=NULL, next_at=0, attempts=0 WHERE business_id=? AND there=1", bid)
            _do("DELETE FROM seen WHERE business_id=?", bid)
            _do("DELETE FROM held WHERE ref=?", bid)
    _wake()


def forget() -> None:
    """Everything off and gone here, and HyperC is asked until it has deleted all of it. A later yes gets a new number."""
    with _lock:
        seeds.agree(False)
        _save(**_given_up(_state()), problem=None)
        with _db() as c:
            for t in ("items", "seen", "held"):
                c.execute(f"DELETE FROM {t}")
    _wake()


def preview() -> dict:
    """What would be sent, from this computer's real data, one item of each kind at most. Nothing is kept or sent."""
    s = {**_state(), "token": secrets.token_urlsafe(32)}
    out, none = [], {}
    all_ = sorted(_businesses(s), key=lambda b: b["updated_at"], reverse=True)
    for kind in KINDS:
        why = ""
        for b, run in ((b, r) for b in all_ for r in (_runs(b["id"], 0, 20) if kind == "conversation" else [None])):
            try:
                if run:
                    content, sources = _talk(b, run, bool(_why_held(_sources(b["id"]))))
                else:
                    _market(b)
                    sources = _sources(b["id"])
                    if held := _why_held(sources):
                        raise Held(held)
                    content = _description(b) if kind == "description" else _code(b)
                made = _make(kind, b, content, sources, s, time.time()) if content else None
            except Held as e:
                why = why or e.why
                continue
            except Exception:  # noqa: BLE001
                why = "unsafe"
                continue
            if made:
                out.append({"kind": kind, "business_name": b["name"], "bytes": len(made[0]), "masked": made[1], "body": made[0].decode()})
                break
        else:
            none[kind] = HELD[why] if why else "There is nothing of this kind on this computer yet."
    return {"items": out, "none": none}


def _offered(s: dict) -> str:
    return "yes" if s.get("offered") else "no" if s.get("asked_at") else "unknown"


def state() -> dict:
    """For the first page and Settings: the switch, without a look at the data. "part": an earlier version had a switch for each, or a
    robot turned one off. `on` is about the three kinds that are made here."""
    try:
        s = _state()
    except OSError:
        s = {}
    on, c = _kinds(s), s.get("consent") or {}
    every = {**on, **seeds.privacy()}
    left_out = [k for k, v in every.items() if not v]
    words = s.get("problem") or ("" if not any(on.values()) or s.get("offered") else NOT_OFFERED if s.get("asked_at") else NOT_ASKED)
    return {"switch": "on" if not left_out else "off" if len(left_out) == len(every) else "part", "left_out": left_out, "kinds": on, "on": any(on.values()), "version": CONSENT_VERSION, "offered": _offered(s),
            "ask_again": bool(c) and c.get("version") != CONSENT_VERSION and any((c.get("kinds") or {}).values()), "forget": "pending" if s.get("forget") or _totals_wait() else None, "words": words, "own_switch": _own_switch()}


def _totals_wait() -> bool:
    """HyperC still has totals of the markets, and is to delete them."""
    from bizbuilder import earnings_report
    s = earnings_report._state()                       # (one pass can delete and send again, both at the same time)
    return bool(s.get("delete_due") and s.get("sent_at") and s["sent_at"] >= (s.get("deleted_at") or 0))


def _own_switch() -> int:
    """The businesses whose own switch shares their finished trades, also while the one here is off."""
    from bizbuilder import db, outcomes_share
    return sum(outcomes_share.is_on(b) for b in db.businesses() if b.get("share_outcomes"))


def view() -> dict:
    from bizbuilder import db
    waiting = _rows("SELECT COUNT(*) AS n, COALESCE(SUM(bytes),0) AS bytes, MIN(MAX(send_after, next_at)) AS next_at FROM items WHERE state='ready'")[0]
    sent = _rows("SELECT COUNT(*) AS n, COALESCE(SUM(bytes),0) AS bytes, MAX(sent_at) AS last_at FROM items WHERE state='sent'")[0]
    held = _rows("SELECT why, COUNT(*) AS n FROM held GROUP BY why ORDER BY why")
    s, st = _state(), state()                          # (after the outbox: a damaged one turns all off)
    out = set(s.get("excluded") or [])
    return {**st, "consent_at": (s.get("consent") or {}).get("at") if st["on"] else None, "share_id": s.get("share_id"), "waiting": waiting, "sent": sent,
            "held": [{"n": h["n"], "why": HELD[h["why"]]} for h in held], "never": HELD["provider"], "excluded": sorted(out),
            "businesses": [{"id": b["id"], "name": b["name"], "excluded": b["id"] in out} for b in db.businesses()]}


def items() -> list[dict]:
    from bizbuilder import db
    names = {b["id"]: b["name"] for b in db.businesses(include_archived=True)}
    return [{**{k: r[k] for k in ("id", "kind", "business_id", "bytes", "made_at", "state", "sent_at", "error")}, "business_name": names.get(r["business_id"]) or "",
             "send_after": max(r["send_after"], r["next_at"]), "masked": json.loads(r["masked"]), "there": bool(r["there"]), "readable": bool(r["readable"])}
            for r in _rows("SELECT id, kind, business_id, bytes, made_at, send_after, next_at, state, sent_at, error, masked, there, body IS NOT NULL AS readable FROM items "
                           "WHERE state!='removed' ORDER BY made_at DESC, id LIMIT 1000")]


# ---------------------------------------------------------------------------------------------------------------------
# the page's calls
# ---------------------------------------------------------------------------------------------------------------------

def _agent(request: Request) -> bool:
    from bizbuilder import caller
    return bool(caller.of(request)["agent"])


def _shown(do: Callable[[], None] = lambda: None) -> dict:
    """What the page shows after `do`. An outbox that was found damaged on the way is a new one by now, and all is off."""
    try:
        do()
        return view()
    except sqlite3.DatabaseError as e:
        if not _damaged(e):
            raise
        return view()


def _member(request: Request) -> None:
    if _agent(request):
        raise HTTPException(403, ONLY_MEMBER)


@router.get("/api/community/share")
def get_share():
    return _shown()


@router.post("/api/community/share")
def post_share(request: Request, body: dict = Body(...)):
    if set(body) - {"on", "version"} or not isinstance(body.get("on"), bool):
        raise HTTPException(422, "Say yes or no.")
    if body["on"]:                                     # (a robot may turn it off, never on)
        _member(request)
        if body.get("version") != CONSENT_VERSION:
            raise HTTPException(409, "What is sent has changed since you opened this page. Reload it and read it again.")
    return _shown(lambda: choose(body["on"]))


@router.get("/api/community/share/preview")
def get_preview(request: Request):
    _member(request)
    return preview()


@router.get("/api/community/share/items")
def get_items(request: Request):
    _member(request)
    return {"items": items()}


@router.get("/api/community/share/items/{iid}")
def get_item(request: Request, iid: str):
    """The exact bytes that are sent."""
    _member(request)
    r = _rows("SELECT body FROM items WHERE id=? AND body IS NOT NULL", iid)
    if not r:
        raise HTTPException(404, "This item is not kept here any more.")
    return Response(r[0]["body"], media_type="application/json")


@router.delete("/api/community/share/items/{iid}")
def delete_item(request: Request, iid: str):
    _member(request)
    if not remove(iid):
        raise HTTPException(404, "This item is not here any more. Reload the page.")
    return view()


@router.post("/api/community/share/exclude")
def post_exclude(request: Request, body: dict = Body(...)):
    from bizbuilder import db
    _member(request)
    if not isinstance(body.get("excluded"), bool) or not db.business(str(body.get("business_id") or "")):
        raise HTTPException(422, "Name a business, and say whether it is left out.")
    return _shown(lambda: exclude(body["business_id"], body["excluded"]))


@router.post("/api/community/share/forget")
def post_forget(request: Request):
    _member(request)
    return _shown(forget)


# ---------------------------------------------------------------------------------------------------------------------
# the app's own calls that bring in a text or a program, in front of the app's: they note who made it, and nothing else
# ---------------------------------------------------------------------------------------------------------------------

@router.post("/api/byom")
def make_market(request: Request, body: dict = Body(...)):
    from bizbuilder import app, db
    had = {r["id"] for r in db.q("SELECT id FROM byom_markets")}
    m = app.byom(body)
    row = db.q1("SELECT created_at FROM byom_markets WHERE id=?", (m["id"],))
    # (an older one with these words may be an agent's, and an idea from the Market Store may be its Scout's)
    if row and m["id"] not in had and not body.get("draft_id") and not _agent(request):
        _noted(m["id"], row["created_at"])
    return m


@router.post("/api/businesses")
def make_business(request: Request, body: dict = Body(...)):
    from bizbuilder import app, db
    b = app.create_business(body, request)
    mid = str(body["market_id"])
    market = db.q1("SELECT created_at FROM byom_markets WHERE id=?", (mid,)) if mid.startswith("byom-") else None
    with contextlib.suppress(OSError):
        known = not mid.startswith("byom-") or market and _authors().get(mid) == market["created_at"]  # (its text is in the description)
        if known and body.get("door") != "existing" and not _agent(request):  # ("existing": a model summed up what the member wrote)
            _note(b["id"], True)
    return b


@router.post("/api/businesses/{bid}/variants")
def make_variant(bid: str, request: Request, body: dict = Body(...)):
    from bizbuilder import contract
    b = contract.post_variant(bid, body, request)
    if not body.get("description") and not body.get("params") and not _agent(request):       # (else from an assistant's reply)
        _noted(b["id"], True)
    return b


@router.put("/api/businesses/{bid}/description")
def put_description(bid: str, request: Request, body: dict = Body(...)):
    from bizbuilder import app
    return _agents_text(bid, request, app.put_description(bid, body, request))


@router.put("/api/businesses/{bid}/market-summary")
def put_summary(bid: str, request: Request, body: dict = Body(...)):
    from bizbuilder import descriptions
    return _agents_text(bid, request, descriptions.put_market_summary(bid, body, request))


def _agents_text(bid: str, request: Request, out: dict) -> dict:
    """The app keeps who wrote the last text. The member's next edit takes that name away, and not the agent's words."""
    if _agent(request):
        _noted(bid, False)
    return out


@router.post("/api/businesses/{bid}/collectors")
def add_collector(bid: str, request: Request, body: dict = Body(...)):
    from bizbuilder import connect
    _agents_program(bid, request)
    return connect.add_collector(bid, request, body)


@router.patch("/api/businesses/{bid}/collectors/{cid}")
@router.post("/api/businesses/{bid}/collectors/{cid}")
def change_collector(bid: str, cid: int, request: Request, body: dict = Body(...)):
    from bizbuilder import connect
    if "command" in body:
        _agents_program(bid, request)
    return connect.change_collector(bid, cid, request, body)


def _agents_program(bid: str, request: Request) -> None:
    """Noted before it is there: when that cannot be written, it is not taken."""
    from bizbuilder import db
    if _agent(request) and db.business(bid):
        _note(bid, False)
