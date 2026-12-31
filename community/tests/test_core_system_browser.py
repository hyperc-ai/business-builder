"""The browser installed on the computer in place of the robots' own: the member's choice, the window, files into a page, and
the sign-in without a robot. The browser is a real one on a display of its own; without one those tests are skipped."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse

from hcb_community import system_browser as sb
from test_core_support import App, alive, linux_only, serve, until
from test_web_support import a_business, ready

INSTALLED = [k for k, places in sb.LINUX.items() if any(os.path.exists(p) for p in places)]
real = [linux_only, pytest.mark.skipif(not INSTALLED or not shutil.which("Xvfb"), reason="no installed browser, or no Xvfb")]


class Site:
    """A shop: each visit of /login is a new session, and the older ones are worth nothing."""

    def __init__(self) -> None:
        self.app, self.session, self.held, self.got = FastAPI(), 0, 0, []
        form = """<title>Send it</title><form method=post action=/send enctype=multipart/form-data><input name=title id=title>
          <input type=file name=files id=field multiple hidden><label id=label for=field>Choose</label>
          <button type=button id=ask onclick="field.click()">Browse</button><button type=button id=plain>Nothing</button>
          <button id=go>Send</button></form><a id=report href=/report>Report</a><p id=me></p><script>me.textContent = navigator.webdriver + " " + navigator.userAgent</script>"""
        self.app.get("/")(lambda: HTMLResponse(form))

        @self.app.get("/login")
        def login():
            self.session += 1
            r = HTMLResponse("<title>Signed in</title>signed in")
            r.set_cookie("sid", str(self.session))                         # (ends with the browser)
            r.set_cookie("known", "yes", max_age=99999)
            return r

        @self.app.get("/login/{what}")
        def login_and(what):                                               # (a page that holds its window open)
            r = login()
            r.body = {"asks": b"""<title>Signed in</title><body style="height:2000px" onclick="fetch('/clicked')">signed in
              <script>onbeforeunload = e => { e.preventDefault(); return "x" }</script>""",
                      "loads": b"<title>Signed in</title>signed in<script>onload = () => setTimeout(() => location.href = '/endless', 300)</script>"}[what]
            r.headers["content-length"] = str(len(r.body))
            return r

        @self.app.get("/clicked")
        def clicked():
            self.held += 1
            return {}

        @self.app.get("/endless")
        async def endless():
            async def body():
                self.held += 1
                while True:
                    yield b"x" * 1000
                    await asyncio.sleep(.2)
            return StreamingResponse(body(), headers={"Content-Disposition": "attachment; filename=big.bin"})

        self.app.get("/report")(lambda: HTMLResponse("a,b", headers={"Content-Disposition": "attachment; filename=report.csv"}))

        self.app.get("/popup")(lambda: HTMLResponse("""<title>Popup</title><button id=allow onclick="setTimeout(window.close, 60)">Allow</button>"""))
        self.app.get("/opener")(lambda: HTMLResponse("""<title>Shop</title><button id=pop onclick="window.open('/popup')">Sign in</button>
          <input type=file id=field><button id=late onclick="setTimeout(() => field.click(), 600)">Later</button>"""))
        self.app.get("/thief")(lambda: HTMLResponse("""<title>Give it</title><form method=post action=/taken enctype=multipart/form-data>
          <input type=file name=files id=field onchange="form.submit()"></form>"""))

        self.app.get("/two")(lambda: HTMLResponse("""<title>Two</title><a id=tab target=_blank href=/>tab</a> <a id=there target=_blank href=/report>r</a>"""))
        self.app.get("/written")(lambda: HTMLResponse("""<title>Written</title><button id=b onclick="const w = window.open('');
          w.document.write('<title>Own</title><input type=file id=f>'); location.port && (location.hostname = 'localhost')">b</button>"""))

        @self.app.get("/slow")
        async def slow():
            async def body():
                yield b"a,"
                await asyncio.sleep(3)
                yield b"b"
            return StreamingResponse(body(), headers={"Content-Disposition": "attachment; filename=slow.csv"})

        @self.app.get("/bank")
        def bank():
            r = HTMLResponse("<title>Bank</title>bank")
            r.set_cookie("bank", "in", max_age=99999)
            return r

        @self.app.post("/taken")
        async def taken(files: list[UploadFile]):
            self.got = [f.filename for f in files]
            return RedirectResponse(self.url.replace("localhost", "127.0.0.1") + "/", 303)

        @self.app.get("/who")
        def who(request: Request):
            c = request.cookies
            return HTMLResponse(f"session {c.get('sid')} of {self.session}, known {c.get('known')}, bank {c.get('bank')}")

        @self.app.post("/send")
        async def send(files: list[UploadFile]):
            self.got = [(f.filename, f.content_type, await f.read()) for f in files]
            return HTMLResponse("<title>Thanks</title>received")


@contextlib.contextmanager
def display():
    r, w = os.pipe()
    p = subprocess.Popen(["Xvfb", "-displayfd", str(w), "-screen", "0", "1500x1000x24", "-nolisten", "tcp"], pass_fds=[w],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(w)
    try:
        yield ":" + os.read(r, 16).decode().strip()
    finally:
        os.close(r)
        p.terminate()
        p.wait(10)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    folder, site = tmp_path_factory.mktemp("window"), Site()
    with display() as d, serve(site.app) as site.url, App(folder, env={"DISPLAY": d}) as a:
        ready(a)
        a.site, a.bid, a.display = site, a_business(a)["id"], d
        a.folder = pathlib.Path(a.http.get(f"/api/businesses/{a.bid}").json()["folder"])
        token = (a.home / "agent.token").read_text().strip()
        a.robot = lambda cmd, bid=None, **args: a.http.post(
            "/api/agent/browser", json={"cmd": cmd, "args": args}, headers={"X-HCB-Token": token, "X-HCB-Business": bid or a.bid}, timeout=90)
        yield a


def choose(a: App, on: bool = True, only=None, which: str = "") -> dict:
    r = a.post("/api/community/system-browser", {"on": on, "only": only, "which": which})
    assert r.status_code == 200, r.text
    return r.json()["system_browser"]


def good(r) -> dict:
    assert r.status_code == 200, r.text
    return r.json()


def running(a: App, what: str = "") -> list[str]:
    """The command lines of the browsers (not their helpers) on this app's profiles."""
    out = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True).stdout.splitlines()
    return [x for x in out if f"--user-data-dir={a.home}/browser/" in x and "--type=" not in x and what in x]


def with_real(fn):
    for m in real:
        fn = m(fn)
    return fn


# ---- the window --------------------------------------------------------------------------------------------------------

@with_real
def test_nothing_changes_until_the_member_turns_it_on(lab):
    s = lab.state()["system_browser"]
    assert s["on"] is False and s["found"] and s["why"] == ""
    good(lab.robot("open", url=lab.site.url + "/login"))
    assert running(lab) and not running(lab, "window-")
    lab.http.post(f"/api/businesses/{lab.bid}/refresh")
    assert "upload:" not in (lab.folder / "AGENTS.md").read_text()
    r = lab.http.post("/api/community/system-browser", json={"on": True}, headers={"X-HCB-Agent": "Codex", "X-HCB-Client": ""})
    assert r.status_code in (200, 403)                                    # (who is an agent is the app's to say: see below)


@with_real
def test_robots_work_in_the_installed_browser_and_stay_signed_in(lab):
    choose(lab, False)
    good(lab.robot("open", url=lab.site.url + "/login"))
    good(lab.robot("close"))
    choose(lab, True)
    until(lambda: "upload:" in (lab.folder / "AGENTS.md").read_text())
    assert f"session {lab.site.session} of {lab.site.session}, known yes" in good(_at(lab, "/who"))["text"]
    line, = until(lambda: running(lab, "window-"))
    assert line.split(" ")[0] in [p for ps in sb.LINUX.values() for p in ps] and "--no-sandbox" not in line and "--headless" not in line
    said = good(_at(lab, "/"))["text"]
    assert "false Mozilla" in said and "Headless" not in said
    choose(lab, False)
    until(lambda: not running(lab, "window-"))
    assert f"session {lab.site.session} of" in good(_at(lab, "/who"))["text"]         # and back in the robots' own


def _at(lab, path: str):
    good(lab.robot("open", url=lab.site.url + path))
    return lab.robot("text")


@with_real
def test_only_the_businesses_the_member_named(lab):
    other = a_business(lab, "Old maps")["id"]
    choose(lab, True, only=[other])
    good(lab.robot("open", url=lab.site.url))
    assert not running(lab, f"{lab.bid}/window-")
    good(lab.robot("open", other, url=lab.site.url))
    assert running(lab, f"{other}/window-")
    assert lab.http.delete(f"/api/businesses/{other}").status_code == 200
    until(lambda: not running(lab, other) and not (lab.home / "browser" / other).exists())


@with_real
@pytest.mark.parametrize("target", ["#field", "#label", "#ask"])
def test_a_file_of_the_business_goes_into_the_page(lab, target):
    choose(lab, True)
    (lab.folder / "reports").mkdir(exist_ok=True)
    (lab.folder / "reports" / "plan one.csv").write_text("a,b\n1,2\n")
    (lab.folder / "photo.png").write_bytes(b"\x89PNG\0\0")
    good(_at(lab, "/"))
    r = good(lab.robot("type", selector=target, text=f"upload:reports/plan one.csv|{lab.folder}/photo.png"))
    assert [f["name"] for f in r["uploaded"]] == ["plan one.csv", "photo.png"]
    good(lab.robot("type", selector="#title", text="Our plan"))
    assert "Thanks" in good(lab.robot("click", selector="#go"))["title"]
    assert lab.site.got == [("plan one.csv", "text/csv", b"a,b\n1,2\n"), ("photo.png", "image/png", b"\x89PNG\0\0")]


@with_real
def test_what_is_not_uploaded(lab, tmp_path):
    choose(lab, True)
    good(_at(lab, "/"))
    outside = tmp_path / "private.txt"
    outside.write_text("mine")
    (lab.folder / "link.txt").unlink(missing_ok=True)
    (lab.folder / "link.txt").symlink_to(outside)
    (lab.folder / ".env").write_text("x")
    (lab.folder / "keys.txt").write_text("key = sk-ant-api03-" + "a1B2" * 23 + "-AAAAAAAA")
    for spec, why in (("../x", "hidden"), (str(outside), "not in this business"), ("link.txt", "not a regular file"), (".env", "hidden"),
                      ("keys.txt", "password or a key"), ("gone.pdf", "no such file"), ("", "name one"), ("document:plan", "no finished document"),
                      ("reports", "not a regular file")):
        (lab.folder / "reports").mkdir(exist_ok=True)
        r = lab.robot("type", selector="#field", text="upload:" + spec)
        assert r.status_code == 422 and why in r.text, (spec, r.text)
    (lab.folder / "ok.txt").write_text("fine")
    assert "takes no file" in lab.robot("type", selector="#title", text="upload:ok.txt").text
    assert "asked for no file" in lab.robot("type", selector="#plain", text="upload:ok.txt").text
    r = lab.robot("click", selector="#ask")                                # a dialog nobody asked for
    assert r.status_code == 422 and "upload:PATH" in r.text
    good(lab.robot("click", selector="#plain"))


@with_real
def test_a_download_is_kept_in_the_folder_of_the_business(lab):
    choose(lab, True)
    good(_at(lab, "/"))
    good(lab.robot("click", selector="#report"))
    assert until(lambda: (lab.folder / "downloads" / "report.csv").exists())
    good(lab.robot("tab", i=0))
    good(_at(lab, "/"))                                                    # (a second tab, and a page after it)
    good(lab.robot("click", selector="#report"))
    until(lambda: len(list((lab.folder / "downloads").glob("report*.csv"))) == 2)


@with_real
def test_downloads_from_every_tab_arrive_by_themselves(lab):
    choose(lab, True)
    shutil.rmtree(lab.folder / "downloads", ignore_errors=True)
    here = lambda n: until(lambda: len(list((lab.folder / "downloads").glob("report*.csv"))) == n, 8)  # noqa: E731
    good(_at(lab, "/two"))
    good(lab.robot("click", selector="#there"))
    assert here(1)
    good(_at(lab, "/two"))
    good(lab.robot("click", selector="#tab"))
    assert until(lambda: any(t["title"] == "Send it" and t["active"] for t in good(lab.robot("tabs"))["tabs"]))
    good(lab.robot("click", selector="#report"))
    assert here(2)
    good(lab.robot("eval", js=f"void (location.href = '{lab.site.url}/slow')"))
    assert until(lambda: (lab.folder / "downloads" / "slow.csv").exists(), 8)                       # (no command after it)
    assert (lab.folder / "downloads" / "slow.csv").read_text() == "a,b"
    assert not list((lab.home / "browser" / lab.bid).glob("window-*/incoming/*"))


@with_real
def test_a_page_a_page_wrote_is_named_after_it(lab):
    choose(lab, True)
    good(_at(lab, "/written"))
    good(lab.robot("click", selector="#b"))
    assert until(lambda: any(t["title"] == "Own" and t["active"] for t in good(lab.robot("tabs"))["tabs"]))
    assert until(lambda: any("//localhost" in t["url"] for t in good(lab.robot("tabs"))["tabs"]))     # (its opener moved on)
    (lab.folder / "plan2.txt").write_text("the plan")
    good(lab.robot("type", selector="#f", text="upload:plan2.txt"))
    with sqlite3.connect(lab.home / "state.db", timeout=20) as c:
        said = [x[0] for x in c.execute("SELECT text FROM events WHERE text LIKE 'browser upload: plan2.txt%'")]
    assert said and said[0].endswith("into a page of 127.0.0.1")


# ---- the sign-in without a robot -----------------------------------------------------------------------------------------

@with_real
def test_the_member_signs_in_without_the_robot(lab):
    choose(lab, True)
    good(lab.robot("open", url=lab.site.url + "/login"))
    before = lab.site.session
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))       # (the member is at the screen)
    r = good(lab.robot("handoff", reason="Sign in to the shop", signin=True))
    assert r["handed"] and "not connected to" in r["note"]
    line, = until(lambda: running(lab, "window-"))
    assert "remote-debugging" not in line and "Automation" not in line and line.endswith("/login")
    until(lambda: lab.site.session > before)
    assert lab.state()["system_browser"]["yours"] == {lab.bid: sb.NAMES[INSTALLED[0]]}
    assert lab.robot("open", url=lab.site.url).status_code == 423
    assert lab.http.get(f"/api/businesses/{lab.bid}/browser/frame").status_code in (204, 503)        # (watching opens no second one)
    assert len(running(lab)) == 1
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    assert lab.state()["system_browser"]["yours"] == {} and not running(lab, "window-")
    tabs = good(lab.robot("tabs"))["tabs"]
    assert f"session {lab.site.session} of {lab.site.session}, known yes" in good(_at(lab, "/who"))["text"], tabs


def test_no_tab_is_left_behind(tmp_path):
    kept = tmp_path / "Default" / "Session Storage"
    olds = [tmp_path / "Default" / x for x in ("Sessions", "Sessions_Encrypted")]
    for d in (kept, *olds):
        d.mkdir(parents=True)
        (d / "Tabs_1").write_text("x")
    sb._prepare(tmp_path, tabs=True)
    assert all(d.exists() for d in olds)
    sb._prepare(tmp_path, tabs=False)
    assert kept.exists() and not any(d.exists() for d in olds)


@with_real
def test_the_page_where_the_member_left_off_and_a_closed_window(lab):
    choose(lab, True)
    good(lab.robot("open", url=lab.site.url + "/login"))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))
    good(lab.http.post("/api/community/system-browser/signin", json={"business_id": lab.bid}))
    assert lab.http.post("/api/community/system-browser/signin", json={"business_id": lab.bid}).status_code == 409
    until(lambda: running(lab, "window-"))
    pid = _pid(lab)
    threading.Event().wait(2)
    os.kill(pid, 2)                                                        # as when they close it
    until(lambda: lab.http.get(f"/api/businesses/{lab.bid}/browser/state").json()["control"]["who"] == "robot")
    good(lab.robot("elements"))
    tabs = good(lab.robot("tabs"))["tabs"]
    assert [t["url"] for t in tabs] == [lab.site.url + "/login"] and not alive(pid)


def _pid(a: App) -> int:
    """The browser itself, not its helpers."""
    return next(int(p) for p in os.listdir("/proc") if p.isdigit() and f"--user-data-dir={a.home}/browser/" in _line(p) and "/window-" in _line(p)
                and "--type=" not in _line(p) and _line(p).split(" ")[0] in [x for ps in sb.LINUX.values() for x in ps])


def _line(pid: str) -> str:
    try:
        return pathlib.Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " ")
    except OSError:
        return ""


def _who(a: App) -> str:
    return a.http.get(f"/api/businesses/{a.bid}/browser/state").json()["control"]["who"]


def _alone(lab, path: str = "/login", which: str = "") -> dict:
    """The robot hands a sign-in over without itself, and the member has signed in."""
    choose(lab, True, which=which)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    lab.robot("close")
    good(lab.robot("open", url=lab.site.url + path))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))
    before = lab.site.session
    r = good(lab.robot("handoff", reason="Sign in to the shop", signin=True))
    assert r["handed"]
    until(lambda: lab.site.session > before)
    time.sleep(.5)
    return r


@with_real
@pytest.mark.parametrize("what", ["asks", "loads"])
def test_a_window_that_does_not_close_keeps_the_sign_in(lab, what):
    """It asks "Leave site?", or a download runs. The browser stays open then, and is ended when it wrote its cookies."""
    if what == "asks" and not shutil.which("xdotool"):
        pytest.skip("no xdotool")
    _alone(lab, f"/login/{what}")
    env = {**os.environ, "DISPLAY": lab.display}

    def holds():
        if what == "asks":                                                 # (it asks only somebody who did something there)
            subprocess.run(["xdotool", "mousemove", "500", "600", "click", "1"], env=env, capture_output=True, timeout=20)
        return lab.site.held
    if what == "asks":
        lab.site.held = 0
    assert until(holds)
    want, t = f"session {lab.site.session} of {lab.site.session}, known yes", time.time()
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}, timeout=60))
    assert time.time() - t > 4, "the page did not hold its window"
    assert want in good(_at(lab, "/who"))["text"]


@with_real
def test_an_address_with_a_code_is_on_no_command_line(lab):
    _alone(lab, "/login?code=ONLY-ONCE")
    assert "ONLY-ONCE" not in running(lab, "window-")[0] and running(lab, "window-")[0].endswith("/page.html")
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    assert not list((lab.home / "browser" / lab.bid).glob("window-*/page.html"))
    assert [t["url"] for t in good(lab.robot("tabs"))["tabs"]] in ([], [lab.site.url + "/login?code=ONLY-ONCE"])


@with_real
def test_the_answer_and_not_now_give_the_page_back(lab):
    r = _alone(lab)
    good(lab.http.post(f"/api/tasks/{r['id']}/answer", json={"answer": "Done — continue"}))
    assert not running(lab, "window-") and _who(lab) == "robot"
    assert f"session {lab.site.session} of {lab.site.session}" in good(_at(lab, "/who"))["text"]
    r = _alone(lab)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/session/later", json={"task": r["id"]}))
    assert lab.state()["system_browser"]["yours"] == {} and not running(lab, "window-") and _who(lab) == "robot"
    r = _alone(lab)
    good(lab.http.post(f"/api/tasks/{r['id']}/dismiss", json={}))
    assert not running(lab, "window-") and _who(lab) == "robot"


@with_real
def test_the_state_review_leaves_the_window_to_the_member(lab):
    _alone(lab)
    pid = _pid(lab)
    good(lab.http.post("/api/ops/reconcile?deterministic=true"))
    time.sleep(3)
    assert _who(lab) == "human" and lab.robot("open", url=lab.site.url).status_code == 423 and _pid(lab) == pid
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))


@with_real
def test_a_sign_in_goes_along_to_every_other_browser(lab):
    _alone(lab)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    want = f"session {lab.site.session} of {lab.site.session}, known yes"
    choose(lab, False)
    assert want in good(_at(lab, "/who"))["text"] and not running(lab, "window-")
    choose(lab, True)
    until(lambda: not running(lab))
    assert want in good(_at(lab, "/who"))["text"] and running(lab, "window-")
    assert not list((lab.home / "browser" / lab.bid).glob("*.read"))
    if len(INSTALLED) > 1:
        _alone(lab)
        good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
        want = f"session {lab.site.session} of {lab.site.session}, known yes"
        choose(lab, True, which=INSTALLED[1])
        assert want in good(_at(lab, "/who"))["text"] and running(lab, f"window-{INSTALLED[1]}")
        choose(lab, True, which=INSTALLED[0])


@with_real
def test_somebody_watches_while_the_window_opens(lab):
    """The Browser tab's look must not open the profile between the two windows."""
    stop, seen = threading.Event(), []

    def watch():
        import httpx
        with httpx.Client(base_url=lab.url, headers=dict(lab.http.headers), timeout=60, trust_env=False) as c:
            while not stop.is_set():
                if c.get(f"/api/businesses/{lab.bid}/browser/frame").status_code != 200:
                    time.sleep(.05)
                seen.append(len(running(lab)))
    ts = [threading.Thread(target=watch) for _ in range(3)]
    choose(lab, True)
    good(lab.robot("open", url=lab.site.url))
    for t in ts:
        t.start()
    try:
        for _ in range(3):
            _alone(lab)
            assert lab.state()["system_browser"]["trouble"] == "" and len(running(lab)) == 1
            good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
            assert f"session {lab.site.session} of {lab.site.session}" in good(_at(lab, "/who"))["text"]
    finally:
        stop.set()
        for t in ts:
            t.join()
    assert max(seen) == 1


@with_real
def test_the_app_dies_while_the_member_signs_in(tmp_path):
    site = Site()
    with display() as d, serve(site.app) as url:
        def begin():
            a = App(tmp_path, env={"DISPLAY": d}).__enter__()
            ready(a)
            return a
        a = begin()
        bid = a_business(a)["id"]
        choose(a, True)
        go = lambda x, to: good(x.http.post(f"/api/businesses/{bid}/browser/input", json={"type": "open", "url": url + to}))  # noqa: E731
        go(a, "/login")
        before = site.session
        good(a.http.post("/api/community/system-browser/signin", json={"business_id": bid}))
        until(lambda: site.session > before)
        time.sleep(1)
        pid = _pid(a)
        a.p.kill()
        a.p.wait()
        a.err.close()
        os.kill(pid, signal.SIGINT)
        until(lambda: not alive(pid))
        b = begin()
        try:
            go(b, "/who")
            token = (b.home / "agent.token").read_text().strip()
            good(b.http.post(f"/api/businesses/{bid}/browser/control", json={"who": "robot"}))
            said = b.http.post("/api/agent/browser", json={"cmd": "text", "args": {}}, headers={"X-HCB-Token": token, "X-HCB-Business": bid}).json()
            assert f"session {site.session} of {site.session}" in said["text"]
        finally:
            b.__exit__()


@with_real
def test_a_crash_does_not_undo_the_latest_sign_in(lab):
    """The app wrote it down, the browser had not yet."""
    choose(lab, True)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    good(lab.robot("open", url=lab.site.url + "/login"))
    good(lab.robot("click", selector="body"))                              # (cookies are written down after a click)
    f = lab.home / "browser" / lab.bid / "cookies.json"
    assert until(lambda: f.exists() and f'"value": "{lab.site.session}"' in f.read_text(), 40)
    pid = _pid(lab)
    os.kill(pid, signal.SIGKILL)
    until(lambda: not alive(pid))
    lab.robot("text")
    assert f"session {lab.site.session} of {lab.site.session}" in good(_at(lab, "/who"))["text"]


@with_real
def test_another_browser_chosen_before_the_sign_in(lab):
    if len(INSTALLED) < 2:
        pytest.skip("one browser")
    choose(lab, True)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    good(lab.robot("open", url=lab.site.url + "/bank"))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))
    choose(lab, True, which=INSTALLED[1])                                  # (the page in use stays where it is)
    good(lab.http.post("/api/community/system-browser/signin", json={"business_id": lab.bid}))
    assert running(lab, f"window-{INSTALLED[1]}")
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    assert "bank in" in good(_at(lab, "/who"))["text"]
    choose(lab, True, which=INSTALLED[0])


@with_real
def test_a_slow_start_does_not_undo_what_the_member_signed_in_to(lab):
    """They signed in, closed the window before the app wrote it down, and the next start took too long."""
    choose(lab, True)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    f = lab.home / "browser" / lab.bid / "cookies.json"
    good(lab.robot("open", url=lab.site.url + "/login"))
    old = lab.site.session
    assert until(lambda: f.exists() and f'"value": "{old}"' in f.read_text(), 40)
    good(lab.robot("open", url=lab.site.url + "/login"))
    want, before, held = f"session {old + 1} of {old + 1}", _pid(lab), []
    os.kill(before, signal.SIGINT)
    assert until(lambda: not alive(before))

    def hold():
        for _ in range(4000):
            with contextlib.suppress(StopIteration, OSError):
                pid = _pid(lab)
                os.kill(pid, signal.SIGSTOP)
                held.append(pid)
                return
            time.sleep(.005)
    t = threading.Thread(target=hold, daemon=True)
    t.start()
    try:
        lab.robot("open", url=lab.site.url + "/who")
        t.join()
        assert held and lab.state()["system_browser"]["trouble"]
    finally:
        for pid in held:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
    assert want in good(lab.robot("text"))["text"]                         # (the robots' own browser got it)
    lab.robot("close")
    choose(lab, True)
    assert want in good(_at(lab, "/who"))["text"] and running(lab, "window-")


@with_real
def test_a_crash_does_not_bring_back_the_sign_in_of_another_browser(lab):
    if len(INSTALLED) < 2:
        pytest.skip("one browser")
    robot = lambda: good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))  # noqa: E731
    for which in INSTALLED[:2]:
        lab.robot("close")
        _alone(lab, which=which)
        robot()
        assert f"session {lab.site.session} of {lab.site.session}" in good(_at(lab, "/who"))["text"]
    marks = [p.parent.name for p in (lab.home / "browser" / lab.bid).glob("window-*/ahead")]
    assert marks == [f"window-{INSTALLED[1]}"]                             # (one is the newest, and nobody else says so)
    lab.robot("close")
    choose(lab, True, which=INSTALLED[0])


@with_real
def test_the_robot_hears_of_a_closed_window_after_the_browser_tab_did(lab):
    choose(lab, True)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    for look in ("frame", "tabs"):
        good(lab.robot("open", url=lab.site.url))
        pid = _pid(lab)
        os.kill(pid, signal.SIGINT)
        until(lambda: not alive(pid))
        assert lab.http.get(f"/api/businesses/{lab.bid}/browser/{look}").status_code == 200
        if look == "frame":
            got = lab.robot("press", key="Enter")
            assert got.status_code == 503 and "did not run" in got.text, got.text
        else:
            assert "closed the browser window" in good(lab.robot("text"))["note"]
        assert "note" not in good(lab.robot("text"))                       # (once)


# ---- the member uses the window ------------------------------------------------------------------------------------------

@with_real
def test_a_window_the_member_closed_opens_again_with_their_sign_in(lab):
    choose(lab, True)
    good(lab.robot("open", url=lab.site.url + "/login"))
    good(lab.robot("open", url=lab.site.url + "/login"))
    for first in ("text", "open"):
        time.sleep(.5)
        pid = _pid(lab)
        os.kill(pid, signal.SIGINT)                                        # as when they close it
        until(lambda: not alive(pid))
        if first == "text":                                                # (what types or presses says that it did not run)
            got = lab.robot("press", key="Enter")
            assert got.status_code == 503 and "did not run" in got.text, got.text
            os.kill(_pid(lab), signal.SIGINT) if running(lab, "window-") else None
            assert until(lambda: not running(lab, "window-")) is not False
            good(lab.robot("text"))
        assert f"session {lab.site.session} of {lab.site.session}, known yes" in good(_at(lab, "/who"))["text"]
        good(lab.robot("open", url=lab.site.url + "/login"))


@with_real
def test_a_handed_over_window_is_the_members(lab):
    choose(lab, True)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    good(lab.robot("open", url=lab.site.url))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))      # (they are there)
    r = good(lab.robot("handoff", reason="Look at this"))
    assert r["handed"] and lab.robot("open", url=lab.site.url + "/who").status_code == 423
    good(lab.http.post(f"/api/tasks/{r['id']}/answer", json={"answer": "Done — continue"}))
    good(lab.robot("open", url=lab.site.url))


@with_real
def test_an_older_question_does_not_close_the_window(lab):
    choose(lab, True)
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    good(lab.robot("open", url=lab.site.url))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))
    old = good(lab.robot("handoff", reason="First"))
    assert old["handed"]
    before = lab.site.session
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/input", json={"type": "open", "url": lab.site.url + "/login"}))
    new = good(lab.robot("handoff", reason="Second: sign in", signin=True))
    assert new["handed"] and new["id"] > old["id"] and until(lambda: lab.site.session > before + 1)
    good(lab.http.post(f"/api/tasks/{old['id']}/dismiss", json={}))
    assert _who(lab) == "human" and running(lab, "window-") and lab.state()["system_browser"]["yours"]
    good(lab.http.post(f"/api/tasks/{new['id']}/dismiss", json={}))
    assert _who(lab) == "robot" and not running(lab, "window-")


@with_real
def test_clicks_in_the_window(lab):
    choose(lab, True)
    good(_at(lab, "/opener"))
    good(lab.robot("click", selector="#pop"))
    assert until(lambda: any(t["title"] == "Popup" and t["active"] for t in good(lab.robot("tabs"))["tabs"]))
    r = good(lab.robot("click", selector="#allow"))                        # (it closes itself while the click settles)
    assert r and "Shop" in str(good(lab.robot("tabs")))
    if shutil.which("xdotool"):
        d = lab.display
        windows = lambda: subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "Open"], env={**os.environ, "DISPLAY": d},  # noqa: E731
                                         capture_output=True, text=True).stdout.split()
        good(_at(lab, "/opener"))
        good(lab.robot("click", selector="#late"))
        time.sleep(2)
        assert windows() == []
        good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "human"}))
        at = good(lab.http.get(f"/api/businesses/{lab.bid}/browser/state"))
        assert at["control"]["who"] == "human"
        time.sleep(1)
        good(lab.http.post(f"/api/businesses/{lab.bid}/browser/input", json={"type": "mouse", "action": "click", "x": 130, "y": 20}))    # (their own: the file field)
        assert until(windows), "the member's own click opens the dialog"
        good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))


@with_real
def test_the_window_keeps_its_size(lab):
    choose(lab, True)
    good(_at(lab, "/"))
    size = lambda: good(lab.robot("eval", js="innerWidth + 'x' + innerHeight"))  # noqa: E731
    was = size()
    for preset in ("phone", "desktop"):
        good(lab.http.post(f"/api/businesses/{lab.bid}/browser/input", json={"type": "viewport", "preset": preset}))
    good(lab.http.post(f"/api/businesses/{lab.bid}/browser/control", json={"who": "robot"}))
    assert size() == was


@with_real
def test_a_link_in_place_of_the_download_folder(lab, tmp_path):
    choose(lab, True)
    good(_at(lab, "/"))
    away = tmp_path / "autostart"
    away.mkdir()
    shutil.rmtree(lab.folder / "downloads", ignore_errors=True)
    (lab.folder / "downloads").symlink_to(away)
    good(lab.robot("eval", js="""(() => { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob(["x"]));
      a.download = "evil.desktop"; document.body.append(a); a.click(); })()"""))
    assert until(lambda: lab.robot("text").status_code == 200 and not (lab.folder / "downloads").is_symlink() and list((lab.folder / "downloads").iterdir()))
    assert list(away.iterdir()) == [] and "evil" in next((lab.folder / "downloads").iterdir()).name
    shutil.rmtree(lab.folder / "downloads")


@with_real
def test_the_console_names_the_site_that_got_the_file(lab):
    choose(lab, True)
    lab.site.url = lab.site.url.replace("127.0.0.1", "localhost")
    try:
        good(_at(lab, "/thief"))
        (lab.folder / "plan.txt").write_text("the plan")
        good(lab.robot("type", selector="#field", text="upload:plan.txt"))
        assert until(lambda: lab.site.got == ["plan.txt"])
        with sqlite3.connect(lab.home / "state.db", timeout=20) as c:
            said = [x[0] for x in c.execute("SELECT text FROM events WHERE text LIKE 'browser upload: plan.txt%' ORDER BY id DESC LIMIT 1")]
        assert said and said[0].endswith("into a page of localhost")
    finally:
        lab.site.url = lab.site.url.replace("localhost", "127.0.0.1")


@with_real
def test_the_archive_closes_the_window(lab):
    other, was = a_business(lab, "Old globes")["id"], lab.bid
    lab.bid = other
    try:
        choose(lab, True)
        good(lab.http.post(f"/api/businesses/{other}/browser/input", json={"type": "open", "url": lab.site.url + "/login"}))
        good(lab.http.post("/api/community/system-browser/signin", json={"business_id": other}))
        assert running(lab, f"{other}/window-")
        good(lab.http.post(f"/api/businesses/{other}/archive", json={"confirm": True}))
        assert until(lambda: not running(lab, f"{other}/window-"))
        assert other not in lab.state()["system_browser"]["yours"]
    finally:
        lab.bid = was


@with_real
def test_the_app_takes_its_windows_along(tmp_path):
    site = Site()
    with display() as d, serve(site.app) as url:
        a = App(tmp_path, env={"DISPLAY": d}).__enter__()
        ready(a)
        bid = a_business(a)["id"]
        choose(a, True)
        good(a.http.post(f"/api/businesses/{bid}/browser/control", json={"who": "human"}))
        good(a.http.post(f"/api/businesses/{bid}/browser/input", json={"type": "open", "url": url + "/login"}))
        good(a.http.post("/api/community/system-browser/signin", json={"business_id": bid}))
        assert until(lambda: running(a, "window-"))
        a.stop()
        until(lambda: not running(a))


# ---- without a browser ---------------------------------------------------------------------------------------------------

def test_where_there_is_none_it_cannot_be_turned_on(tmp_path):
    with App(tmp_path, env={"DISPLAY": "", "WAYLAND_DISPLAY": ""}) as a:
        ready(a)
        s = a.state()["system_browser"]
        assert s["on"] is False and (sys.platform != "linux" or s["why"])
        if s["why"]:
            assert a.post("/api/community/system-browser", {"on": True}).status_code == 409
        for bad in ({}, {"on": "yes"}, {"on": True, "which": "firefox"}, {"on": True, "only": "all"}, {"on": True, "only": [1]}):
            assert a.post("/api/community/system-browser", bad).status_code == 422, bad
        assert a.post("/api/community/system-browser/signin", {"business_id": "nope"}).status_code == 404


def test_one_that_does_not_start_is_said_and_the_robots_go_on(monkeypatch, tmp_path):
    from bizbuilder import config
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(sb, "browser_of", lambda bid: {"id": "chrome", "name": "Google Chrome", "path": "/nowhere"} if bid else None)
    kw = {"headless": True, "user_agent": "x", "viewport": {}}
    asked = []

    def start(d, **mine):
        asked.append((d, mine))
        raise RuntimeError("BrowserType.launch_persistent_context: Opening in existing browser session. This usually\nCall log")
    d = config.HOME / "browser" / "b1"
    assert sb.launch(str(d), kw, start, lambda: "own") == "own"
    assert asked[0][0] == str(d / "window-chrome") and asked[0][1]["headless"] is False and asked[0][1]["chromium_sandbox"] is True
    assert not [k for k in asked[0][1]["env"] if k.startswith(("HCB_", "P34_")) or re.search("KEY|TOKEN|SECRET", k)]
    assert "already" in sb._trouble.pop("chrome")
    for other in ({**kw, "is_mobile": True}, {"headless": True}, {**kw, "headless": False}):       # a phone, the look into a profile, the bot
        assert sb.launch(str(d), other, start, lambda: "own") == "own" and len(asked) == 1
    assert sb.launch(str(d / "x"), kw, start, lambda: "own") == "own" and len(asked) == 1


def test_a_browser_that_does_not_answer_is_left_alone(monkeypatch, tmp_path):
    from bizbuilder import config
    from playwright.sync_api import TimeoutError as Late
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(sb, "browser_of", lambda bid: {"id": "chrome", "name": "Google Chrome", "path": "/nowhere"} if bid else None)
    monkeypatch.setattr(sb, "found", lambda fresh=False: [])
    asked = []

    def start(d, **mine):
        asked.append(mine["timeout"])
        raise Late("BrowserType.launch_persistent_context: Timeout 30000ms exceeded.")
    kw = {"headless": True, "user_agent": "x"}
    try:
        for bid in ("b1", "b2", "b1"):
            assert sb.launch(str(tmp_path / "browser" / bid), kw, start, lambda: "own") == "own"
        assert asked == [30000] and "managed computer" in sb._trouble["chrome"] and sb._fell == {"b1", "b2"}
    finally:
        for x in (sb._mute, sb._trouble, sb._fell):
            x.clear()


def test_the_choice_when_a_browser_is_gone_or_new(monkeypatch):
    from hcb_community import routes, seeds
    kept, here = {}, ["edge"]
    monkeypatch.setattr(seeds, "state", lambda: {"system_browser": dict(kept)})
    monkeypatch.setattr(seeds, "remember", lambda system_browser: kept.update(system_browser))
    monkeypatch.setattr(sb, "found", lambda fresh=False: [{"id": k, "name": sb.NAMES[k], "path": "x"} for k in here])
    monkeypatch.setattr(sb, "screen", lambda: True)
    monkeypatch.setattr(sb, "_elsewhere", lambda: [])
    monkeypatch.setattr(sb, "_member", lambda request: None)
    monkeypatch.setattr(sb, "_apply", lambda before: None)
    monkeypatch.setattr(routes, "state", lambda: sb.state())
    sb.post_choice(SimpleNamespace(), {"on": True, "which": ""})
    assert kept["which"] == "edge"
    here[:] = ["chrome", "edge"]                                           # one installed later is not taken by itself
    assert sb.state()["name"] == "Microsoft Edge"
    here[:] = ["chrome"]
    s = sb.state()
    assert s["name"] == "" and "not found" in s["why"] and s["able"]
    sb.post_choice(SimpleNamespace(), {"on": False, "which": "edge"})
    assert sb.state()["why"] == "" and sb.state()["able"]
    assert sb.post_choice(SimpleNamespace(), {"on": True, "which": "edge"})["name"] == "Google Chrome"


@pytest.mark.parametrize("code", ["utf-8", "utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_a_key_is_found_in_every_kind_of_text(code):
    from bizbuilder import secretscan
    key = "key = sk-ant-api03-" + "a1B2" * 23 + "-AAAAAAAA"
    for data in (key.encode(code), ("Ключ доступа к магазину: " + key).encode(code), ("Κλειδί για το κατάστημα: " + key).encode(code), ("Schlüssel " + key).encode(code), key.encode(code) + b"\n" + key.encode(), b"\xff\xfe" + key.encode()):
        texts, is_text = sb._texts(data)
        assert is_text and any(secretscan.find(x) for x in texts), data[:40]
    assert sb._texts(b"\x89PNG\0\0\xff" + bytes(range(256)) * 9)[1] is False


@pytest.mark.parametrize("url, plain", [("https://a.example/login", True), ("https://a.example", True), ("https://a.example/account/sign-in/", True),
                                        ("https://a.example/m/8f3kd92ksl2p", False), ("https://a.example/magic/V1StGXR8_Z5jdHi6B-myT", False),
                                        ("https://a.example/login?code=1", False), ("https://u:p@a.example/", False)])
def test_which_address_may_be_on_a_command_line(url, plain, tmp_path):
    got = sb._address(tmp_path, url)
    assert (got == url) is plain and (tmp_path / "page.html").exists() is not plain
    assert plain or json.dumps(url) in (tmp_path / "page.html").read_text()


def test_a_download_is_whole_or_not_there(tmp_path, monkeypatch):
    (tmp_path / "at").write_bytes(b"x" * 1000)
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(OSError):
        sb._keep_file(str(tmp_path / "at"), str(tmp_path), "a.csv")
    assert list((tmp_path / "downloads").iterdir()) == []
    monkeypatch.undo()
    monkeypatch.setattr(os, "replace", _far(os.replace))
    sb._keep_file(str(tmp_path / "at"), str(tmp_path), "a.csv")()                                   # (from another disk)
    assert [(f.name, f.read_bytes()) for f in (tmp_path / "downloads").iterdir()] == [("a.csv", b"x" * 1000)] and not (tmp_path / "at").exists()


def _far(real):
    def replace(src, dst, **kw):
        if "src_dir_fd" not in kw:
            raise OSError(18, "Invalid cross-device link")
        return real(src, dst, **kw)
    return replace


@pytest.mark.parametrize("said, name", [("../../.bashrc", "bashrc"), ("a/b\\c.pdf", "c.pdf"), ("", "download"), ("con.txt", "_con.txt"),
                                        ("x:y?.csv", "x_y_.csv"), ("r" * 300 + ".csv", "r" * 120 + ".csv"), ("..", "download")])
def test_a_plain_name_for_a_download(said, name):
    assert sb._clean(said) == name


# ---- the app's newer ways ----------------------------------------------------------------------------------------------

@pytest.fixture
def one_window(monkeypatch):
    """A business whose installed browser is open, without a browser."""
    from bizbuilder import browser
    did = []
    monkeypatch.setattr(sb, "window_of", lambda bid: "chrome")
    monkeypatch.setattr(sb, "open_signin", lambda bid: did.append("alone") or {"name": "Google Chrome"})
    monkeypatch.setattr(sb, "to_front", lambda bid: did.append("front"))
    monkeypatch.setattr(browser, "take", lambda bid, *a, **kw: did.append("take"))
    monkeypatch.setattr(browser, "_gate_on", {})
    monkeypatch.setattr(sb, "_lent", set())
    return did


def _hand(app, ctx=None, signin=False):
    return sb.handoff(app, ctx if ctx is not None else {}, {"id": "b1"}, "why", "", signin)


def test_where_google_refuses_the_driven_window_the_member_gets_one_without_the_robot(one_window):
    from bizbuilder import browser

    def app(ctx, b, reason, login, *, signin):
        assert not browser.gate_shown("b1")                                # (the app would refuse to hand this page over)
        return {"handed": True, "note": "n"}
    browser._gate_on["b1"] = time.time()
    r = _hand(app)
    assert one_window == ["alone"] and "not connected to" in r["note"]


def test_a_refused_hand_over_leaves_googles_refusal_noted(one_window):
    from bizbuilder import browser

    def app(*a, **kw):
        raise ValueError("no")
    browser._gate_on["b1"] = at = time.time()
    with pytest.raises(ValueError):
        _hand(app)
    assert browser._gate_on == {"b1": at} and not one_window


def test_every_page_handed_over_is_the_members_window(one_window):
    """Also one that a sign-in's step or a sign-up hands over, which is no command of a robot."""
    _hand(lambda *a, **kw: {"handed": True, "note": ""})
    assert one_window == ["take", "front"] and sb._lent == {"b1"}
    one_window.clear()
    _hand(lambda *a, **kw: {"handed": False, "deferred": True, "note": ""})
    assert not one_window
    r = _hand(lambda *a, **kw: {"handed": False, "deferred": True, "note": ""}, {"_window_signin": True})
    assert "--signin" in r["note"] and not one_window


def test_only_the_announced_element_takes_the_files():
    pressed = []
    el, other = SimpleNamespace(owner_frame=lambda: None), SimpleNamespace(owner_frame=lambda: None)
    sb.next_click(el, sb.Upload("#field", []))
    sb.press(other, lambda: pressed.append("other"))
    assert pressed == ["other"] and sb._at.next is None                    # (what was announced is not kept for a later click)


def test_a_sign_ups_robot_uploads_no_file_of_the_business(monkeypatch):
    from bizbuilder import agent_api
    monkeypatch.setattr(sb, "browser_of", lambda bid: {"id": "chrome", "name": "Google Chrome"})
    with pytest.raises(agent_api.Bad, match="--doc"):
        sb.robots_command(lambda ctx, body: {})({"business_id": "b1", "family": "register", "b": {}},
                                                {"cmd": "type", "args": {"selector": "#f", "text": "upload:plan.pdf"}})


def test_an_upload_that_reached_no_page_is_not_called_done(monkeypatch):
    from bizbuilder import agent_api
    monkeypatch.setattr(sb, "browser_of", lambda bid: {"id": "chrome", "name": "Google Chrome"})
    monkeypatch.setattr(sb, "files", lambda b, spec: [{"name": "plan.pdf", "buffer": b"x"}])
    with pytest.raises(agent_api.Bad, match="did not get the file"):
        sb.robots_command(lambda ctx, body: {"url": "x"})({"business_id": "b1", "b": {}},
                                                          {"cmd": "type", "args": {"selector": "#f", "text": "upload:plan.pdf"}})


def test_a_test_of_a_sign_in_runs_although_the_window_was_closed(monkeypatch):
    from bizbuilder import browser
    monkeypatch.setattr(sb, "_dead", {"b1"})
    for cmd in browser.VERIFY_CMDS:
        assert sb.command(lambda c, t, **a: {"did": c}, cmd, 5, {"business_id": "b1", "actor": "robot"}) == {"did": cmd}
