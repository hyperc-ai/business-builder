"""The small parts: the environment table, the bundle, first-start defaults, the robots' browser."""
import io
import json
import os
import pathlib
import platform
import subprocess
import sys
import threading
import time
import zipfile

import pytest
from fastapi import FastAPI, Response
from fastapi.responses import StreamingResponse

from test_core_support import LINUX, PROFILES, App, fake_codex, hyperc, serve, start_business, until

from hcb_community import browser_setup, env, seeds, shared


def test_the_environment_table(tmp_path):
    e = {"HCB_HUB_URL": "http://hub", "ANTHROPIC_API_KEY": "x", "OPENAI_BASE_URL": "x", "CODEX_HOME": "x", "CLAUDECODE": "1",
         "DEEPSEEK_API_KEY": "x", "NO_PROXY": "corp.example,localhost", "HCB_EDITION": "cloud", "HCB_BIND": "0.0.0.0",
         "HCB_HUB_COMMANDS": "on", "HCB_BROWSER_LINK": "on", "HCB_CONNECTIONS": "on", "HCB_BUILD_ID": "mine", "PATH": "/bin"}
    env.prepare(tmp_path / "h", tmp_path / "w", port=5, gateway_port=6, secret="s", environ=e)
    assert not {"ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "CLAUDECODE", "DEEPSEEK_API_KEY"} & set(e)
    assert (e["HCB_EDITION"], e["HCB_BIND"], e["HCB_PORT"], e["HCB_HUB_COMMANDS"]) == ("community", "127.0.0.1", "5", "off")
    assert e["HCB_BROWSER_LINK"] == "off"                                 # (the robots' browser is on this computer already)
    assert e["HCB_CONNECTIONS"] == "off"                                  # (no address on the web for a site's answer)
    assert e["P34_WS_DATAGW_URL"] == "http://127.0.0.1:6/s/datagw" and e["HCB_UGS_GATEWAY_PEERS"] == ""
    assert e["NO_PROXY"] == e["no_proxy"] == "corp.example,localhost,127.0.0.1"
    assert e["HCB_HUB_URL"] == "http://hub" and e["HCB_BUILD_ID"] == "mine"
    assert e["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / "h" / "browsers")


def test_the_bundle_names_only_what_is_there(tmp_path):
    (tmp_path / "codex").write_text("x")
    said = {"v": 1, "version": "9", "app_sha": "abc", "codex": "codex", "dsh": "dsh/none", "bwrap": None}
    (tmp_path / "runtime.json").write_text(json.dumps(said))
    e = {"HCB_COMMUNITY_RUNTIME": str(tmp_path)}
    assert env.bundle(e) == {"root": str(tmp_path), "version": "9", "app_sha": "abc", "codex": str(tmp_path / "codex")}
    env.prepare(tmp_path, tmp_path, port=1, gateway_port=2, secret="s", environ=e)
    assert e["HCB_CODEX_BIN"] == str(tmp_path / "codex") and "HCB_DSH_BIN" not in e
    e["HCB_CODEX_BIN"] = "/own/codex"
    env.prepare(tmp_path, tmp_path, port=1, gateway_port=2, secret="s", environ=e)
    assert e["HCB_CODEX_BIN"] == "/own/codex"                             # the member's choice wins
    (tmp_path / "runtime.json").write_text("{broken")
    assert env.bundle(e) == {}


@pytest.mark.parametrize("total_gb, free_gb, low", [(1000, 70, False), (1000, 14, True), (4000, 20, False),
                                                    (120, 8, True), (120, 12, False), (0, 0, None)])
def test_when_a_members_disk_counts_as_low(total_gb, free_gb, low):
    from bizbuilder import resources
    lines = seeds.disk_lines(total_gb * 1e9)
    if low is None:
        assert lines == {}
        return
    th = {**resources.DEFAULTS, **lines}
    row = {"total": total_gb * 1e9, "free": free_gb * 1e9, "pct_free": 100 * free_gb / total_gb}
    assert (resources.disk_level(row, th) != "ok") is low


def test_the_harness_is_the_one_that_is_there(tmp_path, monkeypatch):
    from bizbuilder import dsh_runner
    dsh = tmp_path / "dsh"
    monkeypatch.setattr(dsh_runner, "binary", lambda: str(dsh))
    assert seeds.harness() == "codex"
    dsh.write_text("#!/bin/sh\n")
    assert seeds.harness() == "codex" or sys.platform == "win32"           # there, but it cannot be started
    dsh.chmod(0o755)
    assert seeds.harness() == "dsh" and seeds.defaults()["telemetry"] is False


def test_a_browser_that_is_not_there_is_said(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "none"))
    s = browser_setup.state()
    assert s["state"] == "missing" and s["percent"] in (0, None) and s["words"]


def _archives(fast: threading.Event) -> FastAPI:
    """A download server with what Playwright's installer asks for: a browser that only knows its version, with 30 MB
    beside it, and the small helper. It sends the browser slowly until `fast` is set."""
    app = FastAPI()

    def archive(files: dict[str, bytes]) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
            for name, data in files.items():
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100755 << 16
                z.writestr(info, data)
        return out.getvalue()

    @app.get("/{path:path}")
    def get(path: str):
        if "ffmpeg" in path:
            data = archive({"ffmpeg-linux": b"#!/bin/sh\n"})
        elif path.endswith("chrome-headless-shell-linux64.zip"):
            data = archive({"chrome-headless-shell-linux64/chrome-headless-shell": b"#!/bin/sh\necho Fake 161\n",
                            "chrome-headless-shell-linux64/resources.pak": os.urandom(30 << 20)})
        else:
            return Response(status_code=404)

        def slowly():
            for i in range(0, len(data), 1 << 20):
                if len(data) > 1 << 20:
                    fast.wait(0.3)
                yield data[i:i + (1 << 20)]
        return StreamingResponse(slowly(), headers={"content-length": str(len(data))})
    return app


@pytest.mark.skipif(not (LINUX and platform.machine() == "x86_64"), reason="the archives are Linux x64's")
def test_the_browser_download(tmp_path, monkeypatch):
    fast = threading.Event()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "pw"))
    with serve(_archives(fast)) as host:
        monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", host)
        browser_setup.install()
        browser_setup.install()                                            # a second press changes nothing
        seen = until(lambda: (lambda s: s if s["percent"] > 0 else None)(browser_setup.state()), 40)
        assert seen["state"] == "installing" and 0 < seen["percent"] < 100
        browser_setup.stop()                                               # the app stops in the middle
        assert until(lambda: browser_setup.state()["state"] == "failed", 15) and browser_setup.installed() is None
        fast.set()
        browser_setup.install()
        assert until(lambda: browser_setup.state()["state"] == "ready", 60), browser_setup.state()
        assert browser_setup._program(browser_setup.installed()).name == "chrome-headless-shell"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "other"))
    monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", "http://127.0.0.1:9")
    browser_setup.install()
    s = until(lambda: (lambda s: s if s["state"] == "failed" else None)(browser_setup.state()), 90)
    assert s and "could not be installed" in s["words"] and "try again" in s["words"]
    monkeypatch.setitem(browser_setup._job, "error", None)


@pytest.mark.skipif(not (LINUX and browser_setup.installed()), reason="Playwright's browser is not on this computer")
@pytest.mark.parametrize("prefix", PROFILES)
def test_a_robot_uses_the_browser_with_its_sandbox_where_there_is_one(tmp_path, prefix):
    codex = fake_codex(tmp_path / "bin", '[ -e said ] || { hcb browser open "$HCB_URL/health" > saying 2>&1; mv saying said; }\n'
                                         "touch ready; sleep 60")
    with hyperc() as h, App(tmp_path, hyperc=h, prefix=prefix, env={"HCB_CODEX_BIN": str(codex)}) as a:
        folder = start_business(a)
        assert until(lambda: (folder / "ready").exists(), 60)
        assert '"status": 200' in (folder / "said").read_text(), (folder / "said").read_text()
        s, jail = a.state(), a.state()["isolation"]["mode"] == "jail"
        shells = [c for c in map(_command, os.listdir("/proc")) if str(tmp_path / "app") in c and "--type" not in c
                  and "headless" in c.split(" ")[0]]
        assert shells and all(("--no-sandbox" in c) is not jail for c in shells)
        assert s["browser"]["state"] == "ready" and ("sandbox" in s["browser"]["words"]) is not jail


class _Playwright:
    """Playwright's two ways to start Chromium, as the seams find them: what each was started with, or its refusal."""

    def __init__(self, *refuse: str):
        self.refuse, self.calls = list(refuse), []

    def _start(self, how, kw):
        self.calls.append((how, kw))
        if self.refuse:
            raise RuntimeError(self.refuse.pop(0))
        return how

    def launch_persistent_context(self, user_data_dir, *, headless=None, args=None, chromium_sandbox=None):
        return self._start("own", {"headless": headless, "args": args, "chromium_sandbox": chromium_sandbox})

    def launch(self, *, headless=None, args=None, chromium_sandbox=None):
        return self._start("test", {"headless": headless, "args": args, "chromium_sandbox": chromium_sandbox})


@pytest.mark.parametrize("name", ["launch_persistent_context", "launch"])
def test_every_way_the_app_starts_chromium_keeps_its_sandbox_and_says_when_it_is_missing(monkeypatch, name):
    """The robots' browser and the browser that tests a sign-in's steps (`BrowserType.launch`: no profile) alike."""
    from hcb_community import seams
    s = next(s for s in seams.SEAMS if s.where.endswith(f"BrowserType.{name}"))
    assert s.problem() is None                                             # (it fits the Playwright of this checkout)
    ours, folder = s.make(getattr(_Playwright, name)), (("profile",) if name != "launch" else ())
    monkeypatch.setitem(browser_setup._sandbox, "on", None)
    p = _Playwright()
    assert ours(p, *folder, headless=True, args=["--one"])
    assert p.calls[0][1] == {"headless": True, "args": ["--one"], "chromium_sandbox": True}
    # this system refuses the sandbox: once, then without — remembered, and said on the page
    p = _Playwright("No usable sandbox!")
    assert ours(p, *folder, headless=True, args=[])
    assert [c[1]["chromium_sandbox"] for c in p.calls] == [True, False] and browser_setup._sandbox["on"] is False
    p = _Playwright("BrowserType.launch: Executable doesn't exist at /somewhere/chrome")
    with pytest.raises(RuntimeError) as e:
        ours(p, *folder, headless=True, args=[])
    assert str(e.value) == browser_setup.WORDS["robot"]


def _command(pid: str) -> str:
    try:
        return pathlib.Path(f"/proc/{int(pid)}/cmdline").read_bytes().replace(b"\0", b" ").decode()
    except (OSError, ValueError):
        return ""


def test_the_reason_of_a_failed_download_is_the_error_not_its_stack(monkeypatch):
    said = ["Downloading Chrome Headless Shell 161", "Error: getaddrinfo EAI_AGAIN cdn.playwright.dev",
            "    at GetAddrInfoReqWrap.onlookupall (node:internal/dns/promises:101:17) {", "  errno: -3001,", "}",
            "Failed to install browsers", "Error: Failed to download Chrome Headless Shell 161, caused by",
            "Error: Download failure, code=1", "    at ChildProcess._handle.onexit (node:internal/child_process:324:12)"]
    code = f"import sys; print({chr(10).join(said)!r}); sys.exit(1)"
    monkeypatch.setattr(browser_setup, "_command", lambda: [sys.executable, "-c", code])
    why = browser_setup._download()
    assert "getaddrinfo EAI_AGAIN cdn.playwright.dev" in why and "   at " not in why and "node:" not in why


def test_a_file_that_cannot_be_read_now_is_not_a_damaged_one(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "base", lambda: tmp_path)
    monkeypatch.setattr(shared, "PATIENCE_S", (0, 0))
    shared.write_json("x.json", {"a": 1})
    real, fails = pathlib.Path.read_bytes, [0]

    def busy(self):                                                        # (a virus scanner, a backup, a sync program)
        fails[0] -= 1
        if fails[0] >= 0:
            raise PermissionError(13, "used by another program")
        return real(self)
    monkeypatch.setattr(pathlib.Path, "read_bytes", busy)
    fails[0] = 2
    assert shared.read_json("x.json", {}) == {"a": 1}                      # it waits a moment
    fails[0] = 99
    with pytest.raises(PermissionError):                                   # and never takes it for an empty one
        shared.read_json("x.json", {})
    fails[0] = 0
    assert shared.read_json("x.json", {}) == {"a": 1} and [p.name for p in tmp_path.iterdir()] == ["x.json"]
    (tmp_path / "x.json").write_text("{broken")
    assert shared.read_json("x.json", {"b": 2}) == {"b": 2}                # this one is damaged: set aside, not lost
    assert (tmp_path / "x.json.damaged").read_text() == "{broken" and shared.read_json("none.json", 7) == 7


def test_https_finds_its_roots_where_python_looks_in_the_wrong_place(tmp_path, monkeypatch):
    import ssl
    import types
    import certifi

    def put(e: dict) -> dict:
        env.tls_roots(e)
        return e
    paths = types.SimpleNamespace(cafile=None, capath=str(tmp_path), openssl_cafile="", openssl_capath="")
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: paths)
    monkeypatch.setattr(env, "CA_LISTS", (str(tmp_path / "bundle.pem"),))
    (tmp_path / "README").write_text("no roots")
    assert put({}) == {"SSL_CERT_FILE": certifi.where()}
    (tmp_path / "bundle.pem").write_text("the system's own list")
    assert put({}) == {"SSL_CERT_FILE": str(tmp_path / "bundle.pem")}
    for own in ({"SSL_CERT_FILE": "/mine"}, {"SSL_CERT_DIR": "/mine"}):
        assert put(dict(own)) == own
    (tmp_path / "0a1b2c3d.0").write_text("a root")
    assert put({}) == {}                                         # the usual case: nothing is changed
    paths.cafile, paths.capath = str(tmp_path / "bundle.pem"), None
    assert put({}) == {}


def test_a_python_whose_path_has_a_space(tmp_path, monkeypatch):
    import shlex
    import subprocess
    from hcb_community import seams
    there = tmp_path / "Business Builder.app"
    there.mkdir()
    (there / "python3").symlink_to(sys.executable)
    monkeypatch.setattr(sys, "executable", str(there / "python3"))
    home = tmp_path / "app"
    home.mkdir()
    monkeypatch.setattr(shared, "home", lambda: home)
    for _ in range(2):
        e = seams._python({"HCB_PYTHON": sys.executable})
        assert e["HCB_PYTHON"] == str(home / "python3") and [p.name for p in home.iterdir()] == ["python3"]
    r = subprocess.run("$HCB_PYTHON -c 'import sys; print(sys.argv[1:])' 'a b' c", shell=True, env={**os.environ, **e},
                       capture_output=True, text=True)
    assert r.stdout == "['a b', 'c']\n", r.stderr
    monkeypatch.setattr(shared, "home", lambda: tmp_path / "also a space")
    assert seams._python({"HCB_PYTHON": sys.executable}) == {"HCB_PYTHON": "python3"}
    assert seams._python({"HCB_PYTHON": shlex.quote("/usr/bin/python3")}) == {"HCB_PYTHON": "/usr/bin/python3"}


def test_what_the_app_says_of_licenses_and_of_who_pays(monkeypatch):
    from bizbuilder import account, app, db, robot_models, runtimes
    from hcb_community import models, seams
    db.init()
    tip = seams._tips(app.SETTINGS_TIPS)["telemetry"]["tip"]
    assert "License checks are answered" not in tip and "delete its businesses here" in tip
    assert tip[:40] == app.SETTINGS_TIPS["telemetry"]["tip"][:40] and app.SETTINGS_TIPS["telemetry"]["tip"] != tip
    asked = []
    usage = seams._hub_usage(lambda since: asked.append(since) or [])
    pays, signed_in = seams._pays(lambda: "HyperC credits"), seams._signed_in(lambda rid: (True, "your P34 key"))
    monkeypatch.setattr(models, "has_own", lambda: True)
    monkeypatch.setattr(account, "llm_provider", lambda: "hub")
    monkeypatch.setattr(account, "p34_key", lambda: None)
    assert usage(0) is None and not asked                                  # signed out: nothing goes to HyperC
    assert "your own accounts" in pays() and signed_in("hyperc") == (True, "your own models")
    monkeypatch.setattr(account, "p34_key", lambda: "test-" + "A" * 32)
    monkeypatch.setattr(robot_models, "install_model", lambda: "deepseek-flash")
    assert usage(0) == [] and pays() == "HyperC credits" and signed_in("hyperc") == (True, "your P34 key")


def test_a_step_may_take_half_of_the_memory():
    from bizbuilder import resources
    assert resources.DEFAULTS["ram_op_max_pct"] > 50 == seeds.defaults()["ram_op_max_pct"]


def test_a_bare_pytest_runs_the_hosted_tests_only(tmp_path):
    """Our conftest.py gives the process another home and takes the hosted tests' switches away."""
    import subprocess
    here = pathlib.Path(__file__).resolve().parents[1]
    for d in ("tests", "community/tests"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "community" / "conftest.py").write_text((here / "conftest.py").read_text())
    (tmp_path / "community" / "tests" / "conftest.py").write_text("print('OURS')\n")
    (tmp_path / "community" / "tests" / "test_ours.py").write_text("def test_ours(): pass\n")
    (tmp_path / "tests" / "test_hosted.py").write_text("def test_hosted(): pass\n")

    def run(*args, cwd=tmp_path):
        r = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-v", "-s", *args], cwd=cwd,
                           capture_output=True, text=True)
        return "test_ours PASSED" in r.stdout, "test_hosted PASSED" in r.stdout, "OURS" in r.stdout
    assert run() == run(".") == run(str(tmp_path)) == run("tests") == (False, True, False)
    assert run("community/tests") == run("community/tests/test_ours.py::test_ours") == (True, False, True)
    assert run(cwd=tmp_path / "community") == (True, False, True)


def test_the_package_never_imports_the_app_before_the_environment_is_set():
    import subprocess
    here = pathlib.Path(__file__).resolve().parents[1]
    code = ("import sys, hcb_community.host, hcb_community.isolation, hcb_community.seams, hcb_community.signin, "
            "hcb_community.datagw, hcb_community.gateway, hcb_community.seeds, hcb_community.browser_setup\n"
            "print([m for m in sys.modules if m.startswith('bizbuilder')])")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": f"{here}{os.pathsep}{here.parent}"})
    assert r.stdout.strip() == "[]", r.stdout + r.stderr


def test_a_full_disk_is_said():
    import asyncio
    import errno
    import sqlite3

    from hcb_community import routes
    app = FastAPI()
    routes.install(app)

    def answer(e: Exception):
        kind = next(k for k in type(e).__mro__ if k in app.exception_handlers)
        return asyncio.run(app.exception_handlers[kind](None, e))
    for e in (OSError(errno.ENOSPC, "No space left on device"), sqlite3.OperationalError("database or disk is full")):
        r = answer(e)
        assert r.status_code == 507 and b"Your disk is full" in r.body
    for e in (PermissionError(errno.EACCES, "no"), sqlite3.OperationalError("database is locked")):
        with pytest.raises(type(e)):
            answer(e)


def test_the_company_details_say_what_robots_can_read_here(monkeypatch):
    from bizbuilder import identity
    from hcb_community import isolation, seams
    s = next(s for s in seams.SEAMS if s.where == "identity.closed_space")
    monkeypatch.setattr(identity, "closed_space", s.make(identity.closed_space))
    for mode, says in (("jail", False), ("none", True)):
        monkeypatch.setitem(isolation._state, "mode", mode)
        assert (identity.WORDS["open_computer"] in identity.notices()) is says, mode
        assert identity.notices()[0] == identity.WORDS["stored"]


def test_a_registration_waits_until_the_robots_browser_is_there(monkeypatch):
    from bizbuilder import browser
    from hcb_community import seams
    s = next(s for s in seams.SEAMS if s.where == "browser.local_installed")
    monkeypatch.setattr(browser, "local_installed", s.make(browser.local_installed))
    for there in (None, "/browsers/chromium-1/chrome"):
        monkeypatch.setattr(browser_setup, "installed", lambda there=there: there)
        assert browser.local_installed() is bool(there)


def test_a_full_disk_asks_without_a_bigger_plan():
    from bizbuilder import resources
    from hcb_community import seams
    s = next(s for s in seams.SEAMS if s.where == "resources.OPTIONS")
    assert s.make(resources.OPTIONS) == ["Delete a market", "Pause a market", "Free disk space"]


def test_a_name_may_stand_in_the_seam_table_once(monkeypatch):
    from hcb_community import seams
    names = [s.where for s in seams.SEAMS]
    assert len(names) == len(set(names))
    monkeypatch.setattr(seams, "_applied", False)
    monkeypatch.setattr(seams, "SEAMS", (*seams.SEAMS, seams.SEAMS[0]))
    with pytest.raises(seams.SeamError, match="stands in the table twice"):
        seams.apply()


def test_a_robots_start_is_changed_where_the_app_calls_it():
    """The app keeps each agent's functions in a table: a replaced module function would change nothing."""
    from bizbuilder import runtimes
    from hcb_community import seams
    s = next(s for s in seams.SEAMS if s.where == "runtimes._REGISTRY[hyperc].prepare")
    owner, attr = s.find()
    assert owner is runtimes.get("hyperc") and attr == "prepare" and s.problem() is None


# ---- what other systems have instead of Linux's own signs -------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="Windows answers for /proc itself (winposix)")
@pytest.mark.parametrize("tag", [None, "t-77"])
def test_a_browser_that_hangs_is_found_without_proc(monkeypatch, tag):
    """What the app's own function finds in /proc, ours finds with ps: the browser and all below it, and no other's."""
    from bizbuilder import browser, config
    from hcb_community import systems
    mark = f"{browser.VERIFY_FLAG}={tag}" if tag else f"--user-data-dir={config.HOME / 'browser' / 'b77'}"
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '--type=renderer']); time.sleep(60)"
    ours = subprocess.Popen([sys.executable, "-c", code, mark], start_new_session=True)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--user-data-dir=/elsewhere"])
    try:
        monkeypatch.setattr(systems, "MAC", True)
        find = systems.chromium(lambda *_a: 1 / 0)
        end = time.monotonic() + 20
        while not (got := find("b77", tag))[1] and time.monotonic() < end:
            time.sleep(0.1)
        assert got[0] == [ours.pid] and len(got[1]) == 1 and "--type=renderer" in next(iter(got[1].values()))
        if os.path.isdir("/proc/self"):
            assert getattr(browser._chromium, "__wrapped__", browser._chromium)("b77", tag) == got
    finally:
        os.killpg(ours.pid, 9)
        other.kill()
        ours.wait()
        other.wait()


def test_a_windows_name_cannot_lead_out_of_the_business_folder(monkeypatch, tmp_path):
    from bizbuilder import images
    from hcb_community import systems
    (tmp_path / "proof.eml").write_bytes(b"yes")
    read = systems.read_inside(images.read_inside)
    monkeypatch.setattr(systems, "WINDOWS", True)
    for name in ("\\Users\\A\\agent.token", "/Users/A/agent.token", "D:letter.eml", "C:"):
        with pytest.raises(images.Invalid):
            read({"folder": str(tmp_path)}, name, 100)
    assert read({"folder": str(tmp_path)}, "proof.eml", 100) == b"yes"


def test_file_modes_are_no_finding_on_windows(monkeypatch):
    from bizbuilder import browser
    from hcb_community import systems
    details = [{"check": "identity_folder", "fix": "closed"}, {"check": "identity_folder", "fix": "look at it"}, {"check": "identity_files", "fix": "closed"}]
    stored = [{"problem": browser.WORDS["storage_mode"]}, {"problem": browser.WORDS["storage_bad"]}]
    for windows, n, m in ((True, 2, 1), (False, 3, 2)):
        monkeypatch.setattr(systems, "WINDOWS", windows)
        assert len(systems.details_review(lambda now, fix=True: details)(1.0)) == n
        assert len(systems.storage_review(lambda bid, apply: stored)("b1", True)) == m


def test_the_browser_is_not_said_to_be_on_hypercs_server():
    from bizbuilder import signin
    from hcb_community import seams
    words = seams._signin_words(dict(signin.WORDS))
    assert not [k for k, v in words.items() if isinstance(v, str) and ("our server" in v or "on a server" in v)]
    assert "a robot drives it" in words["google_gate"]


def test_the_owners_details_are_said_to_be_on_this_computer():
    from bizbuilder import identity, registration_consent, registration_run
    from hcb_community import systems
    said = []
    for m in (identity, registration_consent, registration_run):
        app = dict(m.WORDS)
        words = systems.here_words(dict(app))
        assert words.keys() == app.keys()
        said += [k for k in app if words[k] != app[k]]
        assert not [k for k, v in words.items() if isinstance(v, str) and ("workspace" in v.lower() or "computer can be off" in v)]
    assert {"stored", "doc_delete_ask", "e_disk", "e_disk_full", "agree_stored", "place_cloud_tip"} <= set(said)


def test_what_the_readme_promises_stays_the_members(monkeypatch):
    """CAPTCHAs, sign-ups, identity checks and payments (the hosted app lets its robots try them)."""
    import copy

    from bizbuilder import autopay, cloud_browser, config, registration_run, safety
    from hcb_community import members_own as mo, seeds
    monkeypatch.setattr(safety, "regulated_authorized", lambda: False)
    monkeypatch.setattr(safety, "regulated_since", lambda: None)
    said = mo._texts([mo.say(copy.deepcopy(autopay.WORDS)), mo.say(copy.deepcopy(autopay.SWITCH)), mo.say(copy.deepcopy(cloud_browser.WORDS)),
                      mo._answer(safety.attestation)()])
    assert not [theirs for theirs, _ in mo.SAID if theirs in said]
    assert all(ours in said for _, ours in mo.SAID)
    text = mo._signup_manual(registration_run.manual)()
    assert mo.LEAVES in text and mo.TRIES not in text
    assert seeds.defaults()["cloud_browser_captchas"] is False and "cloud_browser_captchas" in config.DEFAULT_SETTINGS


def test_robots_and_sign_up_agents_stay_out_of_payment_sites(monkeypatch):
    from bizbuilder import browser, registration_consent
    from hcb_community import members_own as mo
    hosts, = [s for s in mo.SEAMS if s.where == "browser.PAYMENT_HOSTS"]
    monkeypatch.setattr(browser, "PAYMENT_HOSTS", hosts.make(browser.PAYMENT_HOSTS))
    assert browser.payment_host("checkout.stripe.com") and registration_consent.never("dashboard.stripe.com") == "payment"
    assert not browser.payment_host("example.com")
