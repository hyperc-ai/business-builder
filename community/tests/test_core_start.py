"""The process contract (DESIGN.md section 3), with real processes: what the desktop hears, and how the app ends."""
import json
import os
import re
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import textwrap
import time

import httpx
import pytest

from conftest import COMMUNITY, ROOT
from test_core_support import PROFILES, App, alive, fake_codex, hyperc, linux_only, start_business, until

from hcb_community import VERSION, host


def test_a_start_says_one_line_and_closing_stdin_ends_it(tmp_path):
    with App(tmp_path) as a:
        assert a.word == "HCB_READY", a.said
        port = a.first["port"]
        assert a.first == {"v": 1, "port": port, "url": f"http://127.0.0.1:{port}/", "pid": a.p.pid,
                           "version": VERSION, "home": str(a.home)}
        assert a.http.get("/health").json()["ok"] is True
        page = a.http.get("/").text
        assert page.index('href="community/web/community.css"') < page.index("</head>")
        assert page.index('src="community/web/community.js"') < page.index("</head>")
        assert page.count('rel="icon"') == 1 and "%3Ccircle" in page                  # our own mark, not the hosted app's H
        s = a.state()
        assert (s["version"], s["signed_in"], s["account"], s["welcome"]) == (VERSION, False, None, {"done": False})
        assert s["privacy"] == {"telemetry": False, "improvements_send": False, "auto_escalate": False}
        assert {"share_app", "publish_service", "achievements"} <= set(s["hidden"])
        kept = json.loads((a.home / "community" / "ports.json").read_text())
        assert kept["app"] == port and kept["gateway"] != port
        code, took = a.stop()
        assert code == 0 and took < 25
        assert len(a.lines) == 1                                  # nothing else ever went to stdout
        assert "stopped" in (a.home / "logs" / "community.log").read_text()
        assert stat.S_IMODE((a.home / "logs" / "community.log").stat().st_mode) == 0o600
    with App(tmp_path) as b:                                      # the same ports as last time
        assert b.first["port"] == port
        assert json.loads((b.home / "community" / "ports.json").read_text()) == kept


def test_a_second_start_with_the_same_folder_is_refused(tmp_path):
    with App(tmp_path) as a:
        t = time.monotonic()
        with App(tmp_path) as b:
            assert b.word == "HCB_FAILED" and b.first["code"] == "already_running"
            assert str(a.home) in b.first["message"]
            assert b.exit()[0] == 3
        assert time.monotonic() - t < 10
        assert a.http.get("/health").status_code == 200


def test_an_app_started_another_way_holds_the_folder_too(tmp_path):
    (tmp_path / "app").mkdir()
    lock = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time; f=open(sys.argv[1],'a+');"
                             "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); time.sleep(60)",
                             str(tmp_path / "app" / "app.lock")], stdout=subprocess.PIPE)
    try:
        lock.stdout.readline()
        with App(tmp_path) as a:
            assert (a.word, a.first["code"]) == ("HCB_FAILED", "already_running")
            assert a.exit()[0] == 3
    finally:
        lock.kill()
        lock.wait()


def test_a_named_port_that_is_taken_is_said_and_an_old_one_is_replaced(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        taken = s.getsockname()[1]
        with App(tmp_path, "--port", str(taken)) as a:
            assert (a.word, a.first["code"]) == ("HCB_FAILED", "port") and str(taken) in a.first["message"]
            assert a.exit()[0] == 3
        (tmp_path / "app" / "community" / "ports.json").write_text(json.dumps({"app": taken, "gateway": taken}))
        with App(tmp_path) as b:                                  # last time's port, taken by another program meanwhile
            assert b.word == "HCB_READY" and b.first["port"] != taken


def test_a_port_that_is_taken_while_the_app_loads_is_replaced(tmp_path):
    code = textwrap.dedent("""
        import socket
        from hcb_community import host
        choose, other = host.choose_ports, socket.socket()
        def chosen(asked):
            port, listener = choose(asked)
            other.bind(("127.0.0.1", port))                       # another program, after we looked
            other.listen()
            return port, listener
        host.choose_ports = chosen
        host.main()""")
    with App(tmp_path, code=code) as a:
        assert a.word == "HCB_READY", a.said
        port = a.first["port"]
        assert "was taken meanwhile" in a.said and a.http.get("/health").json()["ok"] is True
        assert a.first["url"] == f"http://127.0.0.1:{port}/"
        assert json.loads((a.home / "community" / "ports.json").read_text())["app"] == port
        assert a.stop()[0] == 0


def test_no_page_may_be_shown_inside_another_one(tmp_path):
    with hyperc() as h, App(tmp_path, hyperc=h) as a:
        for path in ("/", "/community/signed-in?code=x&state=y"):
            r = httpx.get(a.url + path, trust_env=False)
            assert "html" in r.headers["content-type"], path
            assert r.headers["x-frame-options"] == "DENY", path
            assert "frame-ancestors 'none'" in ", ".join(r.headers.get_list("content-security-policy")), path
        assert "x-frame-options" not in httpx.get(f"{a.url}/health", trust_env=False).headers


def test_the_pages_scripts_are_scripts_whatever_the_system_says(tmp_path):
    """On Windows any program can have told the system that .js is text/plain; a browser then runs none of them."""
    code = textwrap.dedent("""
        import mimetypes
        mimetypes.init()
        for ext in (".js", ".css", ".svg"): mimetypes.add_type("text/plain", ext)
        from hcb_community import host
        host.main()""")
    with App(tmp_path, code=code) as a:
        page = a.http.get("/").text
        for ext, kind in ((".js", "text/javascript"), (".css", "text/css")):
            names = re.findall(rf'(?:src|href)="([^"]+{re.escape(ext)})[?"]', page)
            assert len(names) > 1, ext                            # the app's own and ours
            for name in names:
                assert a.http.get("/" + name.lstrip("/")).headers["content-type"].startswith(kind), name


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="root can write everywhere")
def test_a_folder_that_cannot_be_written_is_said(tmp_path):
    (tmp_path / "locked").mkdir(mode=0o500)
    with App(tmp_path, "--home", str(tmp_path / "locked" / "app")) as a:
        assert (a.word, a.first["code"]) == ("HCB_FAILED", "home") and "locked" in a.first["message"]
        assert a.exit()[0] == 3


def test_a_damaged_database_is_said(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "state.db").write_bytes(b"not a database " * 1000)
    with App(tmp_path) as a:
        assert (a.word, a.first["code"]) == ("HCB_FAILED", "home") and "database" in a.first["message"]
        assert a.exit()[0] == 3
    assert (tmp_path / "app" / "state.db").read_bytes().startswith(b"not a database")


def test_a_seam_that_does_not_fit_stops_the_start(tmp_path):
    code = textwrap.dedent("""
        from hcb_community import host, seams
        seams.SEAMS = (*seams.SEAMS, seams.Seam("codex_runner.no_such_name", "", lambda app: app, "a test"))
        host.main()""")
    with App(tmp_path, code=code) as a:
        assert (a.word, a.first["code"]) == ("HCB_FAILED", "seam") and "no_such_name" in a.first["message"]
        assert a.exit()[0] == 3


def test_a_missing_part_of_the_package_fails_loudly(tmp_path):
    code = "import sys; sys.modules['hcb_community.models.router'] = None\nfrom hcb_community import host; host.main()"
    with App(tmp_path, code=code) as a:
        assert (a.word, a.first["code"]) == ("HCB_FAILED", "internal")
        assert a.exit()[0] == 3
    assert "Traceback" in a.said


@pytest.mark.skipif(sys.platform == "win32", reason="signals")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_is_a_clean_stop(tmp_path, sig):
    with App(tmp_path) as a:
        a.p.send_signal(sig)
        assert a.exit()[0] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="signals")
@pytest.mark.parametrize("after", [0.3, 1.0])
def test_a_stop_while_it_starts(tmp_path, after):
    with App(tmp_path, wait=0) as a:
        until(lambda: (tmp_path / "app").exists())
        time.sleep(after)
        code, took = a.stop()
        assert code == 0 and took < 25
        assert all(not x.startswith("HCB_FAILED") for x in a.lines)


def test_a_stop_that_hangs_is_ended(tmp_path):
    code = textwrap.dedent("""
        import time
        from hcb_community import host
        load = host._load
        def _load(*a):
            load(*a)
            from bizbuilder import codex_runner
            codex_runner.stop_all = lambda *a, **k: time.sleep(600)
        host._load = _load
        host.main()""")
    with App(tmp_path, code=code) as a:
        assert a.word == "HCB_READY", a.said
        code, took = a.stop()
        assert code == 0 and 10 < took < 25, (code, took)
        assert "took too long" in a.said


def test_the_log_never_fails_the_app(tmp_path):
    class Gone:
        def write(self, _text): raise BrokenPipeError
        def flush(self): raise ValueError("closed")
    p = tmp_path / "logs" / "community.log"
    log = host.Log(Gone(), p)
    print("one", file=log, flush=True)
    log.write("x" * host.LOG_MAX)
    log.write("two\n")
    assert p.read_text() == "two\n" and p.with_suffix(".log.1").stat().st_size > host.LOG_MAX
    assert host.Log(None, tmp_path / "logs" / "community.log" / "no-folder").write("lost") == 4


@linux_only
def test_the_app_ends_when_the_desktop_was_killed(tmp_path):
    parent = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import sys, time, pathlib
        sys.path[:0] = [{str(COMMUNITY / 'tests')!r}, {str(ROOT)!r}, {str(COMMUNITY)!r}]
        import test_core_support as s
        a = s.App(pathlib.Path({str(tmp_path)!r}))
        print(a.first["pid"], a.first["port"], flush=True)
        time.sleep(600)""")], stdout=subprocess.PIPE, text=True)
    try:
        pid, port = map(int, parent.stdout.readline().split())
        assert httpx.get(f"http://127.0.0.1:{port}/health", trust_env=False).status_code == 200
    finally:
        parent.kill()                                             # SIGKILL: it cannot say goodbye
        parent.wait()
    assert until(lambda: not alive(pid), 25)


ROBOT = """trap '' TERM
echo $$ > robot.pid
(setsid sh -c 'echo $$ > "$0"; trap "" TERM; exec sleep 5000' "$PWD/away.pid" > /dev/null 2>&1 &)
sleep 4000 & echo $! > child.pid
touch started
while true; do sleep 1; done"""


def _robot_pids(folder) -> list[int]:
    until(lambda: (folder / "started").exists() and (folder / "away.pid").exists() and (folder / "child.pid").exists(), 40)
    return [int((folder / n).read_text()) for n in ("robot.pid", "away.pid", "child.pid")]


@linux_only
@pytest.mark.parametrize("prefix", PROFILES)
def test_nothing_survives_a_stop_while_a_robot_runs(tmp_path, prefix):
    codex = fake_codex(tmp_path / "bin", ROBOT)
    with hyperc() as h, App(tmp_path, hyperc=h, prefix=prefix, env={"HCB_CODEX_BIN": str(codex)}) as a:
        pids = _robot_pids(start_business(a))
        assert all(alive(p) for p in pids)
        code, took = a.stop()
        assert code == 0 and took < 25
        assert not [p for p in pids if alive(p)]                  # already gone, not "soon"


@linux_only
@pytest.mark.parametrize("prefix", PROFILES)
def test_nothing_survives_the_app_itself_being_killed(tmp_path, prefix):
    codex = fake_codex(tmp_path / "bin", ROBOT)
    with hyperc() as h, App(tmp_path, hyperc=h, prefix=prefix, env={"HCB_CODEX_BIN": str(codex)}) as a:
        pids = _robot_pids(start_business(a))
        assert all(alive(p) for p in pids)
        a.p.kill()
        a.p.wait()
        assert until(lambda: not [p for p in pids if alive(p)], 15)
        with App(tmp_path, hyperc=h, env={"HCB_CODEX_BIN": str(codex)}) as b:       # and the folder is free again
            assert b.word == "HCB_READY"


def test_smoke_looks_at_a_scratch_home_and_leaves_nothing(tmp_path):
    env = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{COMMUNITY}", "TMPDIR": str(tmp_path), "HOME": str(tmp_path)}
    env = {k: v for k, v in env.items() if k not in ("HCB_HOME", "HCB_WORKDIR")}
    r = subprocess.run([sys.executable, "-X", "utf8", "-m", "hcb_community", "--smoke"], env=env, timeout=90,
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    word, _, doc = r.stdout.strip().partition(" ")
    assert word == "HCB_SMOKE" and json.loads(doc)["ok"] is True
    assert not list(tmp_path.glob("hcb-smoke-*")) and not (tmp_path / ".hyperc-business").exists()


def test_the_privacy_choices_are_written_once(tmp_path):
    with App(tmp_path) as a:
        assert a.state()["welcome"] == {"done": False} and a.state()["share"]["switch"] == "off"
        assert httpx.post(f"{a.url}/api/community/welcome", json={}, trust_env=False).status_code == 403   # another page
        assert a.post("/api/community/welcome").json()["welcome"] == {"done": True}
        a.http.headers["X-HCB-Client"] = "app"
        assert a.post("/api/settings", {"telemetry": True, "auto_escalate": True}).status_code == 200      # (an earlier version's choice)
        a.stop()
    with App(tmp_path) as b:                                      # a later start does not touch them
        assert b.state()["privacy"] == {"telemetry": True, "improvements_send": False, "auto_escalate": True}
        assert b.state()["share"]["switch"] == "part" and b.state()["welcome"] == {"done": True}
        b.stop()
    with sqlite3.connect(tmp_path / "app" / "state.db") as c:
        rows = dict(c.execute("SELECT key, value FROM settings WHERE key IN ('telemetry', 'auto_escalate')"))
        assert rows == {"telemetry": "true", "auto_escalate": "true"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such limit")
@pytest.mark.parametrize("system, hard, then", [("darwin", 4096, 4096), ("darwin", 700, 700), ("linux", 4096, 256)])
def test_a_mac_gets_more_than_its_256_open_files(system, hard, then):
    code = (f"import resource, subprocess, sys; resource.setrlimit(resource.RLIMIT_NOFILE, (256, {hard}))\n"
            f"from hcb_community import host; own = sys.platform; sys.platform = {system!r}; host.open_files(); sys.platform = own\n"
            "print(resource.getrlimit(resource.RLIMIT_NOFILE)[0], subprocess.check_output(['sh', '-c', 'ulimit -n'], text=True))")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
    assert r.stdout.split() == [str(then)] * 2, r.stderr
