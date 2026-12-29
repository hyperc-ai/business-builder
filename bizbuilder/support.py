"""Support tickets: problem reports, questions and requests from the member to HyperC, relayed to the hub (which stores them, mails the HyperC team and carries its replies back)."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import os
import re
import threading
import time
from typing import Any

import httpx
from fastapi import APIRouter, Body, HTTPException

from . import account, config, db, events, markets, vault

CATEGORIES = ("problem", "question", "billing", "feature", "feedback", "upgrade")
SEVERITIES = ("low", "normal", "high", "urgent")
SUPPORT_EMAIL = "support@hyperc.com"
POLL_SECONDS = float(os.environ.get("HCB_SUPPORT_POLL_SECONDS", "300"))
MAX_DIAGNOSTICS = 190_000

db.register_schema("""
CREATE TABLE IF NOT EXISTS support_tickets (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL DEFAULT '',
  access_token TEXT,
  email TEXT,
  subject TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  business_id TEXT,
  member_unread INTEGER NOT NULL DEFAULT 0,
  last_staff_at REAL,
  notified_staff_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL
);
""")
db.ensure_column("support_tickets", "last_reply", "TEXT")


@contextlib.asynccontextmanager
async def _lifespan(_app):
    _ensure_poller()
    yield
    if _poller:
        _poller.stop.set()


router = APIRouter(lifespan=_lifespan)


class HubDown(Exception):
    """The hub did not take the request."""

    def __init__(self, message: str, maybe_received: bool = False):
        super().__init__(message)
        self.maybe_received = maybe_received


_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)



_http: httpx.Client | None = None


def _client() -> httpx.Client:
    global _http
    if _http is None:
        _http = httpx.Client(timeout=httpx.Timeout(30, connect=10))
    return _http


def _key() -> str:
    k = account.p34_key()
    return k if k and not account.is_free_key(k) else ""


def _owner(key: str | None = None) -> str:
    k = _key() if key is None else key
    return "key:" + hashlib.sha256(k.encode()).hexdigest()[:16] if k else "keyless"


def _hub(method: str, path: str, *, body: dict | None = None, token: str = "", params: dict | None = None,
         key: str | None = None) -> dict:
    key = _key() if key is None else key
    headers = {"User-Agent": config.USER_AGENT}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if token:
        headers["X-Support-Token"] = token
    try:
        r = _client().request(method, f"{config.HUB_URL}{path}", json=body, params=params, headers=headers)
    except httpx.HTTPError as e:
        raise HubDown(f"HyperC support is unreachable ({type(e).__name__}: {str(e)[:160]})",
                      maybe_received=not isinstance(e, _NOT_SENT))
    if r.status_code >= 500:
        raise HubDown(f"HyperC support answered {r.status_code}", maybe_received=r.status_code not in (502, 503))
    try:
        data = r.json()
    except ValueError:
        data = None
    detail = data.get("detail") if isinstance(data, dict) else None
    if r.status_code == 404 and detail == "Not Found":
        raise HubDown("HyperC support is not available on this hub yet")
    if r.status_code >= 400:
        raise HTTPException(r.status_code, detail if isinstance(detail, str) else f"HyperC support answered {r.status_code}")
    if not isinstance(data, dict):
        raise HubDown("HyperC support sent an unreadable answer", maybe_received=True)
    return data


def _down(e: HubDown) -> HTTPException:
    return HTTPException(502, f"{e}. Nothing was sent — please email {SUPPORT_EMAIL} instead.")


def _row(tid: str) -> dict | None:
    return db.q1("SELECT * FROM support_tickets WHERE id=?", (tid,))


def _last_reply(t: dict) -> str | None:
    msgs = t.get("messages")
    if isinstance(msgs, list):
        for m in reversed(msgs):
            if isinstance(m, dict) and m.get("author") == "staff" and (m.get("body") or "").strip():
                return _clip(" ".join(str(m["body"]).split()), 300)
        return None
    if t.get("last_author") == "staff" and (t.get("preview") or "").strip():
        return _clip(" ".join(str(t["preview"]).split()), 300)
    return None


def _remember(t: dict, **extra: Any) -> None:
    """Keep what the poll and the badge need (never lowers notified_staff_at)."""
    now = time.time()
    fields = {"subject": t.get("subject") or "", "category": t.get("category") or "", "status": t.get("status") or "open",
              "member_unread": int(t.get("member_unread") or 0), "last_staff_at": t.get("last_staff_at"),
              "updated_at": t.get("updated_at") or now}
    reply = _last_reply(t)
    if reply:
        fields["last_reply"] = reply
    fields.update({k: v for k, v in extra.items() if v is not None})
    if _row(t["id"]):
        db.update("support_tickets", "id", t["id"], fields)
    else:
        fields.setdefault("owner", "keyless" if fields.get("access_token") else _owner())
        db.insert("support_tickets", {"id": t["id"], "created_at": t.get("ts") or now, **fields})


def _token(tid: str) -> str:
    return (_row(tid) or {}).get("access_token") or ""


def _seen(t: dict) -> None:
    """The member is looking at the thread: every reply in it counts as notified."""
    prev = (_row(t["id"]) or {}).get("notified_staff_at") or 0
    _remember(t, notified_staff_at=max(t.get("last_staff_at") or 0, prev) or None)



def _notify_replies(t: dict) -> bool:
    row = _row(t["id"]) or {}
    staff_at = t.get("last_staff_at") or 0
    if int(t.get("member_unread") or 0) > 0 and staff_at > (row.get("notified_staff_at") or 0):
        db.notify(None, "info", f"HyperC replied to “{t.get('subject') or t['id']}” — open Support to read it.")
        db.update("support_tickets", "id", t["id"], {"notified_staff_at": staff_at})
        return True
    return False


def poll_once() -> list[dict]:
    """Every ticket this install can see, fresh from the hub (keyless ones one by one, without marking them read), with one notification per new reply."""
    key = _key()
    out: list[dict] = []
    changed = False
    if key:
        for t in _hub("GET", "/v1/support/tickets", key=key).get("tickets") or []:
            _remember(t, owner=_owner(key))
            changed |= _notify_replies(t)
            out.append(t)
    seen = {t["id"] for t in out}
    for r in db.q("SELECT id, access_token FROM support_tickets WHERE access_token IS NOT NULL AND (status!='closed' "
                  "OR updated_at>?) ORDER BY updated_at DESC LIMIT 30", (time.time() - 90 * 86400,)):
        if r["id"] in seen:
            continue
        try:
            t = _hub("GET", f"/v1/support/tickets/{r['id']}", token=r["access_token"], params={"peek": 1}, key="")
        except HTTPException as e:
            if e.status_code == 404:
                db.update("support_tickets", "id", r["id"], {"status": "closed", "member_unread": 0})
            continue
        _remember(t)
        t.pop("messages", None)
        t.pop("diagnostics", None)
        changed |= _notify_replies(t)
        out.append(t)
    if changed:
        events.state(None, "support")
    out.sort(key=lambda t: t.get("updated_at") or 0, reverse=True)
    return out


def _cached() -> list[dict]:
    rows = db.q("SELECT * FROM support_tickets WHERE owner IN (?, 'keyless') ORDER BY updated_at DESC LIMIT 200",
                (_owner(),))
    return [{"id": r["id"], "subject": r["subject"], "category": r["category"], "status": r["status"],
             "member_unread": r["member_unread"], "updated_at": r["updated_at"], "ts": r["created_at"],
             "last_staff_at": r["last_staff_at"], "cached": True} for r in rows]


def unread_count() -> int:
    return db.q1("SELECT COUNT(*) n FROM support_tickets WHERE member_unread>0 AND owner IN (?, 'keyless')",
                 (_owner(),))["n"]


class _Poller(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True, name="support-poll")
        self.stop = threading.Event()
        self.last_error = ""

    def run(self) -> None:
        delay = min(30.0, POLL_SECONDS)
        while not self.stop.wait(delay):
            delay = POLL_SECONDS
            try:
                if _key() or db.q1("SELECT 1 FROM support_tickets WHERE access_token IS NOT NULL"):
                    poll_once()
                self.last_error = ""
            except Exception as e:
                if str(e) != self.last_error:
                    print(f"[support] reply poll failed: {e}", flush=True)
                self.last_error = str(e)
            for fn in list(_on_poll):
                try:
                    fn()
                except Exception as e:
                    print(f"[support] {getattr(fn, '__name__', fn)} after the poll failed: {e}", flush=True)


_poller: _Poller | None = None
_poller_lock = threading.Lock()
_on_poll: list = []


def on_poll(fn) -> None:
    """Run fn() after every round of the poller (improvements.retry_due: the proposals waiting for the hub)."""
    if fn not in _on_poll:
        _on_poll.append(fn)


def _ensure_poller() -> None:
    global _poller
    if POLL_SECONDS <= 0:
        return
    with _poller_lock:
        if _poller is None or not _poller.is_alive():
            _poller = _Poller()
            _poller.start()



KEY_RES = [
    (re.compile(r"\b(?:test|profit|free)-[A-Za-z0-9_-]{8,}"), "[redacted key]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[redacted key]"),
    (re.compile(r"(?<![A-Za-z0-9_-])bu_[A-Za-z0-9_-]{20,}"), "[redacted key]"),
    (re.compile(r"(?i)\b[0-9a-f-]{36}\.cdp\.browser-use\.com"), "[cloud browser]"),
    (re.compile(r"(?i)\b(?:wss?|https?)://live\.browser-use\.com[^\s\"'<>]*"), "[cloud browser]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}"), "Bearer [redacted]"),
    (re.compile(r"/s/[A-Za-z0-9_-]{16,128}"), "/s/[workspace link]"),
    (re.compile(r"(?i)([?&](?:key|token|access_token|api_key|apikey|secret|password|sig|signature|auth)=)[^&\s\"']+"),
     r"\1[redacted]"),
    (re.compile(r"(?i)\b((?:api[_-]?key|access[_-]?token|token|secret|password|passwd|pwd|authorization|cookie)"
                r"[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]{4,}"), r"\1[redacted]"),
]
SECRET_FIELD = re.compile(r"(?i)(pass(word|wd)?|secret|api_?key|access_?token|^token$|_token$|^auth|cookie|credential|"
                          r"private_?key|^key$)")


def _secret_values(short_codes: bool = True) -> list[str]:
    """Literal secrets this install holds, scrubbed wherever they turn up."""
    vals = [account.p34_key(), account.byok_key(), config.read_secret_file(config.AGENT_TOKEN_FILE),
            config.read_secret_file(config.CERTIFIED_KEY_FILE)]
    for r in db.q("SELECT name FROM vault"):
        vals.append(vault.secret(r["name"]))
    try:
        gw = json.loads(config.GATEWAY_STATE.read_text())
        for s in gw.get("sessions", []):
            vals += [s.get("sid") or "", *(s.get("aliases") or [])]
    except (OSError, ValueError, AttributeError):
        pass
    vals += _cloud_browser_values()
    vals += vault.known_values()
    codes = set(vault.code_values())
    short = vault.all_business_codes() if short_codes else []
    vals += short
    codes |= set(short)
    return sorted({v for v in vals if isinstance(v, str) and (len(v) >= 6 or (v.strip() in codes and v.strip()))},
                  key=len, reverse=True)


def _cloud_browser_values() -> list[str]:
    try:
        from . import cloud_browser
        return cloud_browser.secret_values()
    except Exception:
        return []


def _no_birth_dates(obj: Any) -> Any:
    try:
        from . import identity
        return identity.mask_birth_deep(obj, "[redacted]")
    except Exception:
        return obj


def redact(obj: Any, secrets_: list[str] | None = None) -> Any:
    if secrets_ is None:
        obj, secrets_ = _no_birth_dates(obj), _secret_values()
    if isinstance(obj, dict):
        return {str(k): "[redacted]" if isinstance(v, str) and v and SECRET_FIELD.search(str(k)) else redact(v, secrets_)
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        items = [redact(v, secrets_) for v in obj[:60]]
        return items + ([f"… {len(obj) - 60} more"] if len(obj) > 60 else [])
    if isinstance(obj, str):
        s = obj
        for v in secrets_:
            s = s.replace(v, "[redacted]") if len(v) >= vault.SECRET_MIN else \
                vault._known_re(v).sub("[redacted]", s) if v in s else s
        for rx, rep in KEY_RES:
            s = rx.sub(rep, s)
        return s if len(s) <= 4000 else s[:4000] + "…"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return redact(str(obj), secrets_)


def _clip(s: Any, n: int = 300) -> str | None:
    if s is None:
        return None
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _routes(router_: Any):
    for r in getattr(router_, "routes", None) or []:
        if hasattr(r, "original_router"):
            yield from _routes(r.original_router)
        else:
            yield r


def _resources() -> Any:
    """The machine snapshot the ops module serves at GET /api/ops/resources, called in-process (only when every parameter of that endpoint has a default)."""
    try:
        from . import ops
        for r in _routes(getattr(ops, "router", None)):
            path = getattr(r, "path", "") or ""
            if "GET" not in (getattr(r, "methods", None) or ()) or not (path.endswith("/ops/resources")
                                                                         or path == "/resources"):
                continue
            fn = r.endpoint
            if any(p.default is inspect.Parameter.empty for p in inspect.signature(fn).parameters.values()):
                return None
            res = fn()
            if inspect.isawaitable(res):
                res = asyncio.run(res)
            return json.loads(json.dumps(res, default=str))
    except Exception:
        return None
    return None


def diagnostics(business_id: str | None = None) -> dict:
    """What a ticket may carry about this install (the member sees it before sending)."""
    from . import app as _app
    caps = account.capabilities()
    d: dict = {"generated_at": time.time(),
               "app": {"version": config.VERSION, "edition": config.EDITION, "install_id": markets.install_id()},
               "capabilities": {k: v for k, v in caps.items() if k not in ("notes", "register_url")},
               "settings": _app._settings()}
    b = db.business(business_id) if business_id else None
    if b:
        bid = b["id"]
        runs = db.q("SELECT kind, role, title, status, signal, summary, error, created_at, ended_at FROM runs "
                    "WHERE business_id=? ORDER BY created_at DESC LIMIT 3", (bid,))
        qs = db.q("SELECT id, title, list, category, ref, status, vault_name, created_at, created_by FROM tasks WHERE "
                  "business_id=? AND list='question' AND status='open' ORDER BY created_at DESC LIMIT 20", (bid,))
        try:
            from . import orchestrator
            waits = orchestrator.question_waits(b, qs)
        except Exception:
            waits = {}
        d["business"] = {
            "id": bid, "name": b["name"], "market_id": b["market_id"], "stage": b["stage"], "status": b["status"],
            "status_reason": _clip(b["status_reason"]), "created_at": b["created_at"], "started": bool(b["started"]),
            "autopilot": bool(b["autopilot"]),
            "runs": [{"kind": r["kind"], "role": r["role"], "title": _clip(r["title"], 120), "status": r["status"],
                      "signal": r["signal"], "summary": _clip(r["summary"]), "error": _clip(r["error"]),
                      "created_at": r["created_at"], "ended_at": r["ended_at"]} for r in runs],
            "open_questions": [_clip(q["title"], 200) for q in qs],
            "open_question_waits": [(waits.get(q["id"]) or {}).get("wait_label") or "" for q in qs],
            "latest_fit": db.q1("SELECT id, engine, model, status, phase, error_code, submitted_at, updated_at FROM fits "
                                "WHERE business_id=? ORDER BY submitted_at DESC LIMIT 1", (bid,))}
    d["errors"] = [{"ts": e["ts"], "business_id": e["business_id"], "text": _clip(e["text"])}
                   for e in db.q("SELECT ts, business_id, text FROM events WHERE kind='error' ORDER BY id DESC LIMIT 20")]
    res = _resources()
    if res is not None:
        d["resources"] = res
    try:
        from . import statelog
        d["state_journal"] = statelog.diagnostics(b["id"] if b else None)
    except Exception:
        pass
    return _fit_size(redact(d))


def _fit_size(d: dict) -> dict:
    if "state_journal" in d and len(json.dumps(d, default=str)) > MAX_DIAGNOSTICS:
        d["state_journal"] = "[left out: too large]"
    for drop in ("resources", "settings", "errors"):
        if len(json.dumps(d, default=str)) <= MAX_DIAGNOSTICS:
            break
        d[drop] = "[left out: too large]"
    return d



def _contact() -> dict:
    return db.get_setting("support_contact", {}) or {}


def _str(body: dict, k: str, n: int) -> str:
    v = body.get(k)
    v = "" if v is None else str(v).strip()
    if len(v) > n:
        raise HTTPException(422, f"{k} is longer than {n:,} characters")
    return v


@router.get("/api/support/tickets")
def list_tickets():
    _ensure_poller()
    key = _key()
    out = {"mode": "account" if key else "email", "contact": {} if key else _contact(),
           "free_key": bool(account.p34_key()) and not key, "support_email": SUPPORT_EMAIL,
           "categories": list(CATEGORIES), "severities": list(SEVERITIES), "hub_error": None}
    try:
        out["tickets"] = poll_once()
    except (HubDown, HTTPException) as e:
        out["tickets"], out["hub_error"] = _cached(), str(getattr(e, "detail", "") or e)
    _proposals().mark(out["tickets"])
    out["unread"] = unread_count()
    return out


def _proposals():
    from . import improvements
    return improvements


@router.post("/api/support/tickets")
def create_ticket(body: dict = Body(...)):
    category = str(body.get("category") or "problem")
    severity = str(body.get("severity") or "normal")
    if category not in CATEGORIES:
        raise HTTPException(422, f"category must be one of {list(CATEGORIES)}")
    if severity not in SEVERITIES:
        raise HTTPException(422, f"severity must be one of {list(SEVERITIES)}")
    subject, text = _str(body, "subject", 160), _str(body, "body", 20_000)
    if not subject:
        raise HTTPException(422, "a subject is required — one line saying what it is about")
    bid = body.get("business_id") or None
    diag = body.get("diagnostics")
    if diag is not None and not isinstance(diag, dict):
        raise HTTPException(422, "diagnostics must be a JSON object")
    if body.get("include_diagnostics") and not diag:
        diag = diagnostics(bid)
    elif diag:
        diag = _fit_size(redact(diag))
    email, name = _str(body, "email", 254), _str(body, "name", 120)
    try:
        t = send_ticket(category=category, severity=severity, subject=subject, body=text, business_id=bid,
                        diagnostics=diag, email=email, name=name)
    except HubDown as e:
        raise _down(e)
    return {"id": t["id"], "ticket": t}


NO_EMAIL = "Add your email address — without a registered P34 key that is how HyperC answers you."


def send_ticket(*, category: str, severity: str, subject: str, body: str, business_id: str | None = None,
                diagnostics: dict | None = None, email: str = "", name: str = "") -> dict:
    """Send one checked ticket to the hub and remember it here — its replies then reach the member (the poll, the notification, the menu's count) like every ticket's."""
    b = db.business(business_id) if business_id else None
    key = _key()
    if not key:
        email = email or _contact().get("email", "")
        name = name or _contact().get("name", "")
        if not email:
            raise HTTPException(422, NO_EMAIL)
    payload = {"category": category, "severity": severity, "subject": subject, "body": body,
               "diagnostics": diagnostics or None, "business_name": b["name"] if b else None,
               "market_id": b["market_id"] if b else None, "install_id": markets.install_id(),
               "edition": config.EDITION, "version": config.VERSION, "source": "app",
               "email": email or None, "name": name or None}
    res = _hub("POST", "/v1/support/tickets", body=payload, key=key)
    t = res.get("ticket") or {"id": res["id"], "subject": subject, "category": category, "status": "open"}
    _remember(t, owner=_owner(key), access_token=res.get("access_token"), business_id=business_id,
              email=email or None)
    if not key:
        db.set_setting("support_contact", {"email": email, "name": name})
    events.state(None, "support")
    return t


@router.get("/api/support/tickets/{tid}")
def get_ticket(tid: str):
    try:
        t = _hub("GET", f"/v1/support/tickets/{tid}", token=_token(tid))
    except HubDown as e:
        raise _down(e)
    _seen(t)
    events.state(None, "support")
    return _proposals().mark([t])[0]


@router.post("/api/support/tickets/{tid}/messages")
def reply(tid: str, body: dict = Body(...)):
    text = _str(body, "body", 20_000)
    if not text:
        raise HTTPException(422, "write a message first")
    try:
        t = _hub("POST", f"/v1/support/tickets/{tid}/messages", body={"body": text}, token=_token(tid))
    except HubDown as e:
        raise _down(e)
    _seen(t)
    return _proposals().mark([t])[0]


@router.post("/api/support/tickets/{tid}/{op}")
def close_or_reopen(tid: str, op: str):
    if op not in ("close", "reopen"):
        raise HTTPException(404, "op: close | reopen")
    try:
        t = _hub("POST", f"/v1/support/tickets/{tid}/{op}", token=_token(tid))
    except HubDown as e:
        raise _down(e)
    _seen(t)
    events.state(None, "support")
    return _proposals().mark([t])[0]


@router.get("/api/support/diagnostics")
def get_diagnostics(business_id: str = ""):
    return diagnostics(business_id or None)


@router.get("/api/support/unread")
def unread():
    _ensure_poller()
    n, drafts = unread_count(), _proposals().waiting_count()
    return {"count": n, "drafts": drafts, "total": n + drafts, "tip": _proposals().badge_tip(n, drafts)}
