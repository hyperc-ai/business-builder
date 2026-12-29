"""The Business chat's gate: what a request from a chat turn's jailed processes may reach."""
from __future__ import annotations

import re
import time
from typing import Any

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers

from . import app_access, codex_runner, db, events

CHAT_ROLE = getattr(codex_runner, "CHAT_ROLE", "biz_chat")
AGENT_NAME = "Business chat"

WORDS = {
    "workspace": "The chat calls the app on loopback ($APP) only — never through a workspace link.",
    "forwarded": "The chat's requests never carry X-Forwarded-For — refused.",
    "hcb": "The chat works through the app's HTTP API ($APP/api/businesses/<id>/…), never hcb or /api/agent/… — "
           "those are the business robots' own.",
    "bot": "HyperC Bot is the member's own — the chat cannot use it.",
    "terminal": "Terminals and the member's coding agents (the Agents page) are the member's own — the chat cannot "
                "open, use or change them.",
    "vault": "The Vault (passwords and keys) is the member's alone — when a key is needed, tell the member to add it "
             "on the Vault page.",
    "chat": "The chat's own page is the member's — the chat never reads or changes it through the API.",
    "ops": "The machine's operations (resources, the robots' pace, the state review) are the member's — tell them "
           "what to do there.",
    "settings": "The install's Settings are the member's — tell them which setting to change and why.",
    "account": "Signing in to or out of HyperC is the member's own.",
    "demo": "The demo is the member's own.",
    "stream": "The live stream is the member's page's — read the business's digest instead "
              "($APP/api/businesses/<id>/digest?since=<cursor>).",
    "dead": "This chat's turn has ended — nothing more is served to it.",
    "sees_only": "This chat sees only “{name}” — other businesses and the install's other pages are not open to it.",
    "install_wide": "The install's own pages are not open to this chat, even for “{name}” — read the business's own "
                    "routes instead: $APP/api/businesses/{bid}/… (digest, positions, portfolios, projection).",
    "browser": "The business's browser is the member's to drive — tell them what to do on its Browser tab.",
    "works_on": "This chat works on “{name}” only — that is the member's to do: tell them what and where (an app "
                "link to the tab).",
    "money": "Placing, discarding or tracking a portfolio, and paid senior reviews, are the member's own — tell them "
             "where to click (the business's Portfolios tab).",
    "collectors": "A collector runs its command outside the sandbox: the chat cannot add, change or delete one — "
                  "steer the robot instead (it writes and tests collectors); pausing, resuming or running one is "
                  "open (POST $APP/api/collectors/<id>/pause|resume|run).",
    "create": "Copying this business, making a variant of it or merging another one into it is the member's to do — "
              "tell them where: the Market tab's variants, the Settings tab's merge. (A NEW business is open: POST "
              "$APP/api/businesses, $APP/api/byom, or $APP/api/scout/runs/<id>/business from an Opportunity Scout "
              "idea — with the member's go-ahead; it is added paused and the member starts it.)",
    "scout_world": "Forgetting what Opportunity Scout explored is the member's to do.",
    "process": "Partners, their terms, the messages and requests to them and their accounts are the member's to decide — "
               "tell them what and where (the business's Execute tab: #/b/{bid}/execute). Reading the process, asking "
               "its robot and correcting a count are open.",
    "job_read_only": "A background task only reads: it changes nothing in the business — put what should change in "
                     "your report; the chat asks the member.",
    "error": "The chat's request could not be checked — refused.",
}

AREAS = (
    ("/api/agent/", "hcb"), ("/api/bot/", "bot"), ("/api/terminal", "terminal"), ("/api/agents", "terminal"),
    ("/api/vault", "vault"), ("/api/chats", "chat"), ("/api/ops", "ops"), ("/api/settings", "settings"),
    ("/api/login", "account"), ("/api/logout", "account"), ("/api/skip", "account"), ("/api/demo", "demo"),
    ("/api/stream", "stream"),
)
LLM_PREFIX = "/api/agent/llm/"
AGENT_ROUTES = "/api/chat-agent"
RUN_STATE = "hcb_chat_run"
CHAT_ROUTE_RE = re.compile(r"^/api/(?:chats(?:/|$)|businesses/[^/]+/(?:chats?|documents)(?:/|$))")

READ_PAGES = frozenset({
    "/agent.md", "/applicability.md", "/hcb-agent.py", "/setup.md", "/api/markets", "/api/instruments/guide",
    "/api/instruments/routes", "/api/instruments/explorer", "/api/instruments/exit", "/api/instruments/lines",
    "/api/usage", "/api/plan-limits", "/api/data/totals", "/api/scout"})
READ_PREFIXES = ("/api/markets/", "/api/scout/")
CREATE_ROUTES = frozenset({"/api/businesses", "/api/byom", "/api/scout/runs", "/api/store/link"})
SCOUT_RUN_OPS = frozenset({"pin", "branch", "cancel", "save", "save-all", "business"})
SCOPED_READS = {
    "/api/runs": "business_id", "/api/positions/book": "business", "/api/positions/book/groups": "business",
    "/api/positions/book/positions": "business", "/api/positions/book/holds": "business",
    "/api/senior/reviews": "business_id",
}

BROWSER_TAILS = frozenset({"browser", "browser-backend"})
CREATE_TAILS = frozenset({"clone", "variants", "merge-from"})
OTHERS_TAILS = frozenset({"merge-from", "family"})

PROCESS_MEMBER = frozenset({"partner", "mail", "entry", "statement", "action", "variant"})

ID_ROUTES = {
    "tasks": ("tasks", True), "runs": ("runs", False), "fits": ("fits", False), "menus": ("menus", False),
    "trades": ("trades", True), "portfolios": ("trades", True), "collectors": ("collectors", True),
    "monitors": ("monitors", True), "notes": ("robot_notes", True), "improvements": ("improvements", False),
}
WRITE_OPS: dict[str, frozenset[str] | None] = {
    "tasks": None, "runs": None, "monitors": None,
    "fits": frozenset({"cancel", "stop"}),
    "menus": frozenset({"fit", "keep-fit", "reassemble"}),
    "collectors": frozenset({"pause", "resume", "run"}),
    "notes": frozenset({"withdraw"}),
}
MONEY_AREAS = ("trades", "portfolios", "senior")
NUMERIC_RE = re.compile(r"[0-9]{1,18}")

DROP_HEADERS = frozenset({
    b"x-hcb-client", b"sec-fetch-site", b"sec-fetch-mode", b"sec-fetch-dest", b"sec-fetch-user", b"x-hcb-active",
    b"x-hcb-idle", b"x-hcb-agent", b"x-hcb-ui", app_access.VIEWER_HEADER.lower().encode(), b"cookie"})

_core_cache: dict[str, Any] = {"mod": None, "at": 0.0}
CORE_RETRY_S = 30.0
_told = {"at": 0.0}



def gate_peer(request: Any, run_id: str, rel: str, m: Any) -> JSONResponse | None:
    try:
        return _decide(request, str(run_id), rel, m)
    except Exception as e:
        _tell(f"bizchat gate: a chat request was refused on an error: {type(e).__name__}: {str(e)[:300]}")
        return _no(WORDS["error"])


def _decide(request: Any, run_id: str, rel: str, m: Any) -> JSONResponse | None:
    if m:
        return _no(WORDS["workspace"])
    if request.headers.get("x-forwarded-for") is not None:
        return _no(WORDS["forwarded"])
    if rel.startswith(LLM_PREFIX):
        return None
    for prefix, key in AREAS:
        if rel.startswith(prefix):
            return _no(WORDS[key])
    run = live_run(run_id)
    own = _chat_business(run) if run else None
    if not own:
        return _no(WORDS["dead"])
    method = str(request.scope.get("method") or "").upper()
    reads = method in ("GET", "HEAD")
    if rel == AGENT_ROUTES or rel.startswith(AGENT_ROUTES + "/"):
        as_the_chat(request, run_id)
        return None
    if not reads and _is_job(run):
        return _no(WORDS["job_read_only"])
    parts = _parts(rel)
    why = (_read_refusal if reads else _write_refusal)(request, parts, rel, own)
    if why:
        return _no(why)
    as_the_chat(request, run_id)
    return None


def _is_job(run: dict) -> bool:
    """A background task's run (bizchat_tasks): meta.chat.job names its task."""
    chat = (run.get("meta") or {}).get("chat")
    return isinstance(chat, dict) and bool(chat.get("job"))


def _read_refusal(request: Any, parts: list[str] | None, rel: str, own: dict) -> str | None:
    sees_only = WORDS["sees_only"].format(name=own["name"])
    if parts is None:
        return sees_only
    if CHAT_ROUTE_RE.match(rel):
        return WORDS["chat"]
    if parts[:2] == ["api", "businesses"]:
        if len(parts) < 3 or parts[2] != own["id"]:
            return sees_only
        head = parts[3] if len(parts) > 3 else ""
        if head in BROWSER_TAILS:
            return WORDS["browser"]
        return sees_only if head in OTHERS_TAILS else None
    scoped = SCOPED_READS.get("/" + "/".join(parts))
    if scoped:
        return None if request.query_params.getlist(scoped) == [own["id"]] else sees_only
    if len(parts) == 4 and parts[:3] == ["api", "senior", "reviews"]:
        return None if _owner("senior_reviews", parts[3]) == own["id"] else sees_only
    if len(parts) >= 3 and parts[0] == "api" and parts[1] in ID_ROUTES:
        return None if _row_business(parts[1], parts[2]) == own["id"] else sees_only
    if rel in READ_PAGES or rel.startswith(READ_PREFIXES):
        return None
    if any(v == own["id"] for _, v in request.query_params.multi_items()):
        return WORDS["install_wide"].format(name=own["name"], bid=own["id"])
    return sees_only


def _write_refusal(request: Any, parts: list[str] | None, rel: str, own: dict) -> str | None:
    works_on = WORDS["works_on"].format(name=own["name"])
    if parts is None:
        return works_on
    if CHAT_ROUTE_RE.match(rel):
        return WORDS["chat"]
    if rel in CREATE_ROUTES:
        return None
    if parts[:2] == ["api", "scout"]:
        if len(parts) == 5 and parts[2] == "runs" and parts[4] in SCOUT_RUN_OPS:
            return None
        return WORDS["scout_world"] if parts[2:4] == ["world", "reset"] else works_on
    if parts[:2] == ["api", "businesses"]:
        if len(parts) < 3 or parts[2] != own["id"]:
            return works_on
        head = parts[3] if len(parts) > 3 else ""
        if head == "collectors":
            return WORDS["collectors"]
        if head in CREATE_TAILS:
            return WORDS["create"]
        if head in BROWSER_TAILS:
            return WORDS["browser"]
        if head == "process" and len(parts) > 4 and parts[4] in PROCESS_MEMBER:
            return WORDS["process"].format(bid=own["id"])
        return None
    if len(parts) >= 2 and parts[0] == "api" and parts[1] in MONEY_AREAS:
        return WORDS["money"]
    if len(parts) == 4 and parts[0] == "api" and parts[1] in WRITE_OPS:
        ops = WRITE_OPS[parts[1]]
        if ops is not None and parts[3] not in ops:
            return WORDS["collectors"] if parts[1] == "collectors" else works_on
        if _row_business(parts[1], parts[2]) != own["id"]:
            return works_on
        mine = parts[1] == "tasks" and _members_item(parts[2], parts[3])
        return WORDS["process"].format(bid=own["id"]) if mine else None
    if parts[:2] == ["api", "collectors"]:
        return WORDS["collectors"]
    if parts == ["api", "instruments", "check"] or parts == ["api", "improvements"]:
        return None
    if len(parts) == 4 and parts[:2] == ["api", "improvements"] and parts[3] == "comment":
        return None if _improvement_open(parts[2], own["id"]) else works_on
    return works_on



def live_run(run_id: str) -> dict | None:
    """The chat turn's run while it is running (role biz_chat), its meta parsed — bizchat.live_chat_run when the chat's module offers it, else one read here; either way checked again here (id, role, status)."""
    fn = _core("live_chat_run")
    if fn is not None:
        r = fn(run_id)
    else:
        r = db.q1("SELECT id, business_id, role, status, meta FROM runs WHERE id=? AND role=? AND status='running'",
                  (run_id, CHAT_ROLE))
    if not isinstance(r, dict):
        return None
    if r.get("id") != run_id or r.get("role") != CHAT_ROLE or r.get("status") != "running":
        return None
    meta = r.get("meta")
    return {**r, "meta": db.jload(meta, {}) if isinstance(meta, str) else (meta or {})}


def _chat_business(run: dict) -> dict | None:
    """{id, name} of the business the chat turn works on (meta.chat.business_id) — None when it names none or that business is gone."""
    chat = (run.get("meta") or {}).get("chat")
    bid = chat.get("business_id") if isinstance(chat, dict) else None
    if not isinstance(bid, str) or not bid:
        return None
    return db.q1("SELECT id, name FROM businesses WHERE id=?", (bid,))


def _row_business(area: str, raw_id: str) -> str | None:
    table, numeric = ID_ROUTES[area]
    if numeric:
        if not NUMERIC_RE.fullmatch(raw_id):
            return None
        return _owner(table, int(raw_id))
    return _owner(table, raw_id)


def _members_item(raw_id: str, op: str) -> bool:
    from . import bizproc_ops
    t = db.q1("SELECT ref FROM tasks WHERE id=?", (int(raw_id),))
    return bool(t) and op in bizproc_ops.ITEM_OPS and bizproc_ops.members_ref(t["ref"])


def _owner(table: str, key: Any) -> str | None:
    """The business_id of one row (a primary-key read; `table` is one of this module's names) — None for none."""
    row = db.q1(f"SELECT business_id FROM {table} WHERE id=?", (key,))
    bid = row.get("business_id") if row else None
    return bid if isinstance(bid, str) and bid else None


def _improvement_open(iid: str, own: str) -> bool:
    """A comment on an improvement proposal: one about the chat's business or about the product as a whole (none)."""
    row = db.q1("SELECT business_id FROM improvements WHERE id=?", (iid,))
    return bool(row) and row.get("business_id") in (None, "", own)



def as_the_chat(request: Any, run_id: str | None = None) -> None:
    scope = request.scope
    kept = [(k, v) for k, v in (scope.get("headers") or []) if bytes(k).lower() not in DROP_HEADERS]
    kept += [(b"x-hcb-agent", agent_name().encode()), (b"x-hcb-ui", b"1")]
    scope["headers"] = kept
    request._headers = Headers(scope=scope)
    state = scope.get("state")
    if not isinstance(state, dict):
        state = scope["state"] = {}
    state.pop("hcb_caller", None)
    if run_id:
        state[RUN_STATE] = str(run_id)
    else:
        state.pop(RUN_STATE, None)


def agent_name() -> str:
    """The chat's agent name: bizchat.AGENT_NAME (AGENT_NAME while the chat's module is not loaded)."""
    mod = _core_module()
    name = getattr(mod, "AGENT_NAME", None) if mod is not None else None
    return name if isinstance(name, str) and name.strip() else AGENT_NAME



def _parts(rel: str) -> list[str] | None:
    parts = rel.split("/")[1:] if rel.startswith("/") else []
    if parts and parts[-1] == "":
        parts.pop()
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    return parts


def _no(words: str) -> JSONResponse:
    return JSONResponse({"detail": words}, status_code=403)


def _core_module() -> Any:
    """bizchat (the chat's module), or None when it cannot load — tried again after CORE_RETRY_S (a failed import is not kept by Python: the gate never retries one on every request)."""
    if _core_cache["mod"] is not None:
        return _core_cache["mod"]
    now = time.time()
    if now - _core_cache["at"] < CORE_RETRY_S and _core_cache["at"]:
        return None
    _core_cache["at"] = now
    try:
        from . import bizchat
    except Exception:
        return None
    _core_cache["mod"] = bizchat
    return bizchat


def _core(name: str) -> Any:
    mod = _core_module()
    fn = getattr(mod, name, None) if mod is not None else None
    return fn if callable(fn) else None


def _tell(text: str) -> None:
    """One console line an hour at most (the gate runs on every request of a chat turn)."""
    if time.time() - _told["at"] < 3600:
        return
    _told["at"] = time.time()
    try:
        events.emit("error", text)
    except Exception:
        pass
