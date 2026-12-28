"""The small parts: the environment table, the bundle, first-start defaults, the robots' browser."""
import io
import json
import os
import pathlib
import platform
import sys
import threading
import zipfile

import pytest
from fastapi import FastAPI, Response
from fastapi.responses import StreamingResponse

from test_core_support import LINUX, PROFILES, App, fake_codex, hyperc, serve, start_business, until

from hcb_community import browser_setup, env, seeds, shared


def test_the_environment_table(tmp_path):
    e = {"HCB_HUB_URL": "http://hub", "ANTHROPIC_API_KEY": "x", "OPENAI_BASE_URL": "x", "CODEX_HOME": "x", "CLAUDECODE": "1",
         "DEEPSEEK_API_KEY": "x", "NO_PROXY": "corp.example,localhost", "HCB_EDITION": "cloud", "HCB_BIND": "0.0.0.0",
         "HCB_HUB_COMMANDS": "on", "HCB_BROWSER_LINK": "on", "HCB_BUILD_ID": "mine", "PATH": "/bin"}
    env.prepare(tmp_path / "h", tmp_path / "w", port=5, gateway_port=6, secret="s", environ=e)
    assert not {"ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME", "CLAUDECODE", "DEEPSEEK_API_KEY"} & set(e)
    assert (e["HCB_EDITION"], e["HCB_BIND"], e["HCB_PORT"], e["HCB_HUB_COMMANDS"]) == ("community", "127.0.0.1", "5", "off")
    assert e["HCB_BROWSER_LINK"] == "off"                                 # (the robots' browser is on this computer already)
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
