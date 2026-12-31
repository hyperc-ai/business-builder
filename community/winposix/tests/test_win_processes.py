"""Processes, groups, signals and shell commands as the app uses them on Linux."""
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def gone(pid, within=5.0):
    until = time.monotonic() + within
    while time.monotonic() < until:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def wait_for(path, within=15.0):
    until = time.monotonic() + within
    while time.monotonic() < until:
        try:
            text = open(path).read()
            if text.endswith("\n"):
                return text
        except OSError:
            pass
        time.sleep(0.05)
    raise AssertionError(f"{path} was not written")


# ---- shell commands

@pytest.mark.parametrize("command, out", [
    ("echo hi | tr a-z A-Z", "HI\n"),
    ("cat <<'EOF'\n$HOME \"q\" 'q' \\ * {a,b} `x` $(y)\n  tab\there\nEOF", "$HOME \"q\" 'q' \\ * {a,b} `x` $(y)\n  tab\there\n"),
    ("for i in 1 2 3; do echo -n $i; done; echo", "123\n"),
    ("printf '%s\\n' \"C:\\\\Users\\\\x\" 'a\\\\b' '\\'", "C:\\Users\\x\na\\\\b\n\\\n"),
    ("echo $'\\xc3\\xa9' é Ω 名", "é é Ω 名\n"),
    ("echo ${HCB_SHELL-none}; bash -c 'echo ${HCB_SHELL-none}'", "none\nnone\n"),
    ("set -o pipefail; false | true; echo $?", "1\n"),
    ("which python3 hcb pwsh >/dev/null && echo found", "found\n"),
    ("echo '{\"a\": [1, \"/v1/x\"]}' | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"a\"][1])'", "/v1/x\n"),
])
def test_commands_run_in_bash(command, out):
    r = subprocess.run(command, shell=True, capture_output=True, text=True)
    assert (r.stdout, r.returncode) == (out, 0), r.stderr
    r = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
    assert r.stdout == out
    r = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True)
    assert r.stdout == out


@pytest.mark.parametrize("size", [100, 8000, 9000, 31000, 33000, 200_000])
def test_a_long_command_arrives_whole(size):
    r = subprocess.run("cat <<'EOF' | wc -c\n" + "x" * size + "\nEOF", shell=True, capture_output=True, text=True)
    assert r.stdout.strip() == str(size + 1), r.stderr


ARGS = ["", "a b", 'say "hi"', "it's", "back\\slash", "end\\", 'both\\"', "*", "*.py", "{a,b}", "~", "$HOME", "`x`", "a\nb",
        "C:\\x\\y", 'C:\\x "y"', "é 名", "-n", "--x=y z", "%PATH%", "^", "&", "|", "<", ">", "!", "#", ";", "x" * 9000]


def test_arguments_arrive_as_they_are():
    show = "import sys, json; print(json.dumps(sys.argv[1:]))"
    import json
    for start in ([sys.executable, "-c", show], ["bash", "-c", 'python3 -c "$0" "$@"', show],
                  ["env", sys.executable, "-c", show]):
        args = [a for a in ARGS if len(a) < 5000] if start[0] == "bash" else ARGS
        r = subprocess.run([*start, *args], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        got = json.loads(r.stdout)
        assert [(a, b) for a, b in zip(args, got) if a != b] == [] and len(got) == len(args), start[0]


def test_bash_gets_its_own_arguments():
    for a in ARGS:
        r = subprocess.run(["printf", "%s", a], capture_output=True)
        assert r.stdout.decode() == a


def test_scripts_run_by_their_first_line(tmp_path):
    (tmp_path / "s").write_text("#!/usr/bin/env bash\necho bash $1 $BASH_VERSION\n")
    (tmp_path / "p.py").write_text("#!/usr/bin/env python3\nimport sys; print('py', sys.argv[1])\n")
    assert subprocess.check_output([tmp_path / "s", "x"], text=True).startswith("bash x 5")
    assert subprocess.check_output([tmp_path / "p.py", "x"], text=True) == "py x\n"
    assert subprocess.check_output("./s y; ./p.py z", shell=True, cwd=tmp_path, text=True).splitlines()[1] == "py z"


def test_python_runs_a_script_in_tmp():
    p = f"/tmp/hcb-test-{os.getpid()}.py"
    open(p, "w").write("import sys, os; print(sys.argv[1], __file__.endswith('.py'), os.path.exists(sys.argv[1]))\n")
    try:
        assert subprocess.check_output(["python3", p, p], text=True).split()[1:] == ["True", "True"]
        assert subprocess.check_output(f"python3 {p} {p}", shell=True, text=True).split()[1:] == ["True", "True"]
    finally:
        os.unlink(p)


def test_a_missing_program_is_file_not_found(tmp_path):
    for name in ("no-such-program-x", "/usr/bin/no-such-program-x", str(tmp_path / "nope")):
        with pytest.raises(FileNotFoundError):
            subprocess.run([name])
    assert subprocess.run("no-such-program-x", shell=True, capture_output=True).returncode == 127


def test_the_environment_a_child_gets():
    r = subprocess.run([sys.executable, "-c", "import os, json; print(json.dumps(dict(os.environ)))"], capture_output=True,
                       text=True, env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "C:/some where", "TMPDIR": "C:/t", "X": "1"})
    import json
    e = {k.upper(): v for k, v in json.loads(r.stdout).items()}
    assert e["SYSTEMROOT"] and e["COMSPEC"] and e["X"] == "1" and e["PYTHONUTF8"] == "1"
    assert e["USERPROFILE"] == "C:\\some where" and e["TMPDIR"] == "C:/t" and e["TMP"] == os.environ["TMP"]
    first = e["PATH"].split(";")
    assert first[0].endswith("winposix\\bin") and os.path.samefile(first[1], os.path.dirname(sys.executable))
    assert e["PATH"].lower().endswith("windows") and "usr/local" not in e["PATH"]


def test_output_goes_where_ours_goes():
    """Without a console, as the app and its children run: what a child of a child prints is not lost."""
    code = ("import os, subprocess, sys\nsubprocess.run(['echo', 'one'])\nsubprocess.run([sys.executable, '-c', 'print(2)'])\n"
            "print(os.system('echo three | cat; exit 5'), flush=True)\nprint(os.popen('echo four').read(), end='')")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, creationflags=0x08000000)
    assert r.stdout.split() == ["one", "2", "three", "1280", "four"], r.stderr


# ---- groups and signals

def test_a_group_ends_with_everything_in_it(tmp_path):
    p = subprocess.Popen(f"(python3 -c 'import time; time.sleep(60)' & echo $! >/dev/null; python3 -c 'import os; print(os.getpid())"
                         f"' > {tmp_path}/inner; sleep 60)", shell=True, start_new_session=True)
    wait_for(tmp_path / "inner")
    from winposix import procs, win
    inside = win.job_pids(procs._jobs[p.pid])
    assert len(inside) >= 3
    assert os.getpgid(p.pid) == p.pid
    assert {procs.group_of(x) for x in win.job_pids(procs._jobs[p.pid])} == {p.pid}
    assert os.getpgid(0) != p.pid
    os.killpg(p.pid, 0)
    os.killpg(p.pid, signal.SIGKILL)
    assert p.wait(10) == -9
    assert all(gone(x) for x in inside)
    with pytest.raises(ProcessLookupError):
        os.killpg(p.pid, 0)


def test_a_new_group_never_joins_an_old_one(monkeypatch):
    """Windows gives a number again while programs of the group that had it still run."""
    from winposix import procs, win
    old, name = win.make_job("Local\\hcb-test-old"), procs.job_name
    with pytest.raises(FileExistsError):
        win.make_job("Local\\hcb-test-old")
    first = []
    monkeypatch.setattr(procs, "job_name", lambda pid: name(pid) if first or first.append(pid) else "Local\\hcb-test-old")
    p = subprocess.Popen(SLEEP, start_new_session=True)
    try:
        assert len(first) == 1 and p.pid != first[0] and gone(first[0])
        assert win.job_active(old) == 0 and p.pid in win.job_pids(procs._jobs[p.pid])
    finally:
        os.killpg(p.pid, 9)
        assert p.wait(10) == -9
        win.CloseHandle(old)


def test_term_reaches_a_handler_and_ends_the_others(tmp_path):
    code = ("import signal, sys, time\n"
            "def bye(*a): open(sys.argv[1], 'w').write('bye\\n'); sys.exit(7)\n"
            "signal.signal(signal.SIGTERM, bye); signal.siginterrupt(signal.SIGTERM, False)\n"      # (codex_runner's own)
            "open(sys.argv[2], 'w').write('up\\n')\n"
            "time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "bye"), str(tmp_path / "up")], start_new_session=True)
    wait_for(tmp_path / "up")
    t = time.monotonic()
    os.kill(p.pid, signal.SIGTERM)
    assert p.wait(10) == 7 and time.monotonic() - t < 3 and wait_for(tmp_path / "bye") == "bye\n"
    q = subprocess.Popen(SLEEP, start_new_session=True)
    time.sleep(0.3)
    os.killpg(q.pid, signal.SIGTERM)
    assert q.wait(10) == -15
    r = subprocess.Popen("sleep 60", shell=True, start_new_session=True)
    os.killpg(r.pid, signal.SIGTERM)
    assert r.wait(10) == -15
    s = subprocess.Popen(SLEEP)
    s.terminate()
    assert s.wait(10) in (-15, 1)
    s = subprocess.Popen(SLEEP)
    s.kill()
    assert s.wait(10) in (-9, 1)


@pytest.mark.parametrize("wait", ["ev.wait(30)", "time.sleep(30)", "subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'])",
                                  "threading.Thread(target=ev.wait, args=(30,)).start() or ev.wait(30)", "while not ev.is_set(): pass"])
def test_a_handler_runs_whatever_the_main_thread_does(tmp_path, wait):
    """exit_child.py waits on an Event that its SIGTERM handler sets."""
    code = ("import signal, sys, time, threading, subprocess, os\n"
            "ev = threading.Event()\n"
            "def term(*a): open(sys.argv[1], 'a').write('got\\n'); ev.set(); threading.Timer(0.2, os._exit, (5,)).start()\n"
            f"signal.signal(signal.SIGTERM, term); open(sys.argv[2], 'w').write('up\\n')\n{wait}\ntime.sleep(5)")
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "got"), str(tmp_path / "up")], start_new_session=True)
    wait_for(tmp_path / "up")
    t = time.monotonic()
    os.kill(p.pid, signal.SIGTERM)
    assert p.wait(10) == 5 and open(tmp_path / "got").read() == "got\n"
    assert time.monotonic() - t < 3


def test_a_handler_that_raises_ends_the_main_thread(tmp_path):
    """hcb_community's own handler raises, wherever the main thread is."""
    code = ("import signal, sys, threading\nclass Stopped(BaseException): pass\n"
            "def leave(*a): raise Stopped\n"
            "signal.signal(signal.SIGTERM, leave)\n"
            "threading.Timer(0.3, lambda: __import__('os').kill(__import__('os').getpid(), 15)).start()\n"
            "try:\n  while True: threading.Event().wait(2)\nexcept Stopped: print('stopped', flush=True)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert (r.stdout, r.returncode) == ("stopped\n", 0), r.stderr


def test_usr1_and_alarm(tmp_path):
    code = ("import signal, sys, time, threading\n"
            "got = threading.Event(); signal.signal(signal.SIGUSR1, lambda *a: got.set())\n"
            "open(sys.argv[1], 'w').write('up\\n'); assert got.wait(20)\n"
            "class Late(Exception): pass\n"
            "def late(*a): raise Late\n"
            "signal.signal(signal.SIGALRM, late); signal.setitimer(signal.ITIMER_REAL, 0.3)\n"
            "try: time.sleep(20); print('slept')\nexcept Late: print('late')\n"
            "signal.setitimer(signal.ITIMER_REAL, 0.2); signal.setitimer(signal.ITIMER_REAL, 0); time.sleep(0.5); print('fine')")
    p = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "up")], stdout=subprocess.PIPE, text=True)
    wait_for(tmp_path / "up")
    os.kill(p.pid, signal.SIGUSR1)
    assert p.communicate(timeout=20)[0].split() == ["late", "fine"]


def test_wait4_gives_the_code_and_the_memory():
    for session in (True, False):
        p = subprocess.Popen([sys.executable, "-c", "x = b'x' * 90_000_000; raise SystemExit(3)"], start_new_session=session)
        pid, status, usage = os.wait4(p.pid, 0)
        assert (pid, os.waitstatus_to_exitcode(status)) == (p.pid, 3) and 80_000 < usage.ru_maxrss < 400_000
    p = subprocess.Popen(SLEEP, start_new_session=True)
    assert os.wait4(p.pid, os.WNOHANG)[0] == 0
    os.killpg(p.pid, 9)
    assert os.waitstatus_to_exitcode(os.wait4(p.pid, 0)[1]) == -9
    with pytest.raises(ChildProcessError):
        os.wait4(4, 0)


@pytest.mark.parametrize("ask", ["waits", "asks again"])
def test_the_memory_is_what_a_program_used_not_what_it_reserved(ask):
    """A robot's program runs below bash, and has ended before bash does. 600 MB are reserved here and 90 MB used."""
    code = ("import ctypes, time; k = ctypes.WinDLL('kernel32'); k.VirtualAlloc.restype = ctypes.c_void_p; "
            "assert k.VirtualAlloc(None, ctypes.c_size_t(600_000_000), 0x3000, 4); x = b'x' * 90_000_000; time.sleep(0.3)")
    p = subprocess.Popen(f'python3 -c "{code}"; true', shell=True, start_new_session=True)
    if ask == "waits":
        usage = os.wait4(p.pid, 0)[2]
    else:
        while not (got := os.wait4(p.pid, os.WNOHANG))[0]:
            time.sleep(0.05)
        usage = got[2]
        assert os.waitstatus_to_exitcode(got[1]) == 0
    assert 85_000 < usage.ru_maxrss < 250_000
    assert "_hcb_members" not in p.__dict__


def test_what_a_finished_program_left_running_goes_on(tmp_path):
    code = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
            "start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid)")
    pid = int(subprocess.check_output([sys.executable, "-c", code], text=True))
    os.kill(pid, 0)
    assert os.getpgid(pid) == pid
    os.killpg(pid, 9)
    assert gone(pid)


APP = ("import subprocess, sys, time, os\n"
       "ps = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=s) for s in (True, False)]\n"
       "q = subprocess.Popen('nohup sleep 60 & sleep 60', shell=True, start_new_session=True)\n"
       "from winposix import win, procs\n"
       "while len(win.job_pids(procs._jobs[q.pid])) < 3: time.sleep(0.05)\n"
       "print(*sorted({*[p.pid for p in ps], q.pid, *win.job_pids(procs._jobs[q.pid])}), flush=True)\n"
       "sys.stdin.read()\n")


@pytest.mark.parametrize("how", ["killed", "ends"])
def test_the_app_takes_everything_with_it(tmp_path, how):
    """hooks._leader: `-m hcb_community` is the app. Its children end with it, also when it is killed."""
    (tmp_path / "hcb_community").mkdir()
    (tmp_path / "hcb_community/__init__.py").write_text("")
    (tmp_path / "hcb_community/__main__.py").write_text(APP)
    p = subprocess.Popen([sys.executable, "-m", "hcb_community"], cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         text=True)
    pids = [int(x) for x in p.stdout.readline().split()]
    time.sleep(1)                              # (the shell's helper ends)
    for x in pids[:]:
        if gone(x, 0.1):
            pids.remove(x)
    assert len(pids) >= 4
    if how == "killed":
        from winposix import win
        h = win.OpenProcess(1, False, p.pid)
        win.TerminateProcess(h, 1)
        win.CloseHandle(h)
    else:
        p.stdin.close()
    p.wait(10)
    assert [x for x in pids if not gone(x)] == []


def test_children_do_not_wait_for_the_apps_own_stdin(tmp_path):
    """The app reads its stdin all the time (HCB_STOP_ON_STDIN_EOF). A child that inherits that pipe would hang."""
    (tmp_path / "hcb_community").mkdir()
    (tmp_path / "hcb_community/__init__.py").write_text("")
    (tmp_path / "hcb_community/__main__.py").write_text(
        "import subprocess, sys, threading, time\nthreading.Thread(target=sys.stdin.read, daemon=True).start(); time.sleep(0.3)\n"
        "print(subprocess.run(['bash', '-c', 'echo fine'], stdout=subprocess.PIPE, text=True, timeout=20).stdout, end='', flush=True)\n"
        "print(subprocess.run([sys.executable, '-c', 'print(5)'], stdout=subprocess.PIPE, text=True, timeout=20).stdout, end='', flush=True)\n")
    p = subprocess.Popen([sys.executable, "-m", "hcb_community"], cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         text=True)
    try:
        assert p.stdout.readline() == "fine\n" and p.stdout.readline() == "5\n"
    finally:
        p.stdin.close()
        p.wait(10)


@pytest.mark.parametrize("job, answer", [({"op": "intake"}, "refused"), ({"op": "fit", "model": "torch:no_such_name", "correction": 0}, "broken")])
def test_the_local_model_works_while_its_stdin_is_held_open(tmp_path, job, answer):
    """The app holds the pipe until the child has ended. Loading numpy, pandas (intake) and torch (fit) must not wait for it."""
    import json
    community = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    (tmp_path / "body").write_text("{}")
    out = tmp_path / "said.json"
    job = {**job, "body": str(tmp_path / "body"), "folder": str(tmp_path), "out": str(out)}
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "hcb_community.p34_local.child"], stdin=subprocess.PIPE,
                         env={**os.environ, "PYTHONPATH": community})
    try:
        p.stdin.write(json.dumps(job).encode() + b"\n")
        p.stdin.flush()
        assert p.wait(120) == 0
        assert answer in json.loads(out.read_text(encoding="utf-8"))
    finally:
        p.kill()
        p.wait(10)


def test_many_threads_start_programs_at_once():
    bad = []

    def work(i):
        for k in range(5):
            r = subprocess.run(["bash", "-c", f"echo {i}-{k}"], capture_output=True, text=True, start_new_session=bool(k % 2))
            if r.stdout != f"{i}-{k}\n":
                bad.append(r)
    ts = [threading.Thread(target=work, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert bad == []


# ---- pwsh and hcb

BIN = os.path.join(os.path.dirname(__import__("winposix").__file__), "bin")


def pwsh(command, *a, **k):
    from winposix.pwsh import UTF8
    line = subprocess.list2cmdline([BIN + "/pwsh.exe", "-NoProfile", "-Command", UTF8 + "\n" + command])
    from winposix import procs
    p = subprocess.Popen.__new__(subprocess.Popen)                      # as another program starts it: the plain way
    procs._init(p, line, env=procs.child_env(None), stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", stdin=subprocess.DEVNULL, *a, **k)
    return p


@pytest.mark.parametrize("command, out, code", [
    ("echo \"a  b\" 'c\\d' | cat; exit 3", "a  b c\\d\n", 3),
    ("cat <<'EOF'\n{\"q\": \"it's \\\"x\\\"\"}\nEOF", "{\"q\": \"it's \\\"x\\\"\"}\n", 0),
    ("cat <<'EOF' | wc -c\n" + "y" * 20000 + "\nEOF", "20001\n", 0),
    ("echo é 名 && false", "é 名\n", 1),
    ("echo ${HCB_SHELL-none}", "none\n", 0),
    ("kill -9 $$", "", 137),
])
def test_codex_commands_go_to_bash(command, out, code):
    p = pwsh(command)
    got, err = p.communicate(timeout=30)
    assert (got, p.wait()) == (out, code), err


def test_hcb_does_not_load_a_robots_file(tmp_path):
    for name in ("signal", "types", "random", "email", "http", "string", "runpy"):
        (tmp_path / f"{name}.py").write_text("raise SystemExit('the file of the robot')")
    r = subprocess.run([BIN + "/hcb.exe", "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and "the file of the robot" not in r.stdout + r.stderr, r.stderr


def test_a_killed_pwsh_takes_its_command_along(tmp_path):
    p = pwsh(f"python3 -c 'import os; print(os.getpid())' > {tmp_path}/pid; exec python3 -c 'import os,time; "
             f"open(\"{tmp_path}/pid2\",\"w\").write(str(os.getpid())+chr(10)); time.sleep(60)'")
    pid = int(wait_for(tmp_path / "pid2"))
    from winposix import win
    h = win.OpenProcess(1, False, p.pid)
    win.TerminateProcess(h, 1)
    win.CloseHandle(h)
    assert gone(pid)


def test_a_background_command_outlives_its_pwsh(tmp_path):
    p = pwsh(f"nohup python3 -c 'import os,time; open(\"{tmp_path}/pid\",\"w\").write(str(os.getpid())+chr(10)); "
             "time.sleep(60)' >/dev/null 2>&1 & echo started")
    assert p.communicate(timeout=20)[0] == "started\n"
    pid = int(wait_for(tmp_path / "pid"))
    time.sleep(0.5)
    os.kill(pid, 0)
    os.kill(pid, 9)


def test_a_background_command_does_not_hold_the_callers_output(tmp_path):
    """Codex's children inherit Codex's own stdout. The app reads that until its end: a robot's `server &` must not keep it."""
    code = ("import os, subprocess, sys, msvcrt\nos.set_handle_inheritable(msvcrt.get_osfhandle(1), True)\n"
            "subprocess.Popen.__init__\nfrom winposix import procs\n"
            "p = subprocess.Popen.__new__(subprocess.Popen)\n"
            "procs._init(p, subprocess.list2cmdline([sys.argv[1], '-Command', 'sleep 30 >/dev/null 2>&1 & echo bg']), close_fds=False,"
            " stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=procs.child_env(None))\n"
            "print(p.communicate()[0].decode().strip(), flush=True)")
    t = time.monotonic()
    out = subprocess.run([sys.executable, "-c", code, BIN + "/pwsh.exe"], capture_output=True, text=True, timeout=25)
    assert out.stdout == "bg\n" and time.monotonic() - t < 15, out.stderr


# ---- DSH

def dsh_shell(command, **env):
    """As DSH starts it: `bash` from PATH, with its own quoting."""
    dsh = os.path.join(os.path.dirname(BIN), "dsh")
    line = "bash " + subprocess.list2cmdline(["-c", command])
    p = subprocess.Popen.__new__(subprocess.Popen)
    from winposix import procs, shell
    path = ";".join([dsh.replace("/", "\\"), *shell.tool_dirs(), os.environ["PATH"]])
    procs._init(p, line, executable=dsh + "/bash.exe", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={**os.environ, "PATH": path}, text=True, encoding="utf-8")
    return p


@pytest.mark.parametrize("command, out, code", [
    ("cat <<'EOF'\n\"a\" $HOME \\\\ 'b' é\nEOF\nexit 4", "\"a\" $HOME \\\\ 'b' é\n", 4),
    ("echo " + "w" * 20000 + " | wc -c", "20001\n", 0),
    ("which bash hcb", "/usr/bin/bash\n{hcb}\n", 0),                   # what a command starts is the real bash
])
def test_dsh_commands_go_to_bash(command, out, code):
    p = dsh_shell(command)
    got, err = p.communicate(timeout=30)
    from winposix import shell
    hcb = shell.OWN.replace("\\", "/") + "/hcb"
    assert (got, p.wait()) == (out.replace("{hcb}", f"/{hcb[0].lower()}{hcb[2:]}"), code), err


def test_the_apps_codex_robots_are_told_that_it_is_bash(python):
    code = ("from bizbuilder import codex_runner, senior\n"
            "from bizbuilder.bot import codex\n"
            "from winposix.pwsh import RULE\n"
            "assert [t.count(RULE) for t in (codex_runner.codex_instructions(), senior.REVIEW_DEVELOPER, codex.DEVELOPER_INSTRUCTIONS, "
            "senior.codex_runner.DEVELOPER_INSTRUCTIONS, codex_runner.DEVELOPER_INSTRUCTIONS)] == [1, 1, 1, 1, 0]")
    assert python(code) == (0, "")


def test_programs_that_ended_are_not_held(tmp_path):
    """A build starts thousands of programs: each is let go of soon after it ended, and what it used is still known."""
    from winposix import procs
    p = subprocess.Popen("python3 -c \"x = b'x' * 90_000_000\"; for i in $(seq 40); do cat /dev/null; done; sleep 0.5", shell=True,
                         start_new_session=True)
    held = 0
    while not (got := os.wait4(p.pid, os.WNOHANG))[0]:
        held = max(held, len(p._hcb_members.handles))
        time.sleep(0.05)
    assert 0 < held < 12 and got[2].ru_maxrss > 85_000


def test_the_app_starts_dsh_with_its_bash_tool(python):
    code = ("from bizbuilder import codex_runner, dsh_runner, runtimes\n"
            "import types\n"
            "seen = {}\n"
            "spawn = next(c for c, n in zip(dsh_runner.codex_runner.spawn.__closure__, dsh_runner.codex_runner.spawn.__code__.co_freevars) if n == 'spawn')\n"
            "spawn.cell_contents = lambda run, launch, cmd, folder, **k: seen.update(cmd=cmd, path=launch.env['PATH'])\n"
            "launch = types.SimpleNamespace(binary='dsh.exe', args=['--profile', 'headless', '--patch', 'ours.yml', '--json'], env={})\n"
            "dsh_runner.codex_runner.spawn({}, launch, ['dsh.exe', *launch.args, '-'], '.')\n"
            "import os\n"
            "at = seen['cmd'].index('ours.yml')\n"
            "assert seen['cmd'][at + 1] == '--patch' and os.path.isfile(seen['cmd'][at + 2]) and seen['cmd'][-1] == '-', seen\n"
            "assert os.path.isfile(seen['path'].split(';')[0] + '/bash.exe'), seen\n"
            "assert codex_runner.spawn.__module__ == 'bizbuilder.codex_runner'")       # (Codex and Claude Code: not touched)
    assert python(code) == (0, "")
