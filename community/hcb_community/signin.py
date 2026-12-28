"""Signing in to HyperC from the app: an authorization code with PKCE and a redirect to this computer (DESIGN.md
section 5). The member signs in on hyperc.com in their browser; the app never sees the password.

The key that comes back goes through the app's own login, which checks and stores it. bizbuilder/ is not edited:
routes.py puts these functions in front of the app's own routes."""
from __future__ import annotations

import base64
import hashlib
import html
import os
import platform
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit

import httpx

from . import seeds

CLIENT_ID = "business-builder-community"
CALLBACK = "/community/signed-in"
CONSOLE = "https://api.hyperc.com/app/connect"
DASHBOARD = "https://api.hyperc.com/app"
PENDING_S = 600.0                                     # the member has this long to answer on HyperC's page
KEY = re.compile(r"(test|profit|free)-[A-Za-z0-9_-]{8,}")

WORDS = {
    "not_offered": "Signing in from the app is not available yet. Make a key on your HyperC dashboard and paste it "
                   "here.",
    "unreachable": "HyperC could not be reached. Check your internet connection and try again.",
    "waiting": "Finish signing in on the page that opened in your browser.",
    "late": "The sign-in was not finished in time. Press Sign in again.",
    "cancelled": "The sign-in was cancelled. Press Sign in when you want to try again.",
    "refused": "HyperC did not accept this sign-in. Press Sign in again.",
    "too_many": "Your HyperC account has the most signed-in apps it may have. Remove one on your dashboard, then "
                "press Sign in again.",
    "unchecked": "HyperC accepted the sign-in, but the key could not be checked. Try again in a minute.",
    "done": "You are signed in. You can close this page and go back to Business Builder.",
    "older": "A newer sign-in was started. Go on with the page that opened last.",
    "unknown": "This sign-in was not started by this app, or it was already used. Go back to Business Builder and "
               "press Sign in.",
    "check_down": "HyperC could not be reached to check the key, so it was not saved. Check your internet connection "
                  "and try again.",
    "left_key": "You are signed out on this computer. HyperC could not be told, so the key of this app still works. "
                "Remove it on your HyperC dashboard, under API keys.",
    "pasted": "You are signed out on this computer. The key you pasted still works. Remove it on your HyperC "
              "dashboard, under API keys, if you do not need it.",
    "out": "You are signed out.",
    "ended": "This computer was signed out of HyperC: the key of this app was ended there, for example on your "
             "dashboard. Sign in again to go on.",
}

_lock, _ending = threading.Lock(), threading.Lock()
_now: dict = {"state": "idle", "words": "", "attempt": None}      # what the page shows; the answer being worked on
_pending: dict = {}                                   # the sign-in that waits for its answer
_older: list[str] = []                                # the states of the ones it replaced
_offer: dict = {"at": 0.0, "said": None, "asking": False}
OFFER_S = {"yes": 60.0, "not_offered": 300.0, "unreachable": 30.0}


def console() -> str:
    """The sign-in page's address. A test names its own; anything but https or this computer is ignored."""
    named = (os.environ.get("HCB_CONNECT_URL") or "").strip().rstrip("/")
    u = urlsplit(named)
    return named if u.scheme == "https" or u.scheme == "http" and u.hostname == "127.0.0.1" else CONSOLE


def _headers(key: str | None = None) -> dict:
    from bizbuilder import config
    return {"User-Agent": config.USER_AGENT, **({"Authorization": f"Bearer {key}"} if key else {})}


# ---------------------------------------------------------------------------------------------------------------------
# is it offered?
# ---------------------------------------------------------------------------------------------------------------------

def _look() -> None:
    from bizbuilder import outbound
    said = "unreachable"
    try:
        r = outbound.get(console(), timeout=8, headers=_headers(), follow_redirects=False)
        # (asked without a request it says 400: that is the page. 404 is a console without it)
        said = "not_offered" if r.status_code == 404 else "yes" if r.status_code < 500 else "unreachable"
        still_known()
    except httpx.HTTPError:
        pass
    finally:
        with _lock:
            _offer.update(at=time.monotonic(), said=said, asking=False)


def offer(wait: float = 0.0) -> str:
    """yes | not_offered | unreachable, from the last look; an old one is renewed in the background."""
    with _lock:
        had = _offer["said"]
        if had is not None and time.monotonic() - _offer["at"] < OFFER_S[had]:
            return had
        start, _offer["asking"] = not _offer["asking"], True
    if start:
        threading.Thread(target=_look, daemon=True, name="signin-look").start()
    end = time.monotonic() + wait
    while time.monotonic() < end and _offer["asking"]:
        time.sleep(0.05)
    return _offer["said"] or "unreachable"


def still_known() -> None:
    """Revoke on HyperC's dashboard says that it signs the computer out. So when P34 does not know the key any more, the
    app forgets it and says why. A robot at work ends with its next call; the next one asks the member."""
    from bizbuilder import account, config, db, outbound
    key = account.p34_key()
    if not key or _now["state"] == "waiting":         # (a new sign-in ends the old key itself)
        return
    try:
        r = outbound.get(f"{config.P34_API_URL}/account/balance", timeout=8, headers=_headers(key))
    except httpx.HTTPError:
        return
    with _ending:
        if r.status_code == 401 and account.p34_key() == key and _now["state"] != "waiting":
            name = username() or True
            _forget_key()
            seeds.remember(ended=name)
            _say("failed", _ended_words(name))
            db.notify(None, "warn", _ended_words(name))
            print("[signin] HyperC does not know this app's key any more: signed out", flush=True)


def forget_offer() -> None:
    with _lock:
        _offer.update(at=0.0, said=None)


# ---------------------------------------------------------------------------------------------------------------------
# the sign-in
# ---------------------------------------------------------------------------------------------------------------------

def _say(state: str, words: str = "") -> None:
    with _lock:
        _now.update(state=state, words=WORDS.get(words, words))


def _key() -> str:
    from bizbuilder import account
    return account.p34_key()


def _ended_words(name) -> str:
    return WORDS["ended"] + (f" The account was @{name}." if isinstance(name, str) else "")


def connection() -> dict:
    """How this computer is signed in, for the card in Settings: {by: page|key|None, at, device}."""
    s = seeds.state()
    return {"by": ("page" if s.get("signed_in_by") == "page" else "key") if _key() else None,
            "at": s.get("signed_in_at") if _key() else None, "device": device()}


def view(wait: float = 0.0) -> dict:
    """{offered, state, words} for the page."""
    said = offer(wait)
    with _lock:
        if _now["state"] == "waiting" and _pending and time.monotonic() > _pending["until"]:
            _pending.clear()
            _now.update(state="failed", words=WORDS["late"])
        out = {"state": _now["state"], "words": _now["words"]}
    last = seeds.state().get("ended")
    if out["state"] == "idle" and last and not _key():      # (kept over a restart of the app)
        out = {"state": "failed", "words": _ended_words(last)}
    if out["state"] == "idle" and said != "yes":
        out["words"] = WORDS[said]
    return {"offered": said == "yes", **out}


def device() -> str:
    """This computer's name, so the member knows the app again on their dashboard."""
    return re.sub(r"[^\w .-]", "", platform.node() or "")[:40] or "this computer"


def start(port: int) -> str:
    """A new sign-in: the address of HyperC's page. It replaces the one before, whose page then says so."""
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    redirect = f"http://127.0.0.1:{port}{CALLBACK}"
    with _lock:
        if _pending:
            _older.append(_pending["state"])
            del _older[:-8]
        _pending.clear()
        _pending.update(verifier=verifier, state=state, redirect=redirect, until=time.monotonic() + PENDING_S)
        _now.update(state="waiting", words=WORDS["waiting"], attempt=None)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return f"{console()}?" + urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": redirect, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state, "device": device()})


def cancel() -> None:
    """The member changed their mind. A sign-in whose key is on its way is undone when it arrives (`answer`)."""
    with _lock:
        if _pending:
            _older.append(_pending["state"])
        _pending.clear()
        _now.update(state="idle", words="", attempt=None)


def _same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())


def answer(q) -> tuple[int, str]:
    """HyperC's page sent the browser back: (HTTP status, the words for the page). `q`: the query's fields."""
    said = q.get("state") or ""
    with _lock:
        p = dict(_pending)
        mine = bool(p) and _same(said, p["state"])
        if mine and time.monotonic() > p["until"]:
            _pending.clear()
            _now.update(state="failed", words=WORDS["late"])
            return 400, WORDS["late"]
        if mine:                                      # one answer per sign-in; a wrong state spends nothing
            _pending.clear()
            _now["attempt"] = said                    # (a cancel or a newer sign-in takes this away)
        elif _now["state"] == "done" and _same(said, _now["attempt"] or ""):
            return 200, WORDS["done"]                 # (the page was reloaded)
        elif any(_same(said, s) for s in _older):
            return 400, WORDS["older"]
    if not mine:
        return 400, WORDS["unknown"]
    if q.get("error") or not q.get("code"):
        _say("idle", "cancelled")
        return 200, WORDS["cancelled"]
    key, why = _exchange(q["code"], p)
    if key is None:
        _say("failed", why)
        return 502, WORDS[why]
    from bizbuilder import account
    # HyperC keeps one key per computer: with this answer it ended the one the app has from an earlier sign-in, if that
    # was the same account. So the new key is only given back when there is no such earlier one to lose.
    old = account.p34_key() if seeds.state().get("signed_in_by") == "page" else ""
    with _lock:
        gone = _now["attempt"] != said                # cancelled, or replaced, while HyperC answered
    if gone and not old:
        revoke(key)
        return 400, WORDS["older"]
    try:
        login(key, by="page")
    except LoginFailed as e:
        if e.status in (401, 403, 422):
            revoke(key)
            _say("failed", "unchecked")
            return 502, WORDS["unchecked"]
        _keep(key)                                    # HyperC made this key a second ago; P34 is only out of reach
    if old and old != key:
        revoke(old)                                   # (another account's: nobody uses it any more)
    if gone:
        return 400, WORDS["older"]
    _say("done", "done")
    return 200, WORDS["done"]


def _exchange(code: str, p: dict) -> tuple[str | None, str]:
    """(the key, "") or (None, which words)."""
    from bizbuilder import markets, outbound
    try:
        r = outbound.post(f"{console()}/token", timeout=20, headers=_headers(), data={
            "grant_type": "authorization_code", "client_id": CLIENT_ID, "code": code, "redirect_uri": p["redirect"],
            "code_verifier": p["verifier"], "install_id": markets.install_id()})
        doc = r.json() if r.status_code in (200, 400, 401, 409) else {}
    except (httpx.HTTPError, ValueError):
        return None, "unreachable"
    if not isinstance(doc, dict):
        return None, "refused"
    key = doc.get("access_token")
    if r.status_code == 200 and isinstance(key, str) and KEY.fullmatch(key):
        return key, ""
    if r.status_code >= 500:
        return None, "unreachable"
    return None, "too_many" if doc.get("error") == "too_many_apps" else "refused"


def revoke(key: str) -> bool:
    """Tell HyperC this app's key is not used any more. False when HyperC did not say yes."""
    from bizbuilder import outbound
    try:
        return outbound.post(f"{console()}/revoke", timeout=8, headers=_headers(key)).status_code == 200
    except httpx.HTTPError:
        return False


class LoginFailed(Exception):
    def __init__(self, status: int, words: str):
        super().__init__(words)
        self.status, self.words = status, words


def login(key: str, by: str = "key") -> dict:
    """The app's own login, with an answer in words when P34 cannot be reached (the app itself ends in an error 500),
    and with the account's name asked again: the app keeps the name of the account before (app_access)."""
    from fastapi import HTTPException

    from bizbuilder import account, app
    out: dict | None = None
    try:
        out = app.login({"p34_key": key})
    except HTTPException as e:
        raise LoginFailed(e.status_code, str(e.detail)) from None
    except Exception as e:  # noqa: BLE001 - the network, mostly. The key may be stored already: then it was good
        if account.p34_key() != (key or "").strip():
            if not isinstance(e, httpx.HTTPError):
                print(f"[signin] the key could not be checked: {type(e).__name__}", flush=True)
            raise LoginFailed(502, WORDS["check_down"]) from None
    _now_signed_in(by)
    return out or {"ok": True, "capabilities": account.capabilities()}


def _now_signed_in(by: str) -> None:
    from bizbuilder import app_access

    from . import datagw, outage
    seeds.remember(signed_in_by=by, signed_in_at=time.time(), left_hyperc=None, ended=None)
    datagw.forget()
    datagw.state()                                    # (asked beside the next line, so the page has both at once)
    app_access.forget_owner()
    try:
        app_access.owner(force=True)
    except Exception:  # noqa: BLE001 - the name is asked again later
        pass
    datagw.state(wait=3.0)
    try:
        outage.model_here()
    except Exception as e:  # noqa: BLE001 - the member is signed in; the business still asks
        print(f"[signin] a business that waits for a model did not go on: {type(e).__name__}: {e}", flush=True)


def _keep(key: str) -> None:
    """Store a key unchecked, as the app's login stores a checked one."""
    from bizbuilder import db, tier, vault
    vault.put("__p34_key", kind="api_key", secret=key, notes="community-edition login")
    db.set_setting("skip_login", False)
    tier.forget()
    _now_signed_in("page")


def paste(body: dict) -> dict:
    """The login page's key field: the app's POST /api/login."""
    from bizbuilder import account
    old, how = account.p34_key(), seeds.state().get("signed_in_by")
    out = login(str((body or {}).get("p34_key") or ""))
    if old and old != account.p34_key() and how == "page":
        revoke(old)
    _say("idle")
    return out


def hyperc_runs() -> list[str]:
    """The robots at work on HyperC's models now. They stop with the account: no other model takes over in the middle."""
    from bizbuilder import account, codex_runner, db, runtimes
    out = []
    for r in db.q("SELECT id, runtime, model FROM runs WHERE status='running' AND kind!='scheduler'"):
        rid = r["runtime"] or "hyperc"
        hub = rid in runtimes.SENIOR or rid == "hyperc" and account.llm_provider() == "hub"
        if hub and not (r["model"] or "").startswith("own/") and codex_runner.is_running(r["id"]):
            out.append(r["id"])
    return out


class StillWorking(Exception):
    """Signing out would stop robots, and the member did not say so yet. `n`: how many."""

    def __init__(self, n: int):
        super().__init__(f"{n} {'robot works' if n == 1 else 'robots work'} on HyperC's models. Signing out stops "
                         f"{'it' if n == 1 else 'them'}.")
        self.n = n


def _stop_robots() -> None:
    from bizbuilder import app
    for run_id in hyperc_runs():
        app.run_op(run_id, "stop")                    # (as the member's own Stop: a main robot then asks what is next)


def _forget_key() -> dict:
    from bizbuilder import app, app_access

    from . import datagw, seams
    left = {"left_hyperc": True} if seams._hyperc_key() else {}
    out = app.logout()
    seeds.remember(signed_in_by=None, signed_in_at=None, ended=None, **left)
    app_access.forget_owner()
    datagw.forget()
    return out if isinstance(out, dict) else {}


def logout(stop_robots: bool = False) -> dict:
    """The app's POST /api/logout forgets the key on this computer; HyperC is told first, so it stops working there."""
    from bizbuilder import account

    from . import seams
    key, how, hyperc = account.p34_key(), seeds.state().get("signed_in_by"), bool(seams._hyperc_key())
    n = len(hyperc_runs()) if hyperc else 0
    if n and not stop_robots:
        raise StillWorking(n)
    _stop_robots()
    done = revoke(key) if key and how == "page" else None
    out = _forget_key()
    if hyperc:
        _stop_robots()                                # (one that started meanwhile)
    _say("idle")
    words = "out" if done or not key else "left_key" if how == "page" else "pasted"
    return {**out, "revoked": bool(done or not key), "words": WORDS[words]}


def username() -> str | None:
    from bizbuilder import app_access
    return app_access.known_owner_name()


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Business Builder</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>
body{{font:17px/1.5 system-ui,sans-serif;max-width:34em;margin:18vh auto;padding:0 1.5em;color:#1a1a1a;background:#fff}}
h1{{font-size:1.3em}}@media(prefers-color-scheme:dark){{body{{color:#eee;background:#161616}}}}</style></head>
<body><h1>Business Builder</h1><p>{words}</p></body></html>"""
PAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"}


def page(words: str) -> str:
    return PAGE.format(words=html.escape(words))
