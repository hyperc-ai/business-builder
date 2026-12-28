"""The community edition's own addresses, put in front of the app's routes (DESIGN.md section 7).

/community/web/*          the page's additions (web/)
/community/signed-in      where HyperC's sign-in page sends the browser back
/api/community/*          what the additions ask and do; the model part is models/api.py
"/", /api/login, /api/logout, /api/skip, /api/settings, /api/settings/byok   the app's own answers with something added

`hidden` in the state names what cannot work on this computer. The page leaves it out. The keys:

share_app        a link to this app for other people: it goes through the workspace gateway, which only HyperC hosts
publish_service  hosting a group's service: HyperC sends its calls to the member's hosted workspace, never to a computer
                 at home (and without a jail the service would run with the member's own rights)
use_service      calling a group's service: there is no public address for it yet
achievements     HyperC's rewards: kept for hosted workspaces
hub_commands     "let HyperC send commands to this app": the community edition never asks for any
business_chat    the Business chat acts with the member's rights: in a jail, or without one after the member accepted it (unjailed.py)
bot_deep         HyperC Bot's deep engine: the same
bot_chrome       HyperC Bot's own Chrome: it needs a virtual display, which only Linux has
claude           Claude Code as the robots' agent on Windows, until its installer (claude_install.py) was tried there"""
from __future__ import annotations

import errno
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Mount

from . import (VERSION, agents_own, browser_setup, chatgpt, datagw, engine, isolation, peers, seams, seeds, share, signin,
               unjailed)

WEB = pathlib.Path(__file__).resolve().parent / "web"
TAGS = ('<link rel="stylesheet" href="community/web/community.css">\n'
        '<script type="module" src="community/web/community.js"></script>\n')
# the desktop app's own mark, in place of the hosted app's letter: a member may have a tab of each
ICON = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' rx='7' fill='#0B1019'/>"
        "<circle cx='16.4' cy='6.8' r='2.2' fill='#E9AF45'/><path d='M21.07 13.73A6.6 6.6 0 1 0 21.07 23.07' fill='none' "
        "stroke='#E9AF45' stroke-width='3.8' stroke-linecap='round'/></svg>")
APP_ICON = re.compile(r'<link rel="icon" href="[^"]*">')
ALWAYS_HIDDEN = ("share_app", "publish_service", "use_service", "achievements", "hub_commands")
router = APIRouter()
_alive = ""                                           # host.py: how it knows its own server from another one's


def hidden() -> list[str]:
    from bizbuilder import ugs
    out = list(ALWAYS_HIDDEN)
    if not ugs.bwrap_state()["ok"]:
        out += [x for x in ("business_chat", "bot_deep") if x not in unjailed.opens()]
    if not sys.platform.startswith("linux"):
        out.append("bot_chrome")
    return out + agents_own.hides()


def state(wait: float = 0.0) -> dict:
    from bizbuilder import account

    from .models import registry
    said = signin.view(wait)                          # (first: it notices a key that HyperC ended)
    key, hyperc = account.p34_key(), seams._hyperc_key()
    name = signin.username() if key else None
    return {
        "version": VERSION,
        "platform": {"win32": "windows", "darwin": "mac"}.get(sys.platform, "linux"),
        "signed_in": bool(key),
        "account": {"username": name} if name else None,
        "signin": said,
        "connection": signin.connection(),
        "welcome": {"done": bool(seeds.state().get("welcome"))},
        "privacy": seeds.privacy(),
        "datagw": datagw.state(wait),
        "isolation": isolation.state(),
        "browser": browser_setup.state(),
        "own_models": len(registry.models()),
        "own_small": sum(registry.fits(m, "small") for _, m in registry.models()),        # (those the supervisor can use)
        "hyperc_runs": len(signin.hyperc_runs()) if hyperc else 0,
        "engine": engine.state(),
        "chatgpt": chatgpt.state(),
        "agents": agents_own.state(),
        "unrestricted": unjailed.state(),
        "share": share.state(),
        "hidden": hidden(),
    }


@router.get("/api/community/state")
def get_state():
    return state(wait=3.0)


@router.post("/api/community/signin")
def post_signin():
    said = signin.offer(9.0)
    if said != "yes":
        raise HTTPException(409 if said == "not_offered" else 502, signin.WORDS[said])
    from bizbuilder import config
    return {"url": signin.start(config.PORT)}


@router.post("/api/community/signin/cancel")
def post_cancel():
    signin.cancel()
    return {}


@router.get(signin.CALLBACK, include_in_schema=False)
def signed_in(request: Request):
    status, words = signin.answer(request.query_params)
    return HTMLResponse(signin.page(words), status_code=status, headers=signin.PAGE_HEADERS)


@router.post("/api/community/welcome")
def post_welcome(body: dict = Body(...)):
    try:
        seeds.welcome(body)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    return state()


@router.post("/api/community/browser/install")
def post_browser():
    browser_setup.install()
    return state()


FILE_MANAGER = {"darwin": ["open", "-a", "Finder"]}.get(sys.platform, ["xdg-open"])


@router.post("/api/community/open-folder")
def post_open_folder(request: Request, body: dict = Body(...)):
    """A business's folder in the computer's file manager, for the member's page only: it opens a window."""
    from bizbuilder import caller, db
    if caller.of(request)["agent"]:
        raise HTTPException(403, "Only you can open a folder on your computer.")
    b = db.business(str(body.get("business_id") or ""))
    if not b:
        raise HTTPException(404, "This business is not here any more. Reload the page.")
    folder = os.path.realpath(b["folder"])
    if not os.path.isdir(folder):
        raise HTTPException(404, f"The folder {folder} is not there any more.")
    try:
        if sys.platform == "win32":
            os.startfile(folder)                      # noqa: S606 - a folder: Explorer
            return {}
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HCB_", "P34_"))}
        p = subprocess.Popen([*FILE_MANAGER, folder], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        ok = p.wait(5) == 0
    except subprocess.TimeoutExpired:                 # (some file managers stay in the foreground)
        ok = True
    except OSError:
        ok = False
    if not ok:
        raise HTTPException(502, f"This computer did not open the folder. You find it here: {folder}")
    return {}


@router.get("/community/alive", include_in_schema=False)
def alive():
    return {"alive": _alive}


# ---- the app's own, with something added

@router.get("/", include_in_schema=False)
def index():
    from bizbuilder import app
    r = app.index()
    page = r.body.decode("utf-8")
    at = page.find("</head>")
    if at < 0:
        raise RuntimeError("the app's page has no head to add to")
    page = page[:at] + TAGS + page[at:]
    page = APP_ICON.sub(f'<link rel="icon" href="data:image/svg+xml,{quote(ICON)}">', page, count=1)
    headers = {k: v for k, v in r.headers.items() if k not in ("content-length", "content-type")}
    return HTMLResponse(page, status_code=r.status_code, headers=headers)


@router.post("/api/login")
def login(body: dict = Body(...)):
    try:
        return signin.paste(body)
    except signin.LoginFailed as e:
        raise HTTPException(e.status, e.words) from None


@router.post("/api/logout")
def logout(body: dict | None = Body(None)):
    try:
        return signin.logout(stop_robots=(body or {}).get("stop_robots") is True)
    except signin.StillWorking as e:
        return JSONResponse({"detail": str(e), "hyperc_runs": e.n}, 409)


@router.post("/api/skip")
def skip():
    from bizbuilder import app
    out = app.skip()
    seeds.remember(ended=None)                        # (the member read why, and goes on without an account)
    signin.cancel()
    return out


NO_DEEPSEEK_KEY = ("There is no DeepSeek key on this computer, so robots would have no model. Add DeepSeek with your key on the "
                   "Models page.")
DEEPSEEK_IN_USE = ("Robots use this key now. First choose the models on the Models page (Use this page's models), then remove "
                   "the key.")


@router.post("/api/settings")
def settings(request: Request, body: dict = Body(...)):
    from bizbuilder import account, app
    if body.get("llm_provider") == "byok" and not account.byok_key():
        raise HTTPException(409, NO_DEEPSEEK_KEY)
    return app.post_settings(body, request)


@router.post("/api/settings/byok")
def deepseek_key(request: Request, body: dict = Body(...)):
    from bizbuilder import account, app, db
    if not str(body.get("key") or "").strip() and seams._hyperc_key() and account.byok_key() \
            and db.get_setting("llm_provider", "hub") == "byok":
        raise HTTPException(409, DEEPSEEK_IN_USE)
    return app.set_byok(body, request)


class Web(StaticFiles):
    """The additions' files. They change with a new version only, but then the browser must not keep the old ones."""

    async def check_config(self):
        if WEB.is_dir():                              # (without the folder: 404 for its files, not an error 500)
            await super().check_config()

    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "no-cache"
        return r


async def _no_room(request, e: Exception):
    """A full disk, in words: the member can end it. Anything else stays the fault that it is."""
    if getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT) or "disk is full" in str(e):
        return JSONResponse({"detail": "Your disk is full, so this was not saved. Free some space, then try again."}, 507)
    raise e


def install(app, nonce: str = "") -> None:
    """Put all of it in front of the app's routes, and this user's own connections in front of everything."""
    global _alive
    from .models.api import router as models_router   # (a missing part of the package fails the start, loudly)
    _alive = nonce
    before = len(app.router.routes)
    app.include_router(models_router)
    app.include_router(router)
    for part in (engine, chatgpt, agents_own, unjailed, share):
        app.include_router(part.router)
    added = app.router.routes[before:]
    app.router.routes[before:] = []
    app.router.routes[0:0] = [Mount("/community/web", Web(directory=WEB, check_dir=False)), *added]
    unjailed.install(app)
    app.add_middleware(peers.Mine)
    for kind in (OSError, sqlite3.OperationalError):
        app.add_exception_handler(kind, _no_room)
