"""The member's ChatGPT plan as a source of models: OpenAI's sign-in for open-source apps that run on the user's computer
(https://developers.openai.com/siwc/token-sharing-open-source, read December 2026; DESIGN.md section 6).

The member signs in on OpenAI's page in their browser and agrees there that this app may use their plan. What comes back is
kept in the app's vault only (`__chatgpt_plan`), masked wherever the app shows a text, and sent to OpenAI only: the
access token with a call (models/engine.py), the refresh token when the access token ends, both at the sign-out. Robots
get neither: they call the router.

`chatgpt.json` holds what is no secret: this computer's id, the client id OpenAI gave this app for the member's account,
and whose account it is. Both ids stay after a sign-out, as OpenAI asks, so the next sign-in is the same app there."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets as rnd
import sqlite3
import threading
import time
import uuid
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import shared, signin

NEW_CLIENT = "dynamic_agent_client"                   # the first sign-in registers this app and gets an id of its own
APP_NAME = "Business Builder"
CALLBACK = "/community/chatgpt/callback"              # (only the port may change between two sign-ins)
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN = "chatgpt.tokens.use.direct"
RESOURCE = "https://api.openai.com/v1"                # a name to OpenAI, whatever address is called
USAGE = "https://chatgpt.com/settings/usage"
VAULT, FILE = "__chatgpt_plan", "chatgpt.json"
PID, MODEL, CONTEXT = "chatgpt", "gpt-6.2-sol", 500_000
PENDING_S = 600.0
EARLY_S = 120.0                                       # a token is renewed so long before its end
AGAIN_S = 20.0                                        # OpenAI could not be reached for a new one: not asked again sooner
# a refresh token that will never work again; anything else may be a bad minute
ENDED = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated",
         "refresh_token_reused"}

WORDS = {
    "waiting": "Finish signing in on the ChatGPT page that opened in your browser.",
    "late": "The sign-in was not finished in time. Press Continue with ChatGPT again.",
    "denied": "ChatGPT was not connected: the request was not allowed on OpenAI's page. Nothing was changed.",
    "unfinished": "OpenAI did not finish connecting this app. Press Continue with ChatGPT again.",
    "refused": "OpenAI did not accept this sign-in. Press Continue with ChatGPT again.",
    "client": "OpenAI does not accept this app any more (invalid_client). Update Business Builder, or use another model.",
    "unreachable": "OpenAI could not be reached. Check your internet connection and try again.",
    "unproven": "The answer could not be proven to come from OpenAI, so it was not used. Try again. If it goes on, check this "
                "computer's date and time.",
    "other": "You chose another ChatGPT account than the one connected before. To change it, press Use another account.",
    "older": "A newer sign-in was started. Go on with the page that opened last.",
    "unknown": "This sign-in was not started by this app, or it was already used. Go back to Business Builder and press "
               "Continue with ChatGPT.",
    "done": "ChatGPT is connected. You can close this page and go back to Business Builder.",
    "no_plan": "You are signed in, but this app may not use your ChatGPT plan. Turn that on, or use another model.",
    "ended": "Your ChatGPT sign-in has ended. Sign in to ChatGPT again on the Models page.",
    "out": "This computer is signed out of ChatGPT.",
    "unconfirmed": "This computer is signed out of ChatGPT, but OpenAI did not confirm that the connection ended there. You can "
                   "disconnect Business Builder in ChatGPT, under Settings.",
}
OFF = "ChatGPT is not connected. Sign in to ChatGPT on the Models page."

router = APIRouter()
_lock = threading.RLock()                             # what is below, and the vault entry
_renewing = threading.Lock()                          # one refresh at a time: a refresh token works once
_now: dict = {"state": "idle", "words": "", "attempt": None}
_pending: dict = {}
_older: list[str] = []
_kept: dict[str, Any] = {"read": False, "value": None}       # the vault entry, read once
_seen: list[str] = []                                 # every token this process held: masked also after its end
_failed_at = 0.0


def _here(name: str, real: str) -> str:
    """OpenAI's address. A test names a stand-in: on this computer only, anything else is ignored."""
    named = (os.environ.get(name) or "").strip().rstrip("/")
    u = urlsplit(named)
    return named if u.scheme == "http" and u.hostname == "127.0.0.1" else real


def auth() -> str:
    return _here("HCB_CHATGPT_AUTH_URL", "https://auth.openai.com")


def api() -> str:
    return _here("HCB_CHATGPT_API_URL", RESOURCE)


# ---------------------------------------------------------------------------------------------------------------------
# what is kept
# ---------------------------------------------------------------------------------------------------------------------

def _file() -> dict:
    d = shared.read_json(FILE, {})
    return d if isinstance(d, dict) else {}


def _note(**more: Any) -> dict:
    with _lock:
        d = {**_file(), **more}
        d = {k: v for k, v in d.items() if v is not None}
        shared.write_json(FILE, d)
        return d


def _host_id() -> str:
    """This computer's name to OpenAI: random, made before the first sign-in, never changed."""
    with _lock:
        return _file().get("host_id") or _note(host_id=f"urn:uuid:{uuid.uuid4()}")["host_id"]


def _record() -> dict | None:
    """{access, refresh, id, expires_at, earliest, scopes, client_id, sub}, None while signed out."""
    with _lock:
        if not _kept["read"]:
            from bizbuilder import vault
            try:
                d = json.loads(vault.secret(VAULT) or "null")
            except ValueError:
                d = None
            _kept.update(read=True, value=d if isinstance(d, dict) and d.get("client_id") else None)
            _remember(_kept["value"])
        return _kept["value"]


def _remember(d: dict | None) -> None:
    for k in ("access", "refresh", "id"):
        v = (d or {}).get(k)
        if v and v not in _seen:
            _seen.append(v)
    del _seen[:-30]


def _keep(d: dict | None) -> None:
    """All of it in one write: a new refresh token without its access token, or the old one kept, ends the sign-in."""
    from bizbuilder import vault
    with _lock:
        _remember(d)
        if d is None:
            vault.delete(VAULT)
        else:
            vault.put(VAULT, kind="api_key", secret=json.dumps(d), notes="ChatGPT sign-in (Models)")
        _kept.update(read=True, value=d)


def forget_memory() -> None:
    """For a test that changed the home under this module."""
    global _failed_at
    with _lock:
        _kept.update(read=False, value=None)
        _now.update(state="idle", words="", attempt=None)
        _pending.clear()
        _older.clear()
        _failed_at = 0.0


def secrets() -> list[str]:
    """Masked in every console, log line and report of the app."""
    _record()
    return [x for x in _seen if len(x) >= 8]


def _scopes(d: dict | None) -> set[str]:
    return set(str((d or {}).get("scopes") or "").split())


def why_off() -> str:
    """Why the plan's models cannot be used now, for the member; "" when they can."""
    d = _record()
    if d and d.get("access"):
        return "" if PLAN in _scopes(d) else WORDS["no_plan"]
    return WORDS["ended"] if _file().get("ended") else OFF


def state() -> dict:
    """For the page: {state: out | waiting | on | no_plan | ended, words, email, known, notice, model, trouble, usage}."""
    from .models import registry, troubles
    d, f = _record(), _file()
    with _lock:
        if _now["state"] == "waiting" and _pending and time.monotonic() > _pending["until"]:
            _older.append(_pending["state"])
            _pending.clear()
            _now.update(state="failed", words=WORDS["late"])
        now, words = _now["state"], _now["words"]
    kept = "on" if d and PLAN in _scopes(d) else "no_plan" if d else "ended" if f.get("ended") else "out"
    p = next((p for p in registry.providers() if p["kind"] == "chatgpt"), None)
    t = registry.find(p["models"][0]["id"]) if p and p["models"] else None
    trouble = troubles.of(t) if t and kept == "on" else None
    return {"state": "waiting" if now == "waiting" else kept, "failed": now == "failed",
            "words": words or {"no_plan": WORDS["no_plan"], "ended": WORDS["ended"]}.get(kept, ""),
            "email": f.get("email") if kept != "out" else None, "known": bool(f.get("client_id")),
            "notice": kept == "on" and not f.get("told"), "model": t.model["id"] if t else None,
            "trouble": {"kind": trouble["kind"], "words": trouble["words"]} if trouble else None, "usage": USAGE}


# ---------------------------------------------------------------------------------------------------------------------
# the sign-in
# ---------------------------------------------------------------------------------------------------------------------

def _say(state_: str, words: str = "") -> None:
    with _lock:
        _now.update(state=state_, words=WORDS.get(words, words))


def start(port: int, *, other: bool = False, consent: bool = False) -> str:
    """The address of OpenAI's page for a new sign-in. `other`: another account, so nothing of the last one is sent.
    `consent`: the member wants to turn on the use of their plan after all."""
    f, d = {} if other else _file(), None if other else _record()
    verifier, state_, nonce = rnd.token_urlsafe(48), rnd.token_urlsafe(24), rnd.token_urlsafe(24)
    p = {"verifier": verifier, "state": state_, "nonce": nonce, "client_id": f.get("client_id") or None, "sub": f.get("sub"),
         "redirect": f"http://127.0.0.1:{port}{CALLBACK}", "until": time.monotonic() + PENDING_S}
    host = _host_id()
    with _lock:
        if _pending:
            _older.append(_pending["state"])
            del _older[:-8]
        _pending.clear()
        _pending.update(p)
        _now.update(state="waiting", words=WORDS["waiting"], attempt=None)
    q = {"client_id": p["client_id"] or NEW_CLIENT, "ext_agent_host_id": host, "response_type": "code",
         "redirect_uri": p["redirect"], "scope": SCOPES, "resource": RESOURCE, "state": state_, "nonce": nonce,
         "code_challenge_method": "S256",
         "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()}
    if not p["client_id"]:
        q["agent_name_hint"] = APP_NAME
    else:                                             # (which account it was; the page then does not ask)
        q |= {"id_token_hint": d["id"]} if d and d.get("id") else {}
        q |= {"login_hint": f["email"]} if f.get("email") else {}
    if consent:
        q["prompt"] = "consent"
    return f"{auth()}/api/accounts/authorize?{urlencode(q)}"


def cancel() -> None:
    with _lock:
        if _pending:
            _older.append(_pending["state"])
        _pending.clear()
        _now.update(state="idle", words="", attempt=None)


def answer(q: Any) -> tuple[int, str]:
    """OpenAI's page sent the browser back: (HTTP status, words for the page). Nothing of the connected account changes
    before the new one is proven."""
    said = q.get("state") or ""
    with _lock:
        p = dict(_pending)
        mine = bool(p) and signin._same(said, p["state"])
        if mine:                                      # one answer per sign-in; a wrong state spends nothing
            _pending.clear()
            _now["attempt"] = said
        elif _now["state"] == "done" and signin._same(said, _now["attempt"] or ""):
            return 200, WORDS["done"]                 # (the page was reloaded)
        elif any(signin._same(said, s) for s in _older):
            return 400, WORDS["older"]
    if not mine:
        return 400, WORDS["unknown"]
    try:
        late = time.monotonic() > p["until"]
        words = _finish(q, p) if not late else "late"
    except _No as e:
        words = str(e)
    with _lock:
        if _now["attempt"] != said:                   # cancelled or replaced while OpenAI answered (_store kept nothing)
            return 400, WORDS["older"]
        good = words in ("done", "no_plan")
        _now.update(state="done" if good else "idle" if words == "denied" else "failed",
                    words="" if words == "done" else WORDS[words])
    return (200 if good or words == "denied" else 502 if words in ("unreachable", "refused") else 400), WORDS[words]


class _No(Exception):
    """The sign-in ends here; the text is a key of WORDS."""


def _finish(q: Any, p: dict) -> str:
    if q.get("iss") and q.get("iss") != auth():       # (another server's answer: RFC 9207)
        raise _No("unproven")
    if q.get("error"):
        return "denied" if q["error"] == "access_denied" else "refused"
    given = q.get("client_id") or ""
    if p["client_id"]:
        if given and given != p["client_id"]:
            raise _No("refused")
    elif not given or given == NEW_CLIENT or not re.fullmatch(r"[\x21-\x7e]{1,200}", given):
        raise _No("unfinished")
    cid = p["client_id"] or given
    if not q.get("code"):
        raise _No("unfinished")
    status, got = _token({"grant_type": "authorization_code", "client_id": cid, "code": q["code"], "code_verifier": p["verifier"],
                          "redirect_uri": p["redirect"], "resource": RESOURCE})
    if status != 200:
        if not p["client_id"] and _record() is None:
            _note(client_id=cid, sub=None, email=None)       # (it is registered: the next try goes on with this one)
        raise _No("unreachable" if status in (0, 429) or status >= 500 else "client" if _code(got) == "invalid_client"
                  else "refused")
    who = _proven(str(got.get("id_token") or ""), cid, p["nonce"])
    if p["sub"] and who["sub"] != p["sub"]:
        raise _No("other")
    if not isinstance(got.get("access_token"), str) or not got["access_token"]:
        raise _No("refused")
    _store(got, cid, who, p)
    return "done" if PLAN in _scopes(_record()) else "no_plan"


def _token(form: dict) -> tuple[int, dict]:
    """The token endpoint's (status, answer); status 0: not reached. Its text never goes into a log or an error."""
    from bizbuilder import outbound
    try:
        r = outbound.post(f"{auth()}/api/accounts/oauth/token", data=form, timeout=20, headers=_agent())
        d = r.json()
    except httpx.HTTPError:
        return 0, {}
    except ValueError:
        return (r.status_code if r.status_code != 200 else 0), {}
    return r.status_code, d if isinstance(d, dict) else {}


def _agent() -> dict:
    return {"User-Agent": "business-builder-community", "Accept": "application/json"}


def _code(d: dict) -> str:
    e = d.get("error")
    return str((e.get("code") or e.get("type") if isinstance(e, dict) else e) or d.get("code") or "")


def _b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _proven(token: str, client_id: str, nonce: str) -> dict:
    """The claims of an ID token OpenAI signed for this app and this very sign-in, or _No."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.hazmat.primitives.hashes import SHA256

    from bizbuilder import outbound
    try:
        head, body, seal = token.split(".")
        h, c = json.loads(_b64(head)), json.loads(_b64(body))
        if h.get("alg") != "RS256":
            raise _No("unproven")
        keys = outbound.get(f"{auth()}/.well-known/jwks.json", timeout=15, headers=_agent()).raise_for_status().json()["keys"]
        k = next(k for k in keys if k.get("kty") == "RSA" and k.get("kid") == h.get("kid"))
        n, e = (int.from_bytes(_b64(k[x])) for x in ("n", "e"))
        rsa.RSAPublicNumbers(e, n).public_key().verify(_b64(seal), f"{head}.{body}".encode(), padding.PKCS1v15(), SHA256())
        aud = c.get("aud") if isinstance(c.get("aud"), list) else [c.get("aud")]
        if c.get("iss") != auth() or client_id not in aud or float(c["exp"]) < time.time() - 60 \
                or not signin._same(str(c.get("nonce") or ""), nonce) or not c.get("sub"):
            raise _No("unproven")
        return c
    except httpx.HTTPError:
        raise _No("unreachable") from None
    except (InvalidSignature, StopIteration, ValueError, KeyError, TypeError, AttributeError):
        raise _No("unproven") from None


def _taken(got: dict, before: dict | None = None) -> dict:
    """The token endpoint's answer as it is kept; what a refresh leaves out stays."""
    def seconds(v: Any, otherwise: float) -> float:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else otherwise
    b, now = before or {}, time.time()
    return {**b, "access": got["access_token"], "refresh": got.get("refresh_token") or b.get("refresh") or "",
            "id": got.get("id_token") or b.get("id") or "", "expires_at": now + seconds(got.get("expires_in"), 3600.0),
            "earliest": seconds(got.get("earliest_refresh_at"), 0.0),
            "scopes": got["scope"] if isinstance(got.get("scope"), str) else b.get("scopes") or ""}


def _store(got: dict, client_id: str, who: dict, p: dict) -> None:
    before = _record()
    with _renewing, _lock:                            # (a refresh of the old sign-in must not write over the new one)
        if _now["attempt"] != p["state"]:
            gone = True
        else:
            gone = False
            _keep({**_taken(got), "client_id": client_id, "sub": who["sub"]})
            _note(client_id=client_id, sub=who["sub"], email=str(who.get("email") or "")[:200] or None, ended=None)
    if gone:                                          # (nobody waits for it any more: ended at OpenAI too)
        _revoke(got.get("refresh_token"), client_id, tries=1)
        raise _No("older")
    if before and before.get("client_id") != client_id:
        _revoke(before.get("refresh"), before["client_id"], tries=1)      # another account's: nobody uses it any more
    if PLAN in _scopes(_record()):
        _offer_models()


def _offer_models() -> None:
    """The plan is on the Models page now, with OpenAI's best model for robots."""
    from .models import api as page
    try:
        page.plan_here(PID, MODEL)
    except Exception as e:  # noqa: BLE001 - the member is signed in; Models adds a model by hand
        print(f"[chatgpt] the plan's model was not added: {type(e).__name__}", flush=True)


# ---------------------------------------------------------------------------------------------------------------------
# the token of a call
# ---------------------------------------------------------------------------------------------------------------------

def _refused(words: str, kind: str = "refused", code: str = "upstream_unavailable") -> Exception:
    from .models.wires import ProviderError
    return ProviderError(503, code, words, kind)


def token() -> str:
    """The access token as it is, for a request that is being written. `ready` renews it."""
    return (_record() or {}).get("access") or ""


def ready(used: str = "") -> str:
    """A token to call with; it waits for OpenAI when the kept one ends soon. `used`: OpenAI refused this one (HTTP 401), so
    another is needed. Raises wires.ProviderError with words when there is none."""
    global _failed_at
    why = why_off()
    if why:
        raise _refused(why)
    d = _record()
    if not _due(d, used):
        return d["access"]
    with _renewing:
        d = _record()                                 # (another call may have renewed it meanwhile)
        if d is None:
            raise _refused(why_off() or OFF)
        if not _due(d, used):
            return d["access"]
        alive = d["expires_at"] > time.time() + 5 and d["access"] != used
        if time.monotonic() - _failed_at < AGAIN_S and _failed_at:
            if alive:
                return d["access"]
            raise _refused(WORDS["unreachable"], "unreachable")
        status, got = _token({"grant_type": "refresh_token", "client_id": d["client_id"], "refresh_token": d["refresh"],
                              "resource": RESOURCE})
        if status == 200 and isinstance(got.get("access_token"), str) and got["access_token"]:
            _failed_at = 0.0
            new = _taken(got, d)
            try:
                _keep(new)
            except (sqlite3.Error, OSError) as e:     # the old pair is spent: this process goes on with the new one
                print(f"[chatgpt] the renewed sign-in was not saved: {type(e).__name__}", flush=True)
                with _lock:
                    _kept.update(read=True, value=new)
            why = why_off()
            if why:
                raise _refused(why)
            return token()
        if _code(got) in ENDED:
            _end()
            raise _refused(WORDS["ended"])
        if _code(got) == "invalid_client":
            raise _refused(WORDS["client"])
        _failed_at = time.monotonic()                 # (a bad minute at OpenAI ends no sign-in)
        if alive:
            return d["access"]
        raise _refused(WORDS["unreachable"] if status == 0 else f"OpenAI could not renew your ChatGPT sign-in (HTTP {status}). "
                       "The robot tries again by itself.", "unreachable" if status == 0 else "busy")


def _due(d: dict, used: str) -> bool:
    if used:
        return d["access"] == used
    left = d["expires_at"] - time.time()
    return left < 5 or left < EARLY_S and time.time() >= d.get("earliest", 0)


def _end() -> None:
    from bizbuilder import db
    _keep(None)
    _note(ended=True)
    db.notify(None, "warn", WORDS["ended"])


# ---------------------------------------------------------------------------------------------------------------------
# the sign-out
# ---------------------------------------------------------------------------------------------------------------------

def _revoke(refresh: str | None, client_id: str, tries: int = 3) -> bool:
    """OpenAI is told that this sign-in is over. False when it did not say yes."""
    from bizbuilder import outbound
    if not refresh:
        return True
    url = f"{auth()}/api/accounts/oauth/revoke"
    try:
        named = outbound.get(f"{auth()}/.well-known/openid-configuration", timeout=8, headers=_agent()).json()["revocation_endpoint"]
        url = named if urlsplit(named)[:2] == urlsplit(auth())[:2] else url
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    for n in range(tries):
        if n:
            time.sleep(0.5 * 2 ** n)
        try:
            r = outbound.post(url, timeout=8, headers=_agent(),
                              data={"token": refresh, "token_type_hint": "refresh_token", "client_id": client_id})
        except httpx.HTTPError:
            continue
        if r.status_code < 500:
            return r.status_code == 200
    return False


def signout() -> dict:
    """Calls stop first, then OpenAI is told, then the tokens go. The ids stay for the next sign-in."""
    cancel()
    with _renewing:
        d = _record()
        with _lock:
            _kept.update(read=True, value=None)       # from here on no call gets the token
        try:
            done = _revoke(d.get("refresh"), d["client_id"]) if d else True
        finally:
            _keep(None)
            _note(ended=None)
    from .models import api as page
    page._tell_app()
    _say("idle", "out" if done else "unconfirmed")
    return {"revoked": done, "words": WORDS["out" if done else "unconfirmed"]}


# ---------------------------------------------------------------------------------------------------------------------
# what OpenAI refuses a call with
# ---------------------------------------------------------------------------------------------------------------------

def refusal(status: int, text: str, request_id: str = "") -> Exception | None:
    """The plan's own errors in words (wires.ProviderError), None for one that every OpenAI account may get. `status` 0: it
    came inside an answer that had begun."""
    from .models.wires import ProviderError, quote
    try:
        d = json.loads(text)
    except ValueError:
        d = {}
    d = d if isinstance(d, dict) else {}
    e = d.get("error") if isinstance(d.get("error"), dict) else d
    code, param = str(e.get("code") or e.get("type") or ""), str(e.get("param") or "")
    name = f" (request {request_id[:80]})" if re.fullmatch(r"[\w.-]+", request_id or "") else ""
    quoted = quote(text, token())
    said = f" OpenAI said: {quoted}" if quoted else ""
    if code == "subscription_sharing_usage_limit_exceeded":
        return ProviderError(503, "upstream_unavailable", "Usage limit reached: your ChatGPT plan, or this app's share of it, is "
                             f"used up for now. See it at {USAGE}, or choose another robot model in Models.", "limit")
    if code == "subscription_sharing_user_not_eligible":
        return ProviderError(503, "upstream_unavailable", "OpenAI does not let this ChatGPT account or workspace use its plan in "
                             "other apps. Choose another robot model in Models.", "refused")
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
        return ProviderError(503, "upstream_unavailable", "OpenAI could not check your ChatGPT plan just now. The robot tries "
                             "again by itself.", "busy")
    if code == "subscription_sharing_unsupported_capability":
        what = f": {param[:80]}" if param else ""
        return ProviderError(400, "invalid_request", f"A ChatGPT plan does not take a part of this request{what}.{said}")
    if code in ("subscription_sharing_route_not_supported", "chatpass_v2_scope_not_authorized",
                "chatpass_v2_invalid_authorization_context"):
        return ProviderError(503, "upstream_unavailable", f"OpenAI does not allow this app to use your ChatGPT plan ({code})"
                             f"{name}. Choose another robot model in Models.", "refused")
    if code == "subscription_sharing_invalid_user" or status == 401:
        return ProviderError(503, "upstream_unavailable", f"OpenAI did not accept your ChatGPT sign-in now{name}. Try again later, "
                             f"or sign out of ChatGPT and in again in Models.{said}", "refused")
    if status == 403:
        return ProviderError(503, "upstream_unavailable", f"OpenAI does not allow this use of your ChatGPT plan here{name}.{said}",
                             "refused")
    return None


# ---------------------------------------------------------------------------------------------------------------------
# the page's calls
# ---------------------------------------------------------------------------------------------------------------------

def _member(request: Request) -> None:
    from bizbuilder import caller
    if caller.of(request)["agent"]:
        raise HTTPException(403, "Only you can connect ChatGPT: open Models in the app.")


@router.get("/api/community/chatgpt")
def get_state():
    return state()


@router.post("/api/community/chatgpt/signin")
def post_signin(request: Request, body: dict | None = Body(None)):
    _member(request)
    from bizbuilder import config
    b = body or {}
    return {"url": start(config.PORT, other=b.get("other") is True, consent=b.get("consent") is True)}


@router.post("/api/community/chatgpt/cancel")
def post_cancel(request: Request):
    _member(request)
    cancel()
    return state()


@router.post("/api/community/chatgpt/seen")
def post_seen(request: Request):
    """The member read that their plan is used (shown once, after the first sign-in)."""
    _member(request)
    _note(told=True)
    return state()


@router.post("/api/community/chatgpt/signout")
def post_signout(request: Request):
    _member(request)
    return {**signout(), "chatgpt": state()}


@router.get(CALLBACK, include_in_schema=False)
def signed_in(request: Request):
    status, words = answer(request.query_params)
    return HTMLResponse(signin.page(words), status_code=status, headers=signin.PAGE_HEADERS)
