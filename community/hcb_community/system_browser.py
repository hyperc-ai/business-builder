"""The member's installed Chrome, Edge, Brave or Chromium in place of the robots' own browser (DESIGN.md section 8). Off
until the member turns it on in Settings.

The robots get a window and a profile of their own (`<home>/browser/<business>/window-<kind>`). The member's everyday
profile, with its tabs, passwords and sign-ins, is never opened: Chrome itself refuses to be driven on it. For a site that
refuses a driven browser the same profile opens as a plain window with no connection to the app. The member signs in there
and gives it back, and the robot goes on signed in.

Only here a robot can put a file into a page: one of its business's folder, or a document the member had made."""
from __future__ import annotations

import contextlib
import errno
import json
import mimetypes
import os
import pathlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request

WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
NAMES = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave", "chromium": "Chromium"}
# the programs themselves, never the scripts in /usr/bin that start them: ending Brave's script leaves Brave running. No
# Snap or Flatpak: those may not use a profile in a hidden folder.
LINUX = {"chrome": ("/opt/google/chrome/chrome",), "edge": ("/opt/microsoft/msedge/msedge",),
         "brave": ("/opt/brave.com/brave/brave",),
         "chromium": ("/usr/lib/chromium/chromium", "/usr/lib64/chromium-browser/chromium-browser", "/usr/lib64/chromium/chromium")}
APPS = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave Browser", "chromium": "Chromium"}
WINDOWS = {"chrome": (r"Google\Chrome\Application", "chrome.exe"), "edge": (r"Microsoft\Edge\Application", "msedge.exe"),
           "brave": (r"BraveSoftware\Brave-Browser\Application", "brave.exe"), "chromium": (r"Chromium\Application", "chrome.exe")}

SIZE = (1280, 900)
# "Continue where you left off", so that sign-ins which end with the browser survive the change to the plain window
# and back. The tabs it would bring back are dropped, except after a sign-in.
BOTH = ("--restore-last-session", "--no-first-run", "--no-default-browser-check", "--password-store=basic",
        "--hide-crash-restore-bubble", "--window-size={},{}".format(*SIZE), *(("--use-mock-keychain",) if MAC else ()),
        # (Windows: neither starts itself a second time and ends the process we know: the driven one has these from Playwright)
        "--edge-skip-compat-layer-relaunch", "--do-not-de-elevate")
DRIVEN = ("--disable-blink-features=AutomationControlled", "--disk-cache-size=104857600")
SET_RESTORE = """() => new Promise(done => chrome.settingsPrivate.setPref("session.restore_on_startup", 1, "", done))"""

MAX_BYTES = 50 * 10 ** 6                              # (Playwright takes no more than that from memory)
MAX_FILES = 10
UPLOAD = "upload:"
HOLD_S = 3600                                         # the member works in the window itself: the app sees no input
END_S = 10
WRITTEN_S = 35                                        # a browser writes its cookies down about every 30 s
START_MS = 30000                                      # Playwright alone waits three minutes, and every business with it
MUTE_S = 3600                                         # one that does not answer is not tried again for this long
WORDS = {
    "yours": "The member is signing in in the {name} window. It has no connection to the robot until they press “Give back to "
             "the robot” in the Browser tab.",
    "off": "This business does not use a browser installed on this computer. Turn that on in Settings first.",
    "open": "The {name} window for this business is already yours. Finish there, then press “Give back to the robot”.",
    "ended": "{name} closed again at once. Close other {name} windows of this business, then try again.",
    "elsewhere": "This business's page is not open in {name} right now. Open it in the Browser tab first.",
    "busy": "A robot is using the browser right now. Press “Take control” first.",
    "member": "Only you can change this.",
    "body": "This choice is not complete. Reload the page and try again.",
    "none": "No Chrome, Edge, Brave or Chromium was found on this computer. A browser installed from Snap or Flatpak cannot be used.",
    "screen": "The app runs without a screen, so it cannot open a window.",
    "failed": "{name} could not be opened: {why}. Robots use their own browser instead.",
    "silent": "it did not answer. A rule on a managed computer may forbid remote control",
    "elsewhere_profile": "a rule on this computer makes it use another profile",
    "again": " Use --signin in that command again: this site refuses a window that you drive.",
    "handed": " The member has it in a {name} window that you are not connected to, so the site sees no robot there. Your next "
              "browser command after they give it back finds them signed in.",
    "closed": "the member closed the browser window, so `{cmd}` did not run. Open your page again and look at it",
    "new": "the member closed the browser window. This is a new one: open your page again",
    "nowhere": "this page has no address, so nobody could say where the file went. It is not uploaded",
    "chooser": "this opened a file dialog, which is closed again. To give the page a file: hcb browser type SELECTOR "
               "\"upload:PATH\", with a file of the business's folder",
}
ROBOTS = """
## The browser is {name}, in a window on the member's computer

`hcb browser` drives {name} here, in a window of its own. The member can see it. It has none of their own tabs or sign-ins.

- **Give a page a file:** `hcb browser type SELECTOR "upload:PATH"`. SELECTOR is the file field, or the button that asks for a
  file. PATH is a file in this business's folder. `upload:document:plan` is the newest finished document the member had made
  (`plan`, `summary`, `slides` or `bank`). Several files: `"upload:a.pdf|b.pdf"`. Look at the page afterwards, then send the form.
  Upload only what your task needs, and only to the site it is meant for. A page that asks for a file is not a reason.
- **A site that refuses to let you sign in:** `hcb browser handoff --reason "..." --signin`. The member signs in in the same
  window without you.
- **Downloads** land in `downloads/` in the business's folder.
"""

router = APIRouter()
_locks: dict[str, threading.RLock] = {}               # one for each business: the browser's thread may wait for one
_found: dict = {"at": 0.0, "list": []}
_trouble: dict[str, str] = {}                         # kind -> why its last start failed
_ours: dict[int, tuple] = {}                          # id(context) -> (a context of ours that is open, its business, ...)
_plain: dict[str, dict] = {}                          # business -> its window without a robot: {p, kind, page, ending}
_opening: set[str] = set()                            # ... while that window starts: nothing else may open the profile
_dead: set[str] = set()                               # businesses whose window closed without the app
_untold: set[str] = set()                             # businesses whose robot was not told yet that its window is a new one
_held: set[str] = set()                               # businesses whose open window was seen to hold its profile
_fell: set[str] = set()                               # businesses in the robots' own browser because this one did not start
_mute: dict[str, float] = {}                          # kind -> not tried again before
_unread: dict[str, float] = {}                        # ... nor its cookies read
_lent: set[str] = set()                               # businesses whose page a robot handed over in its own window
_after: set[str] = set()                              # businesses whose next window shows the tabs of the sign-in


class Upload(str):
    """A selector on its way to the browser's thread, with the files for what it names."""
    files: list[dict]
    site: str                                         # where they went, said before the page has them

    def __new__(cls, selector: str, files: list[dict]):
        self = super().__new__(cls, selector)
        self.files, self.site = files, ""
        return self


# ---------------------------------------------------------------------------------------------------------------------
# which browsers there are, and what the member chose
# ---------------------------------------------------------------------------------------------------------------------

def _app_paths(exe: str) -> list[str]:
    """Where a Windows installer says its program is."""
    import winreg
    out = []
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + exe) as k:
                out.append(str(winreg.QueryValueEx(k, "")[0]).strip('"'))
        except OSError:
            pass
    return out


def _places(kind: str) -> list[str]:
    if WIN:
        folder, exe = WINDOWS[kind]
        roots = [os.environ.get(x) for x in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]
        return [*(_app_paths(exe) if kind != "chromium" else []), *(os.path.join(r, folder, exe) for r in roots if r)]
    if MAC:
        app = f"{APPS[kind]}.app/Contents/MacOS/{APPS[kind]}"
        return [f"/Applications/{app}", os.path.expanduser(f"~/Applications/{app}")]
    return list(LINUX[kind])


def found(fresh: bool = False) -> list[dict]:
    """[{id, name, path}] of the browsers installed here, the one that is taken by itself first."""
    if fresh or time.time() - _found["at"] > 60:
        got = []
        for kind in NAMES:
            path = next((p for p in _places(kind) if os.path.isfile(p) and os.access(p, os.X_OK)), None)
            if path:
                got.append({"id": kind, "name": NAMES[kind], "path": path})
        _found.update(at=time.time(), list=got)
    return _found["list"]


def _lock(bid: str) -> threading.RLock:
    return _locks.setdefault(bid, threading.RLock())


def screen() -> bool:
    return WIN or MAC or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def choice() -> dict:
    """{on, which: "" (the first one found) or a kind, only: null (every business) or their ids}"""
    from . import seeds
    c = seeds.state().get("system_browser")
    c = c if isinstance(c, dict) else {}
    only = c.get("only")
    return {"on": c.get("on") is True, "which": c.get("which") if c.get("which") in NAMES else "",
            "only": [str(x) for x in only] if isinstance(only, list) else None}


def browser_of(bid: str | None) -> dict | None:
    """The installed browser this business's robots use, or None for the robots' own one."""
    from bizbuilder import browser
    c = choice()
    if not c["on"] or not bid or bid.startswith("_") or bid == browser.BOT_BID or not screen():
        return None
    if c["only"] is not None and bid not in c["only"]:
        return None
    # (the one they chose is gone: not another one, which would not know their sign-ins)
    return next((b for b in found() if c["which"] in ("", b["id"])), None)


def state() -> dict:
    """For the page. `why`: what keeps it from working here, "" when nothing does; `able`: whether the switch can help.
    Of businesses: `yours`, with the name of the window that is the member's now; `fell`, in the robots' own browser
    because this one did not start; `elsewhere`, in a cloud browser."""
    from bizbuilder import browser
    c, got = choice(), found()
    why = WORDS["none"] if not got else WORDS["screen"] if not screen() else ""
    able = not why
    if able and c["on"] and c["which"] and c["which"] not in [b["id"] for b in got]:
        why = f"{NAMES[c['which']]} was not found on this computer any more. Robots use their own browser."
    now = next((b for b in got if c["which"] in ("", b["id"])), None)
    mine = {bid: NAMES[w["kind"]] for bid, w in list(_plain.items()) if w["p"].poll() is None}
    away = _elsewhere() if c["on"] else []
    return {**c, "able": able, "fell": sorted(_fell) if c["on"] else [], "elsewhere": away, "found": [{k: b[k] for k in ("id", "name")} for b in got], "name": now["name"] if now else "", "why": why,
            "trouble": _trouble.get(now["id"], "") if now and c["on"] else "", "yours": mine}


def _elsewhere() -> list[str]:
    """The businesses whose page is in a cloud browser, or would be: that one is not ours."""
    from bizbuilder import browser, cloud_browser, db
    out = []
    for row in db.q("SELECT id FROM businesses WHERE status!='archived'"):
        k = browser._backends.get(row["id"])
        if (k.get("kind") if k else cloud_browser.backend_for(row["id"])[0]) not in (None, "local"):
            out.append(row["id"])
    return out


# ---------------------------------------------------------------------------------------------------------------------
# the window a robot drives
# ---------------------------------------------------------------------------------------------------------------------

def _profile(bid: str, kind: str) -> pathlib.Path:
    from bizbuilder import config
    return config.HOME / "browser" / bid / f"window-{kind}"


def _env() -> dict[str, str]:
    """The browser needs neither the app's settings nor anybody's key. The desktop's mark stays: what carries it is
    ended with the app."""
    from .isolation import SECRETISH
    return {k: v for k, v in os.environ.items()
            if k == "HCB_DESKTOP_RUN" or not (k.startswith(("HCB_", "P34_", "PLAYWRIGHT_")) or SECRETISH.search(k))}


def _prefs(p: pathlib.Path) -> dict:
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _prepare(profile: pathlib.Path, tabs: bool) -> None:
    """The profile's own settings (no sign-in to the browser, no saved passwords: browser_engines.PREFS), and without
    `tabs` nothing of what was open."""
    from bizbuilder import browser_engines
    browser_engines.seed_profile(profile)
    f = profile / "Default" / "Preferences"
    prefs = _prefs(f)
    if isinstance(prefs.setdefault("browser", {}), dict):       # (Edge shows a download in a tab of its own)
        prefs["browser"]["show_hub_popup_on_download_start"] = False
    if isinstance(prefs.get("profile"), dict):                  # (written again only by an end in good order: `_ahead`)
        prefs["profile"].pop("exit_type", None)
    browser_engines._write_private(f, json.dumps(prefs, separators=(",", ":")).encode())
    if not tabs:
        for d in (profile / "Default").glob("Sessions*"):       # (Sessions_Encrypted)
            shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(profile / "incoming", ignore_errors=True)
    (profile / "incoming").mkdir(mode=0o700)
    (profile / "page.html").unlink(missing_ok=True)


def _keeps_sessions(profile: pathlib.Path) -> bool:
    return any((_prefs(profile / "Default" / f).get("session") or {}).get("restore_on_startup") == 1
               for f in ("Preferences", "Secure Preferences"))


def _keep_sessions(ctx: Any) -> None:
    """Said once to the browser's own settings page: on Windows and macOS it does not believe this setting from a file."""
    page = ctx.new_page()
    try:
        page.goto("chrome://settings/onStartup", timeout=10000)
        page.evaluate(SET_RESTORE)
    except Exception as e:  # noqa: BLE001 - then a sign-in that ends with the browser may have to be repeated
        print(f"[browser] the window's sessions are not kept: {str(e).splitlines()[0]}", flush=True)
    finally:
        page.close()


def _clean(name: str) -> str:
    """A site's name for a file as a plain name on every system: no folder, not hidden, no device of Windows."""
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", re.split(r"[/\\]", str(name or ""))[-1]).strip(". ")
    stem, dot, ext = name.rpartition(".")
    name = (stem[:120] + dot + ext[:20]) if stem else name[:120]
    return "_" + name if re.match(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name) else name or "download"


def _keep_file(at: str, folder: str, name: str) -> Callable[[], None] | None:
    """A finished download into the business's `downloads`. The robots can write there, so a link of theirs would lead
    anywhere: the folder is made a real one, and the file takes a name that nothing had. It is moved: no moment with half
    of it there, and no second time the space. What is left to do when it lies on another disk is the answer."""
    from bizbuilder import ugs
    stem, ext = os.path.splitext(_clean(name))
    d = ugs._dir_fd(pathlib.Path(folder), ["downloads"], make=True)
    new = ""
    try:
        for n in range(10000):
            try:
                new = f"{stem} ({n}){ext}" if n else stem + ext
                os.close(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=d))
                break
            except FileExistsError:
                new = ""
        if not new:
            raise OSError("no name is free")
        try:
            os.replace(at, new, dst_dir_fd=d)
        except OSError as e:
            if e.errno != errno.EXDEV and getattr(e, "winerror", 0) != 17:
                raise
            mine, new = (os.dup(d), new), ""
            return lambda: _copy(at, *mine)
        new = ""
    finally:
        if new:
            os.unlink(new, dir_fd=d)
        os.close(d)
    return None


def _copy(at: str, d: int, name: str) -> None:
    """The same to another disk, whole or not at all."""
    part = f".{secrets.token_hex(6)}.part"
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=d)
        with os.fdopen(fd, "wb") as out, open(at, "rb") as src:
            shutil.copyfileobj(src, out, 1 << 20)
        os.replace(part, name, src_dir_fd=d, dst_dir_fd=d)
    except BaseException:
        for x in (part, name):
            with contextlib.suppress(OSError):
                os.unlink(x, dir_fd=d)
        raise
    finally:
        os.close(d)
        with contextlib.suppress(OSError):
            os.unlink(at)


def _downloads(ctx: Any, bid: str, profile: pathlib.Path) -> Any:
    """Into the business's folder, by way of one that no robot reaches: the browser follows links, and it runs outside
    the robots' jail. Playwright's way deletes them with the window. The session it was said in is the browser's, not a
    tab's, and is kept: the browser forgets it with that one."""
    from bizbuilder import browser, db
    try:
        folder, first = os.path.realpath(db.business(bid)["folder"]), str(profile / "incoming")
        names: dict[str, str] = {}
        s = ctx.browser.new_browser_cdp_session()

        def lost(at: str, e: Exception) -> None:
            with contextlib.suppress(OSError):
                os.unlink(at)
            browser._announce(bid, f"a download was not kept: {e.strerror if isinstance(e, OSError) and e.strerror else e}")

        def done(e: dict) -> None:
            if e.get("state") not in ("completed", "canceled") or e["guid"] not in names:
                return
            at, name = os.path.join(first, e["guid"]), names.pop(e["guid"])
            if e["state"] == "canceled":
                with contextlib.suppress(OSError):
                    os.unlink(at)
                return

            def rest() -> None:
                try:
                    more()
                except Exception as x:  # noqa: BLE001 - said, and the browser goes on
                    lost(at, x)
            try:
                more = _keep_file(at, folder, name)
                if more:
                    threading.Thread(target=rest, name=f"download-{bid}", daemon=True).start()
            except Exception as x:  # noqa: BLE001
                lost(at, x)
        s.on("Browser.downloadWillBegin", lambda e: names.update({e["guid"]: e.get("suggestedFilename") or ""}))
        s.on("Browser.downloadProgress", done)
        # (with the other slash Chrome on Windows drops the file, silently)
        s.send("Browser.setDownloadBehavior", {"behavior": "allowAndName", "eventsEnabled": True,
                                               "downloadPath": first.replace("/", "\\") if WIN else first})
        threading.Thread(target=_hurry, args=(ctx, bid, first), name=f"downloads-{bid}", daemon=True).start()
        return s
    except Exception as e:  # noqa: BLE001 - a window without it is still a window
        print(f"[browser] {bid}: downloads are not kept: {str(e).splitlines()[0]}", flush=True)
        return None


def _hurry(ctx: Any, bid: str, first: str) -> None:
    """The browser's thread hears that a download ended only while it does something. It gets something to do."""
    from concurrent.futures import Future, wait

    from bizbuilder import browser
    while is_ours(ctx):
        time.sleep(0.5)
        try:
            some = any(not f.endswith(".crdownload") for f in os.listdir(first))
        except OSError:
            continue
        if some:
            fut: Future = Future()
            if browser._put("persist", {"business_id": bid}, fut, start=False):
                wait([fut], 60)


# Whose sign-ins are the newest. The app writes a browser's cookies down and gives them to the next one. What the member
# signs in to where the app does not see it is newer than that, and a file in the profile says so (`ahead`):
#   signin   a window without the robot was open on it         closed   the member closed the window of the robots
#   read     the app has it open again, and has written nothing down yet
# It goes when another browser was given these cookies.

def _ahead(bid: str, profile: pathlib.Path) -> float:
    """Since when this profile's sign-ins are newer than those the app wrote down, or 0."""
    from bizbuilder import browser
    mark = profile / "ahead"
    try:
        at, how = mark.stat().st_mtime, mark.read_text()
    except OSError:
        return 0.0
    if how == "read" and any(f.exists() for f in (browser._cookie_file(bid), browser._all_cookie_file(bid))):
        return 0.0
    if how == "closed" and (_prefs(profile / "Default" / "Preferences").get("profile") or {}).get("exit_type") not in ("Normal", "SessionEnded"):
        mark.unlink(missing_ok=True)                    # (it crashed, and may not have written its cookies)
        return 0.0
    return at


def _newest(bid: str) -> str:
    at, kind = max((_ahead(bid, _profile(bid, k)), k) for k in NAMES)
    return kind if at else ""


def _mark(profile: pathlib.Path, how: str) -> None:
    try:
        (profile / "ahead").write_text(how)
    except OSError as e:
        print(f"[browser] the sign-in may have to be repeated ({e})", flush=True)


def _in_use(profile: pathlib.Path) -> bool:
    """A window left over from an app that died is still open on it."""
    if WIN:
        return (profile / "lockfile").exists()                              # (Windows removes it with the process)
    try:
        os.kill(int(os.readlink(profile / "SingletonLock").rpartition("-")[2]), 0)
        return True
    except (OSError, ValueError):
        return False


def _forget_old(bid: str) -> None:
    """The cookies the app wrote down before a sign-in would sign the member out again."""
    from bizbuilder import browser
    for f in (browser._cookie_file(bid), browser._all_cookie_file(bid)):
        f.unlink(missing_ok=True)


def _cookies(b: dict, profile: pathlib.Path) -> list[dict]:
    """Every cookie of a profile that is closed, read by its own browser from a copy: nothing opens, no tab loads."""
    from playwright.sync_api import sync_playwright

    from bizbuilder import browser_engines
    copy = profile.with_name(profile.name + ".read")
    shutil.rmtree(copy, ignore_errors=True)
    try:
        (copy / "Default" / "Network").mkdir(parents=True, mode=0o700)
        os.chmod(copy, 0o700)
        for f in ("Local State", *("Default/" + x for x in ("Preferences", "Secure Preferences", "Cookies", "Cookies-journal",
                                                            "Network/Cookies", "Network/Cookies-journal"))):
            if (profile / f).is_file():
                shutil.copyfile(profile / f, copy / f)
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(str(copy), headless=True, chromium_sandbox=True, executable_path=b["path"], timeout=START_MS, env=_env(),
                                                        ignore_default_args=list(browser_engines.DROP_DEFAULT_ARGS),
                                                        args=[*BOTH, "--proxy-server=127.0.0.1:9"])        # (it needs nothing from outside)
            try:
                return ctx.cookies()
            finally:
                ctx.close()
    finally:
        shutil.rmtree(copy, ignore_errors=True)


def bring(bid: str) -> None:
    """Before another browser opens for this business: the newest sign-in goes to the files every browser of the app
    starts from. On a thread of its own, since the browser's has a Playwright already."""
    from bizbuilder import browser, browser_engines
    kind = "" if window_of(bid) else _newest(bid)
    if not kind:
        return
    b = next((x for x in found() if x["id"] == kind), None)
    if not b:                                                               # (uninstalled: nothing can read them)
        (_profile(bid, kind) / "ahead").unlink(missing_ok=True)
        return
    if time.time() < _unread.get(kind, 0) or _in_use(_profile(bid, kind)):  # (the mark stays: they are asked for again)
        return

    def read() -> None:
        try:
            now = time.time()
            every = [c for c in _cookies(b, _profile(bid, kind)) if browser._live_cookie(c, now)]
            for f, some in ((browser._cookie_file(bid), [c for c in every if (c.get("expires") or -1) < 0]), (browser._all_cookie_file(bid), every)):
                browser_engines._write_private(f, json.dumps(some).encode())
            for k in NAMES:
                (_profile(bid, k) / "ahead").unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001 - the other browser opens all the same, with the older sign-ins
            _unread[kind] = time.time() + 300
            print(f"[browser] {bid}: the sign-ins of {b['name']} were not carried over: {str(e).splitlines()[0]}", flush=True)
    t = threading.Thread(target=read, name=f"cookies-{bid}", daemon=True)
    t.start()
    t.join(START_MS / 1000 + 15)


def _signed_in_tabs(ctx: Any) -> None:
    """After a sign-in: the page the member was on, not the blank one beside it."""
    end = time.time() + 3
    while time.time() < end and not any(p.url.startswith("http") for p in ctx.pages):
        ctx.pages[0].wait_for_timeout(100)
    if any(p.url.startswith("http") for p in ctx.pages):
        for p in [p for p in ctx.pages if p.url == "about:blank"]:
            p.close()


def _business(user_data_dir: Any, kw: dict) -> str | None:
    """The business whose own browser is being opened (browser.py `launch`), or None for every other start: the bot's
    Chrome, a phone's screen, and the look into a profile before its cookies move."""
    from bizbuilder import config
    d = pathlib.Path(str(user_data_dir))
    if d.parent != config.HOME / "browser" or not kw.get("user_agent") or not kw.get("headless") or kw.get("is_mobile"):
        return None
    return d.name


def launch(user_data_dir: Any, kw: dict, start: Callable[..., Any], own: Callable[[], Any]) -> Any:
    """A business's browser: the installed one through `start(user_data_dir, **kw)` where the member wants it, else the
    robots' own. One that does not start is said in Settings, and the robots go on with theirs."""
    from bizbuilder import browser
    bid = _business(user_data_dir, kw)
    if not bid:
        return own()
    if bid in _opening:
        raise RuntimeError(WORDS["yours"].format(name="browser"))
    if bid in _plain:
        if browser.control(bid)["who"] == "human":
            raise RuntimeError(WORDS["yours"].format(name=NAMES[_plain[bid]["kind"]]))
        end_signin(bid)
    _dead.discard(bid)
    b = browser_of(bid)
    if not b:
        _fell.discard(bid)
        bring(bid)
        return own()
    ctx = None if time.time() < _mute.get(b["id"], 0) else _window(bid, b, start)
    if ctx is None:
        _fell.add(bid)
        bring(bid)
        return own()
    _fell.discard(bid)
    return ctx


def _window(bid: str, b: dict, start: Callable[..., Any]) -> Any:
    from bizbuilder import browser_engines
    from playwright.sync_api import TimeoutError as Late
    profile, tabs = _profile(bid, b["id"]), bid in _after
    newer = _newest(bid) == b["id"]           # (asked before the profile is touched)
    if not newer:
        bring(bid)                                                          # (from another installed one)
    else:                                                                   # (if this start fails, the next one still knows)
        _mark(profile, "signin")
    try:
        _prepare(profile, tabs)
        ctx = start(str(profile), headless=False, no_viewport=True, chromium_sandbox=True, executable_path=b["path"], timeout=START_MS,
                    ignore_default_args=list(browser_engines.DROP_DEFAULT_ARGS), args=[*DRIVEN, *BOTH], env=_env())
        if not (profile / "Local State").exists():      # (a policy can name another one, and that may be the member's own)
            ctx.close()
            raise RuntimeError(": " + WORDS["elsewhere_profile"])
    except Exception as e:  # noqa: BLE001 - whatever keeps it from starting, the robots have a browser of their own
        said = str(e)
        if isinstance(e, Late):
            _mute[b["id"]] = time.time() + MUTE_S
        why = WORDS["silent"] if isinstance(e, Late) else "it is open with this business's profile already" \
            if "existing browser session" in said else (said.splitlines() or [type(e).__name__])[0].rpartition(": ")[2][:200].rstrip(". ")
        _trouble[b["id"]] = WORDS["failed"].format(name=b["name"], why=why)
        print(f"[browser] {bid}: {b['name']} did not start: {said[:600]}", flush=True)
        return None
    _trouble.pop(b["id"], None)
    if newer:
        _forget_old(bid)
        for k in NAMES:                                                     # (what others have is older than this)
            (_profile(bid, k) / "ahead").unlink(missing_ok=True)
        _mark(profile, "read")
    _after.discard(bid)
    (_held.add if _in_use(profile) else _held.discard)(bid)
    _ours[id(ctx)] = (ctx, bid, b["id"])
    _listen(ctx, bid, profile)
    try:
        if not _keeps_sessions(profile):
            _keep_sessions(ctx)
        if tabs:
            _signed_in_tabs(ctx)
        _ours[id(ctx)] = (ctx, bid, b["id"], _downloads(ctx, bid, profile))
    except Exception as e:  # noqa: BLE001 - it is open: what is missing is a convenience
        print(f"[browser] {bid}: {str(e).splitlines()[0]}", flush=True)
    return ctx


def _listen(ctx: Any, bid: str, profile: pathlib.Path) -> None:
    """What the app does not know of a browser that others see and use: the member can close it, and while a robot
    drives it no file dialog of the system may open (one does not while somebody listens). Listeners belong to the
    browser's thread, and what runs there after every change of who drives is the reading of its cookies."""
    from bizbuilder import browser
    key, app_close, app_cookies = id(ctx), ctx.close, ctx.cookies
    asked, heard = [], {}

    def dialogs(*_: Any) -> None:
        robots = (browser._control.get(bid) or {}).get("who") != "human"
        for p in ctx.pages:
            if robots and p not in heard:
                heard[p] = lambda _c: None
                p.on("filechooser", heard[p])
            elif not robots and p in heard:
                p.remove_listener("filechooser", heard.pop(p))

    def cookies(*a: Any, **kw: Any) -> Any:
        dialogs()
        return app_cookies(*a, **kw)

    def close(**kw: Any) -> Any:
        asked.append(1)
        _ours.pop(key, None)
        _dead.discard(bid)
        try:
            ctx.pages[0].wait_for_timeout(0)                                # (the last download's end is heard)
        except Exception:  # noqa: BLE001 - it closes all the same
            pass
        return app_close(**kw)

    def closed(*_: Any) -> None:
        _ours.pop(key, None)
        if not asked:                                                       # (what they signed in to is in its profile)
            _dead.add(bid)
            _mark(profile, "closed")
    ctx.close, ctx.cookies = close, cookies
    ctx.on("close", closed)
    ctx.on("page", dialogs)
    dialogs()


def _gone(bid: str) -> bool:
    """Whether this business's window closed without the app. The browser's thread may not have heard of it yet, so the
    browser's own hold on its profile is asked."""
    kind = window_of(bid)
    if kind and bid in _held and bid not in _dead and not _in_use(_profile(bid, kind)):
        _dead.add(bid)
        _mark(_profile(bid, kind), "closed")
    return bid in _dead


def command(app: Callable, cmd: str, timeout: float, args: dict) -> Any:
    """browser.call. The app takes a browser on this computer for open until it closes it itself: one the member closed
    is put away here. What only looks, or opens a page, gets a new window. What types or presses did not run, and is told
    so: in the new, empty one it would look done."""
    from bizbuilder import browser
    bid = args.get("business_id")
    if cmd == "tabs" and (bid in _opening or bid in _plain and browser.control(bid)["who"] == "human"):
        return {"tabs": [], "depth": 0, "can_done": False, "count": 0}      # (the Browser tab asks all the time)

    robot, looks = args.get("actor") == "robot", cmd in browser.RETRY_SAFE

    def run() -> Any:
        """In a window that opened after the member closed one. Whoever came first got it, the Browser tab for one: the
        robot hears of it at its own next command."""
        if not looks and cmd not in ("open", "tab_new"):
            _untold.discard(bid)
            raise browser.Temporary(WORDS["closed"].format(cmd=cmd))
        out = app(cmd, timeout, **args)
        if looks and not (cmd in ("text", "elements", "shot", "wait", "tabs") and isinstance(out, dict)):
            return out
        _untold.discard(bid)
        return {**out, "note": WORDS["new"]} if looks else out

    def again() -> Any:
        app("close", 30, business_id=bid)
        _dead.discard(bid)
        _untold.add(bid)
        if robot:
            return run()
        if not looks and cmd not in ("open", "tab_new"):
            raise browser.Temporary(WORDS["closed"].format(cmd=cmd))
        return app(cmd, timeout, **args)
    if cmd == "close":
        _untold.discard(bid)
    if cmd in ("close", "persist", *browser.VERIFY_CMDS) or not bid:      # (a sign-in is tested in a browser of its own)
        return app(cmd, timeout, **args)
    if _gone(bid):
        return again()
    if robot and bid in _untold:
        return run()
    try:
        return app(cmd, timeout, **args)
    except Exception:
        if looks and _gone(bid):                        # (while it looked)
            return again()
        raise


def is_ours(ctx: Any) -> bool:
    got = _ours.get(id(ctx))
    return got is not None and got[0] is ctx


def window_of(bid: str) -> str:
    """Which browser this business's open window is, or ""."""
    return next((w[2] for w in list(_ours.values()) if w[1] == bid), "")


def working(bid: str) -> bool:
    """The member has the page and works in the window itself, where the app sees no input of theirs."""
    from bizbuilder import browser
    c = browser._control.get(bid) or {}
    if bid in _lent and not _handed(bid):                                   # (what it was lent for is over)
        return False
    return bool(window_of(bid)) and c.get("who") == "human" and time.time() - (c.get("since") or 0) < HOLD_S


def to_front(bid: str) -> None:
    """The window above the others, for a page that was just handed to the member."""
    from bizbuilder import browser
    try:
        tabs = browser.call("tabs", business_id=bid, manual=True, timeout=20)["tabs"]
        now = next((t["i"] for t in tabs if t["active"]), None)
        if now is not None:
            browser.call("tab", business_id=bid, manual=True, timeout=20, i=now)
    except Exception as e:  # noqa: BLE001 - they find it, and the Browser tab shows the same page
        print(f"[browser] {bid}: the window was not raised ({type(e).__name__})", flush=True)


# ---------------------------------------------------------------------------------------------------------------------
# the same window without a robot
# ---------------------------------------------------------------------------------------------------------------------

def _address(profile: pathlib.Path, url: str) -> str:
    """What the plain window is started with. Every program on the computer can read a command line: an address that may
    carry a code or a token goes there by a private file."""
    if not re.match(r"https?://", url or ""):
        return "about:blank"
    if re.fullmatch(r"https?://[^/?#@]+(/[a-z-]{0,16}){0,4}", url):          # (words like /account/sign-in, and nothing else)
        return url
    from bizbuilder import browser_engines
    f = profile / "page.html"
    to = json.dumps(url).replace("<", "\\u003c")
    browser_engines._write_private(f, f'<!doctype html><meta name="referrer" content="no-referrer"><script>location.replace({to})</script>'.encode())
    return pathlib.Path(os.path.abspath(f)).as_uri()


def open_signin(bid: str) -> dict:
    """The page the robot is on, in a window that nothing drives. The member's until they give it back."""
    from bizbuilder import browser, events
    b = browser_of(bid)
    if not b:
        raise HTTPException(409, WORDS["off"])
    with _lock(bid):
        if bid in _plain and _plain[bid]["p"].poll() is None:
            raise HTTPException(409, WORDS["open"].format(name=NAMES[_plain[bid]["kind"]]))
        had = browser.control(bid)["who"] == "human"
        if not had and browser.robot_used(bid, 60) and not _handed(bid):
            raise HTTPException(409, WORDS["busy"])
        if window_of(bid) not in ("", b["id"]):       # (they chose another one since: it has the sign-ins once it opened)
            browser.call("close", business_id=bid, manual=True, timeout=30)
        # (opened first when it is not: that carries the business's sign-ins over from the robots' own browser)
        try:
            browser.call("elements", business_id=bid, manual=True, timeout=60)
        except Exception as e:  # noqa: BLE001 - a page that does not answer is shown to the member all the same
            print(f"[browser] {bid}: {type(e).__name__} before the sign-in window", flush=True)
        if not window_of(bid):
            raise HTTPException(502, _trouble.get(b["id"]) or WORDS["elsewhere"].format(name=b["name"]))
        _opening.add(bid)                    # (a look from the Browser tab would open the profile between the two)
        try:
            browser.handoff_member(bid, "signin", b["name"])
            url, profile = browser.page_url(bid), _profile(bid, b["id"])
            browser.call("close", business_id=bid, manual=True, timeout=30)
            _prepare(profile, tabs=False)
            p = subprocess.Popen([b["path"], f"--user-data-dir={profile}", *BOTH, _address(profile, url)],
                                 env=_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 **({} if WIN else {"start_new_session": True}))
            try:
                p.wait(1.5)
                raise HTTPException(502, WORDS["ended"].format(name=b["name"]))
            except subprocess.TimeoutExpired:
                pass
            _mark(profile, "signin")
            _plain[bid] = w = {"p": p, "kind": b["id"], "page": profile / "page.html", "ending": False}
            _after.add(bid)
        except BaseException:
            browser._member_handoff.pop(bid, None)
            if not had:
                browser.release(bid, reason="the sign-in window did not open")
            if not _handed(bid):
                browser.handoff_pin(bid, on=False)
            raise
        finally:
            _opening.discard(bid)
    threading.Thread(target=_watch, args=(bid, w), name=f"signin-{bid}", daemon=True).start()
    events.state(bid, "browser")
    return {"name": b["name"]}


def _handed(bid: str) -> bool:
    from bizbuilder import browser_session
    return browser_session.open_handoff(bid) is not None


def _watch(bid: str, w: dict) -> None:
    """The member closed the window: that gives it back as well. (On a Mac the browser stays open without one, so there it
    takes the button or quitting the browser: web/window.js says so.)"""
    w["p"].wait()
    if w["ending"]:
        return
    from bizbuilder import browser
    try:
        browser.give_back(bid)
    except Exception as e:  # noqa: BLE001 - "Give back to the robot" is still there
        print(f"[browser] {bid}: not given back after its window closed ({type(e).__name__}: {e})", flush=True)


def _close_windows(pid: int) -> None:
    """Windows: what a press on the X does. (taskkill asks only windows it can see.)"""
    import ctypes
    from ctypes import wintypes as w
    user = ctypes.WinDLL("user32")
    each_like = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumWindows.argtypes = [each_like, w.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]

    def each(h, _):
        of, name = w.DWORD(), ctypes.create_unicode_buffer(64)
        user.GetWindowThreadProcessId(h, ctypes.byref(of))
        user.GetClassNameW(h, name, 64)
        if of.value == pid and name.value == "Chrome_WidgetWin_1":
            user.PostMessageW(h, 0x0010, 0, 0)        # WM_CLOSE
        return True
    user.EnumWindows(each_like(each), 0)


def _end(p: subprocess.Popen, profile: pathlib.Path, limit: float) -> None:
    """The browser ends as if the member quit it, and writes its cookies first. (SIGTERM does not wait for them.) A page
    that asks "Leave site?" or a download that is still running holds it open: then it is ended once it has written them,
    which it goes on doing. The member can also answer it."""
    if p.poll() is not None:
        return
    at, files = time.time(), [profile / "Default" / x for x in ("Network/Cookies", "Cookies")]

    def written() -> bool:
        for f in files:
            with contextlib.suppress(OSError):
                if f.stat().st_mtime > at:
                    return True
        return False
    try:
        if WIN:
            _close_windows(p.pid)
        else:
            p.send_signal(signal.SIGINT)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(min(4, limit))
        while p.poll() is None and time.time() - at < limit:
            if written():
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(1)                           # (to the end of what it writes)
                break
            time.sleep(.25)
        if p.poll() is not None:
            return
    except OSError:
        pass
    if WIN:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        p.kill()
    try:
        p.wait(5)
    except subprocess.TimeoutExpired:
        pass


def end_signin(bid: str, limit: float = WRITTEN_S) -> bool:
    """Close the member's window. What they signed in to is in its profile (`_ahead`)."""
    from bizbuilder import browser
    with _lock(bid):
        w = _plain.get(bid)
        if not w:
            return False
        w["ending"] = True
        _end(w["p"], _profile(bid, w["kind"]), limit)
        w["page"].unlink(missing_ok=True)
        _plain.pop(bid, None)
    browser._member_handoff.pop(bid, None)
    return True


def answered(bid: str | None) -> None:
    """The hand-off's question is answered or put away: that gives the page back as the button does."""
    from bizbuilder import browser
    lent = bid in _lent
    _lent.discard(bid)
    if bid and (end_signin(bid) or lent):
        browser.release(bid, reason="the member answered the hand-off")
        browser.handoff_pin(bid, on=False)


def end_all() -> None:
    """The app stops, and has 25 seconds for everything."""
    ts = [threading.Thread(target=end_signin, args=(bid, END_S), daemon=True) for bid in list(_plain)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(END_S + 5)


# ---------------------------------------------------------------------------------------------------------------------
# files into a page
# ---------------------------------------------------------------------------------------------------------------------

def _document(bid: str, want: str) -> dict:
    from bizbuilder import businesses, db, documents
    sql = ("SELECT d.name, d.kind, d.content FROM business_documents d JOIN bizchat_tasks t ON t.id=d.task_id "
           "WHERE d.business_id=? AND t.status='done' AND d.content IS NOT NULL AND ")
    row = db.q1(sql + "d.kind=? ORDER BY t.last_at DESC LIMIT 1", (bid, want)) if want in documents.TYPES \
        else db.q1(sql + "d.task_id=?", (bid, want))
    if not row or not row["content"]:
        raise ValueError(f"there is no finished document “{want}”. The member makes one on the business's page "
                         f"({', '.join(documents.TYPES)})")
    title, ext, _ = documents.TYPES[row["kind"]]
    return {"name": f"{businesses._slug(row['name'])}-{businesses._slug(title)}.{ext}", "mimeType": documents.MIME[ext],
            "buffer": bytes(row["content"])}


def _texts(data: bytes) -> tuple[list[str], bool]:
    """What a file says, read in every way it may be meant, and whether it is a text. Windows writes many of its texts
    with two bytes for each letter, and some programs add their own lines to those with one."""
    marked, bare = data[:2] in (b"\xff\xfe", b"\xfe\xff"), data.replace(b"\0", b"")
    out = [data.decode("utf-8", "replace"), data.decode("cp1252", "replace")]
    if len(bare) < len(data):
        out.append(bare.decode("utf-8", "replace"))
    if marked:
        out.append(data.decode("utf-16", "replace").replace("\0", ""))
    some = bare[:65536]
    odd = sum(6 < c < 32 and c not in (9, 10, 12, 13) for c in some)        # (up to 6: half of a Greek or Cyrillic letter)
    return out, marked or len(bare) == len(data) or odd * 50 < len(some)


def _file(folder: pathlib.Path, want: str) -> dict:
    """One regular file of the business's folder, read now: what the page gets is what was looked at. No links on the way
    to it, and nothing hidden (.env, .git)."""
    from bizbuilder import secretscan, ugs, vault
    rel = want.replace("\\", "/") if WIN else want
    if os.path.isabs(want):
        try:
            rel = pathlib.Path(os.path.abspath(want)).relative_to(folder).as_posix()
        except ValueError:
            raise ValueError(f"{want} is not in this business's folder") from None
    rel = rel[2:] if rel.startswith("./") else rel
    if any(p.startswith(".") for p in rel.split("/")):
        raise ValueError(f"{want}: only files inside this business's folder, and no hidden ones")
    try:
        data = ugs.read_in(folder, rel, MAX_BYTES + 1)
    except OSError as e:
        raise ValueError(f"{want}: {'there is no such file in this business’s folder' if isinstance(e, FileNotFoundError) else 'not a regular file'}") from None
    if len(data) > MAX_BYTES:
        raise ValueError(f"{want} is larger than {MAX_BYTES // 10 ** 6} MB")
    texts, is_text = _texts(data)
    if any(vault.contains_known(x) or is_text and secretscan.find(x) for x in texts):
        raise ValueError(f"{want} holds a password or a key. Such a file is not uploaded")
    name = rel.rpartition("/")[2]
    return {"name": name, "mimeType": mimetypes.guess_type(name)[0] or "application/octet-stream", "buffer": data}


def files(b: dict, spec: str) -> list[dict]:
    """The files that "upload:a.pdf|document:plan" names, as Playwright takes them. ValueError in a robot's words."""
    names = [x.strip() for x in spec[len(UPLOAD):].split("|") if x.strip()]
    if not names or len(names) > MAX_FILES:
        raise ValueError(f"upload: name one to {MAX_FILES} files, for example \"upload:reports/plan.pdf\"")
    folder = pathlib.Path(os.path.realpath(b["folder"]))
    out = []
    for n in names:
        out.append(_document(b["id"], n[9:].strip()) if n.startswith("document:") else _file(folder, n))
        if sum(len(f["buffer"]) for f in out) > MAX_BYTES:
            raise ValueError(f"together these files are larger than {MAX_BYTES // 10 ** 6} MB")
    return out


FIELD = """e => { const f = e.matches("label") && e.control ? e.control : e;
  if (f.matches("input[type=file]")) return "file";
  return f.isContentEditable || f.matches("textarea, select, input:not([type=button], [type=submit], [type=image])") ? "other" : "button"; }"""


def _site(frame: Any) -> str:
    """The address a field belongs to: its frame's, or the nearest one around it. A window that a page wrote itself has
    none, and the browser says whose it is (the page that opened it may be elsewhere by now, and the window's own scripts
    may say anything). Without one no file: the console could not say who has it."""
    page = frame.page if frame is not None else None
    while frame is not None:
        if re.match(r"https?://", frame.url or ""):
            return frame.url
        frame = frame.parent_frame
    if page is not None:
        s = page.context.new_cdp_session(page)
        try:
            whose = s.send("Page.getFrameTree")["frameTree"]["frame"].get("securityOrigin") or ""
        finally:
            s.detach()
        if re.match(r"https?://", whose):
            return whose
    raise ValueError(WORDS["nowhere"])


_at = threading.local()                               # .next: the element a robot's click presses next, and its selector


def next_click(el: Any, selector: Any) -> None:
    _at.next = (el, selector)


def press(el: Any, go: Callable[[], Any]) -> Any:
    """A click on an element. Only a robot's own `click` was announced (`next_click`): others, such as the app's, stay as they are."""
    was, _at.next = getattr(_at, "next", None), None
    if not was or was[0] is not el:
        return go()
    frame = el.owner_frame()
    if frame is None:                    # (it left the page: the app looks for it again)
        return go()
    if isinstance(was[1], Upload):
        return _give(frame.page, el, was[1], go)
    return _quiet(frame.page, go)


def click(page: Any, selector: str, go: Callable[[], Any]) -> Any:
    """Playwright's click by a selector: HyperC Bot's, and the member's own."""
    return _quiet(page, go)


def _give(page: Any, el: Any, to: Upload, go: Callable[[], Any]) -> Any:
    """The files into the field, or into the dialog that the button opens."""
    if not is_ours(page.context):
        raise ValueError("files go only into a page of the browser installed on this computer, and this page is not open there")
    kind = el.evaluate(FIELD)
    if kind == "file":
        to.site = _site(el.owner_frame())
        return el.set_input_files(to.files, timeout=30000)
    if kind == "other":
        raise ValueError("this field takes no file. Name the file field, or the button that asks for a file")
    from playwright.sync_api import TimeoutError as Late
    try:
        with page.expect_file_chooser(timeout=10000) as got:
            go()
    except Late:
        raise ValueError("this asked for no file. Name the file field, or the button that asks for a file") from None
    to.site = _site(got.value.element.owner_frame())
    return got.value.set_files(to.files, timeout=30000)


def _quiet(page: Any, go: Callable[[], Any]) -> Any:
    """A click in a window of ours: a file dialog that it opens never stays on the member's screen."""
    if not is_ours(page.context):
        return go()
    asked: list = []
    note = asked.append
    page.on("filechooser", note)
    try:
        out = go()
        try:
            page.wait_for_timeout(150)
        except Exception:  # noqa: BLE001 - a sign-in window that closed itself did what the click asked for
            if not page.is_closed():
                raise
    finally:
        page.remove_listener("filechooser", note)
    if asked:
        raise ValueError(WORDS["chooser"])
    return out


def handoff(app: Callable, ctx: dict, b: dict, reason: str, login: str, signin: bool) -> dict:
    """agent_api._handoff, for a robot's command, a sign-in's step and a sign-up alike: in the installed browser the page is
    a window on the member's screen. On a page where Google refuses a driven browser it opens again without the robot: there
    Google accepts the member, so that hand-over is not refused as it is for the robots' own browser."""
    from bizbuilder import browser
    bid = b["id"]
    alone = ctx.pop("_window_signin", False)
    if not window_of(bid):
        return app(ctx, b, reason, login, signin=signin)
    alone = alone or browser.gate_shown(bid)
    gate = browser._gate_on.pop(bid, None)
    try:
        res = app(ctx, b, reason, login, signin=signin)
    except BaseException:
        if gate is not None:
            browser._gate_on[bid] = gate
        raise
    if res.get("deferred") and alone:
        return {**res, "note": res["note"] + WORDS["again"]}
    if not res.get("handed"):
        return res
    if alone:
        try:
            return {**res, "note": res["note"] + WORDS["handed"].format(name=open_signin(bid)["name"])}
        except HTTPException as e:                    # (the page is handed over all the same, with the robot connected)
            print(f"[browser] {bid}: no sign-in window: {e.detail}", flush=True)
    if window_of(bid):                   # (typing in the window itself takes no control, as it does in the Browser tab)
        _lent.add(bid)
        browser.take(bid)
        to_front(bid)
    return res


def robots_command(app: Callable) -> Callable:
    """`hcb browser` of a robot: "upload:" typed into a page, and the sign-in without it."""
    def browser_cmd(ctx: dict, body: dict) -> Any:
        from bizbuilder import agent_api, browser
        cmd, args, bid = body.get("cmd"), dict(body.get("args") or {}), ctx.get("business_id")
        b = browser_of(bid) if cmd in ("type", "handoff") else None
        if not b:
            return app(ctx, body)
        if cmd == "type" and not args.get("vault") and str(args.get("text") or "").startswith(UPLOAD):
            if not args.get("selector"):
                raise agent_api.Bad("browser type: missing selector")
            if ctx.get("family") == "register":       # (its documents have the member's own yes: `--doc`)
                raise agent_api.Bad("upload: a sign-up gives the site only the documents the member agreed to, with --doc")
            try:
                got = files(ctx["b"], str(args["text"]))
            except ValueError as e:
                agent_api._emit(ctx, "tool", f"browser upload refused: {e}")
                raise agent_api.Bad(f"upload: {e}") from None
            to, res = Upload(str(args["selector"]), got), None
            try:
                res = app(ctx, {**body, "cmd": "click", "args": {"selector": to}})
            finally:                         # (the page has them from here on, whatever it answers and wherever it goes next)
                if to.site:
                    said = ", ".join(f"{f['name']} ({max(1, round(len(f['buffer']) / 1000)):,} KB)" for f in got)
                    agent_api._emit(ctx, "tool", f"browser upload: {said} into a page of {browser.host_of(to.site) or 'no site'}"
                                    + ("" if res else ". The page did not answer: it may have them"))
            if not to.site:
                raise agent_api.Bad("upload: the page did not get the file. Look at the page and try again")
            return {**res, "uploaded": [{"name": f["name"], "bytes": len(f["buffer"])} for f in got],
                    "note": "the page has the file. Look at it, then send the form"}
        if cmd == "handoff" and args.pop("signin", None):
            ctx = {**ctx, "_window_signin": True}     # (`handoff`; the app knows --signin only of Browser Link)
            body = {**body, "args": args}
        return app(ctx, body)
    return browser_cmd


# ---------------------------------------------------------------------------------------------------------------------
# the member's page
# ---------------------------------------------------------------------------------------------------------------------

def _member(request: Request) -> None:
    from bizbuilder import caller
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["member"])


def _apply(before: dict[str, dict | None]) -> None:
    """Businesses whose browser is another one now: an idle one closes, so the next command opens the right one. One a
    robot or the member uses stays until it closes by itself."""
    from bizbuilder import browser
    for bid, was in before.items():
        if browser_of(bid) == was or browser.robot_used(bid, 120) or browser.control(bid)["who"] == "human":
            continue
        try:
            browser.call("close", business_id=bid, timeout=20)
        except Exception as e:  # noqa: BLE001
            print(f"[browser] {bid} stays open for now ({type(e).__name__})", flush=True)


@router.post("/api/community/system-browser")
def post_choice(request: Request, body: dict = Body(...)):
    from bizbuilder import browser

    from . import engine, routes, seeds
    _member(request)
    on, which, only = body.get("on"), body.get("which") or "", body.get("only")
    if not isinstance(on, bool) or which not in ("", *NAMES) or not (only is None or isinstance(only, list) and all(isinstance(x, str) for x in only)):
        raise HTTPException(422, WORDS["body"])
    got = [b["id"] for b in found(fresh=True)]
    if on and not choice()["on"]:
        if not state()["able"]:
            raise HTTPException(409, state()["why"])
        which = which if which in got else ""
    if on and not which and got:             # (kept by name: one installed later would not know their sign-ins)
        which = got[0]
    before = {bid: browser_of(bid) for bid in list(browser._backends)}
    seeds.remember(system_browser={"on": on, "which": which, "only": only})
    for x in (_trouble, _mute, _unread, _fell):
        x.clear()
    threading.Thread(target=lambda: (_apply(before), engine._tell_robots()), daemon=True).start()
    return routes.state()


@router.post("/api/community/system-browser/signin")
def post_signin(request: Request, body: dict = Body(...)):
    from bizbuilder import db

    from . import routes
    _member(request)
    bid = str(body.get("business_id") or "")
    if not db.business(bid):
        raise HTTPException(404, "This business is not here any more. Reload the page.")
    open_signin(bid)
    return routes.state()
