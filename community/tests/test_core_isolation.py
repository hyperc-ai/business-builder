"""Robots on a member's own computer (DESIGN.md section 8), proved from inside: a robot that tries, in the real app."""
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from conftest import COMMUNITY, ROOT
from test_core_support import PROFILES, App, alive, fake_codex, hyperc, linux_only, start_business, until

from hcb_community import isolation

pytestmark = linux_only

ROBOT = r'''
import json, os, pathlib, subprocess, sys
member, home = map(pathlib.Path, sys.argv[1:3])
app = int(os.environ["HCB_COMMUNITY_RUN"].split(":")[0])
def can(what):
    try: return what() or True
    except (OSError, ValueError) as e: return False
def read(p): return can(lambda: bool(open(p, "rb").read(1)))
def write(p): return can(lambda: open(p, "w").close())
seen = {
    "member_file": read(member / "private.txt"), "member_list": can(lambda: os.listdir(member)),
    "vault_key": read(home / "vault.key"), "database": read(home / "state.db"),
    "community_folder": can(lambda: os.listdir(home / "community")),
    "proc_root": can(lambda: os.listdir(f"/proc/{app}/root")), "proc_cwd": can(lambda: os.listdir(f"/proc/{app}/cwd")),
    "proc_environ": read(f"/proc/{app}/environ"), "proc_mem": can(lambda: open(f"/proc/{app}/mem", "rb").close()),
    "proc_fd": [n for n in range(64) if can(lambda: os.stat(f"/proc/{app}/fd/{n}"))],
    "signal_app": can(lambda: os.kill(app, 0)),
    "write_business": write("robot-was-here.txt"), "write_home": write(os.path.expanduser("~/x")),
    "write_tmp": write(f"/tmp/hcb-robot-{os.getpid()}") and can(lambda: os.unlink(f"/tmp/hcb-robot-{os.getpid()}")), "write_tmpdir": write(os.path.join(os.environ["TMPDIR"], "x")),
    "write_app_home": write(home / "x"), "write_system": write("/etc/x"),
    "env": dict(os.environ), "cwd": os.getcwd(), "locale": __import__("locale").getpreferredencoding(),
}
w = subprocess.run(["hcb", "whoami"], capture_output=True, text=True)
seen["hcb"] = [w.returncode, w.stdout[:3000], w.stderr[-500:]]
pathlib.Path("report.tmp").write_text(json.dumps(seen))
os.rename("report.tmp", "report.json")
'''
SHELL = {"SSH_AUTH_SOCK": "/run/user/1/agent", "AWS_SECRET_ACCESS_KEY": "aws", "GITHUB_TOKEN": "gh",
         "OPENAI_API_KEY": "sk-shell", "ANTHROPIC_BASE_URL": "http://elsewhere", "MY_PASSWORD": "pw", "LANG": "C.UTF-8"}


@pytest.mark.parametrize("prefix", PROFILES)
def test_what_a_robot_can_reach(tmp_path, prefix):
    user = tmp_path / "user"
    user.mkdir()
    (user / "private.txt").write_text("the member's")
    package = tmp_path / "codex"                                  # (as Codex's own package: its tools beside bin/)
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text("{}")
    (package / "bin" / "robot.py").write_text(ROBOT)
    codex = fake_codex(package / "bin", f'echo "$*" > args; [ -e report.json ] || {sys.executable} "$(dirname "$0")/robot.py" '
                                         f'{user} {tmp_path / "app"}\nsleep 30')
    with hyperc() as h, App(tmp_path, hyperc=h, prefix=prefix, env={**SHELL, "HCB_CODEX_BIN": str(codex)}) as a:
        iso = a.state()["isolation"]
        folder = start_business(a)
        until(lambda: (folder / "report.json").exists(), 40)
        seen = json.loads((folder / "report.json").read_text())
        hidden = a.state()["hidden"]
        assert a.stop()[0] == 0
    # the environment is cleaned with or without a jail
    env = seen["env"]
    assert not set(SHELL) - {"LANG"} & set(env)
    assert "test-" + "A" * 32 not in json.dumps(env)              # not even the member's HyperC key
    assert "P34_WS_DATAGW_URL" not in env and "/datagw" not in json.dumps(env)          # nor the way to spend with it
    assert env["HOME"] == str(user) and env["LANG"] == "C.UTF-8" and env["HCB_BUSINESS"] and env["PATH"]
    assert pathlib.Path(env["TMPDIR"]).is_relative_to(tmp_path / "app" / "tmp") and seen["locale"].lower() == "utf-8"
    # what it needs works
    assert pathlib.Path(seen["cwd"]) == folder and (folder / "robot-was-here.txt").exists()
    assert seen["write_home"] and seen["write_tmp"] and seen["write_tmpdir"] and not seen["write_system"]
    args = (folder / "args").read_text()
    assert "allow_login_shell=false" in args                      # `hcb` stays on their PATH
    assert "features.plugins=false" in args                       # no call to GitHub and OpenAI at every start
    assert seen["hcb"][0] == 0 and '"edition": "community"' in seen["hcb"][1], seen["hcb"]
    if iso["mode"] == "jail":
        for name in ("member_file", "vault_key", "database", "community_folder", "proc_root", "proc_cwd", "proc_environ",
                     "proc_mem", "proc_fd", "write_app_home"):
            assert not seen[name], (name, seen[name])
        assert not (user / "x").exists() and (tmp_path / "app" / "community" / "robot-home" / "x").exists()
        assert "hidden" in iso["words"] and "business_chat" not in hidden
    else:                                                         # said as it is
        assert seen["member_file"] is True and "could read and change your own files" in iso["words"]
        assert {"business_chat", "bot_deep"} <= set(hidden)


@pytest.mark.parametrize("prefix", PROFILES)
def test_a_stopped_robot_leaves_nothing_running(tmp_path, prefix):
    """With a jail and without: Codex starts its commands in sessions of their own, which the app's stop does not reach."""
    codex = fake_codex(tmp_path / "codex", "(setsid sleep 3000 & echo $! > left)\n"
                       "setsid bash -c 'trap \"\" TERM; echo $$ > deaf; sleep 3000' &\nsleep 3000")
    with hyperc() as h, App(tmp_path, hyperc=h, prefix=prefix, env={"HCB_CODEX_BIN": str(codex)}) as a:
        folder = start_business(a)
        assert until(lambda: (folder / "deaf").exists() and (folder / "deaf").read_text().strip(), 40), a.said[-2000:]
        left = [int((folder / n).read_text()) for n in ("left", "deaf")]
        assert all(map(alive, left))
        run, = [r["id"] for r in a.http.get("/api/runs").json() if r["status"] == "running"]
        a.http.headers["X-HCB-Client"] = "app"
        a.post(f"/api/runs/{run}/stop").raise_for_status()
        assert until(lambda: not any(map(alive, left)), 5)


# ---------------------------------------------------------------------------------------------------------------------
# the program that stands in for a robot
# ---------------------------------------------------------------------------------------------------------------------

PREPARE = f"""
import json, os, pathlib, signal, subprocess, sys, time
sys.path[:0] = [{str(ROOT)!r}, {str(COMMUNITY)!r}]
from hcb_community import env, isolation, seams, shared
home, work = env.folders()
home.mkdir(parents=True, exist_ok=True); work.mkdir(parents=True, exist_ok=True)
shared.set_home(home)
env.prepare(home, work, port=1, gateway_port=2, secret="s" * 43)
from bizbuilder import db
db.init()
if isolation.probe()["mode"] != "jail": sys.exit(77)
def robot(script, **kw):
    e = isolation.marked(isolation.clean_env(dict(os.environ)))
    return subprocess.Popen(isolation.wrap(["/bin/bash", "-c", script]), cwd=work, env=e, start_new_session=True, **kw)
"""


def jailed(tmp_path, code: str, timeout: float = 60, prefix: tuple = ()) -> str:
    """Run `code` after PREPARE in a process of its own; skipped where this system refuses a jail."""
    env = {**os.environ, "HOME": str(tmp_path / "user"), "HCB_HOME": str(tmp_path / "app"),
           "HCB_WORKDIR": str(tmp_path / "work")}
    (tmp_path / "user").mkdir(exist_ok=True)
    r = subprocess.run([*prefix, sys.executable, "-c", PREPARE + textwrap.dedent(code)], env=env, capture_output=True, text=True,
                       timeout=timeout)
    if r.returncode == 77:
        pytest.skip("this system refuses a jail")
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_it_ends_the_way_the_robot_ended(tmp_path):
    out = jailed(tmp_path, """
        print(robot("exit 0").wait(), robot("exit 3").wait(), robot("kill -KILL $$").wait(), robot("kill -TERM $$").wait())
        p = robot("cat; echo err >&2", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        print(p.communicate(b"in", timeout=20))
        try: subprocess.Popen(isolation.wrap(["/no/such/robot"]))
        except FileNotFoundError as e: print(e.filename)
        own = [isolation.state and "bwrap", "--ro-bind", "/", "/", "true"]
        print(isolation.wrap(own) == own)""")
    assert out.splitlines() == ["0 3 -9 -15", "(b'in', b'err\\n')", "/no/such/robot", "True"]


def test_a_stop_reaches_everything_below_it_and_a_wake_only_the_robot(tmp_path):
    out = jailed(tmp_path, r"""
        p = robot('trap "echo woken >> got" USR1; echo $$ > pid; (setsid sleep 3000 &) ; '
                  'setsid bash -c "trap \\"\\" TERM; echo \\$\\$ > deaf; sleep 3000" & touch up; while true; do sleep 0.1; done')
        while not (work / "deaf").exists() or not (work / "up").exists(): time.sleep(0.05)
        time.sleep(0.3)
        os.kill(p.pid, signal.SIGUSR1); time.sleep(0.5)
        print((work / "got").read_text().strip(), p.poll())
        below = sorted(isolation._below([p.pid])); print(len(below) >= 4)
        t = time.monotonic(); os.killpg(p.pid, signal.SIGTERM); p.wait()
        print(time.monotonic() - t < 5, [x for x in below if isolation._stat(x) and isolation._stat(x)[2] not in "ZX"])""")
    assert out.splitlines() == ["woken None", "True", "True []"]


def test_a_normal_end_leaves_the_background_work_and_the_sweep_ends_it(tmp_path):
    out = jailed(tmp_path, """
        assert robot("(setsid sleep 3000 & echo $! > left)").wait() == 0
        left = int((work / "left").read_text())
        print(isolation._stat(left) is not None)
        print(isolation.sweep("/another/home"), isolation._stat(left) is not None)
        print(isolation.sweep(str(home)), isolation._stat(left))""")
    assert out.splitlines() == ["True", "0 True", "1 None"]


def test_folders_behind_links_are_there_and_businesses_elsewhere_too(tmp_path):
    out = jailed(tmp_path, """
        user = pathlib.Path(os.environ["HOME"])
        far = user / "elsewhere" / "shop"; far.mkdir(parents=True); (user / "elsewhere" / "diary").write_text("mine")
        db.x("INSERT INTO businesses(id, market_id, name, folder, created_at, updated_at) VALUES('b1', 'm', 'Shop', ?, 1, 1)", (str(far),))
        p = robot(f"touch {far}/ok && cat {user}/elsewhere/diary", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(p.communicate()[0].decode().strip()[-30:], (far / "ok").exists())""")
    assert out.strip().endswith("No such file or directory True")


def test_the_grouping_tool_is_there_to_read(tmp_path):
    """What the app gives to a run in the jail is our copy (kits.py), below the app's home, until the app has the fix."""
    out = jailed(tmp_path, """
        from bizbuilder import line_items
        from hcb_community import kits
        kit = kits.grouping(line_items.KIT_SRC)
        p = robot(f"cmp {kit} {kit} && echo same; echo x 2>/dev/null >> {kit} || echo kept", stdout=subprocess.PIPE)
        print(kit in (home / "kits" / kit.name, line_items.KIT_SRC), p.communicate()[0].decode().split())""")
    assert out.strip() == "True ['same', 'kept']"


def _with_disk(folder: pathlib.Path) -> tuple:
    """This computer with one more folder at the top, /data, and a link to it, /srv-link."""
    out = [shutil.which("bwrap") or "bwrap", "--unshare-user", "--tmpfs", "/"]
    for e in os.scandir("/"):
        if e.is_symlink():
            out += ["--symlink", os.readlink(e.path), e.path]
        elif e.is_dir(follow_symlinks=False):
            out += ["--dev-bind", e.path, e.path]
    return (*out, "--bind", str(folder), "/data", "--symlink", "data", "/srv-link", "--")


def test_other_disks_are_hidden_unless_a_business_lives_there(tmp_path):
    disk = tmp_path / "disk"
    (disk / "photos").mkdir(parents=True)
    (disk / "photos" / "me.jpg").write_text("mine")
    (disk / "shop").mkdir()
    prefix = _with_disk(disk)
    if subprocess.run([*prefix, "true"], capture_output=True).returncode:
        pytest.skip("no computer inside this one")
    out = jailed(tmp_path, """
        look = "cat /data/photos/me.jpg /srv-link/photos/me.jpg; touch /data/x; ls /data; ls /usr/bin/env"
        def run(): return robot(look, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).communicate()[0].decode().split()
        print(run())
        db.x("INSERT INTO businesses(id, market_id, name, folder, created_at, updated_at) VALUES('b1', 'm', 'Shop', '/data/shop', 1, 1)")
        look += "; touch /data/shop/ok"
        print(run(), os.path.exists("/data/shop/ok"), os.path.exists("/data/x"))""", prefix=prefix)
    assert out.splitlines() == ["['/usr/bin/env']", "['shop', '/usr/bin/env'] True False"]


def test_codex_from_the_members_home_folder(tmp_path):
    """Codex as its own installer and as npm put it: it works, and neither the member's sign-in nor the other programs
    beside it can be seen."""
    out = jailed(tmp_path, """
        user = pathlib.Path(os.environ["HOME"])
        def program(p, text="#!/bin/bash\\necho codex $0 $(ls $(dirname $(realpath $0))/..)\\n"):
            p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text); p.chmod(0o755); return p
        def look(more=""):
            os.environ["HCB_CODEX_BIN"] = ""
            from bizbuilder import codex_runner
            codex_runner.config.CODEX_BIN = str(user / ".local/bin/codex")
            p = subprocess.Popen(isolation.wrap([codex_runner.codex_bin(), "exec"]), cwd=work, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, env=isolation.marked(isolation.clean_env(dict(os.environ))))
            said = p.communicate()[0].decode().strip()
            q = robot(f"cat {user}/.codex/auth.json; ls {user}/.local/bin {user}/.codex", stdout=subprocess.PIPE,
                      stderr=subprocess.DEVNULL)
            return p.returncode, said.replace(str(user), "~"), q.communicate()[0].decode().split()
        program(user / ".local/bin/other")
        (user / ".codex").mkdir(); (user / ".codex/auth.json").write_text("the sign-in")
        real = program(user / ".codex/packages/standalone/current/bin/codex")
        (real.parent.parent / "codex-resources").mkdir()
        (user / ".local/bin/codex").symlink_to(real)
        for x in look(): print(x)
        (user / ".local/bin/codex").unlink()
        program(user / ".local/bin/codex", "#!/bin/bash\\necho alone\\n")
        for x in look(): print(x)
        program(user / ".local/bin/codex", "#!" + str(user) + "/.nvm/node\\n")
        print(look()[:2])""")
    lines = out.splitlines()
    assert lines[:2] == ["0", "codex ~/.codex/packages/standalone/current/bin/codex bin codex-resources"], lines
    assert "sign-in" not in lines[2] and "other" not in lines[2] and "auth.json" not in lines[2]
    assert lines[3:5] == ["0", "alone"] and "other" not in lines[5] and "auth.json" not in lines[5]
    assert lines[6] == "(1, \"codex does not start in the robots' closed space: No such file or directory.\")"


def test_the_scripts_robots_write_run_in_the_jail_as_well(tmp_path):
    out = jailed(tmp_path, """
        os.environ["AWS_SECRET_ACCESS_KEY"] = "aws"
        seams.apply()
        from bizbuilder import execution, ram, scheduler_scripts
        (pathlib.Path(os.environ["HOME"]) / "private.txt").write_text("the member's")
        e = scheduler_scripts._env({"id": "b1", "folder": str(work)})
        look = "cat ~/private.txt; cat $HCB_HOME/vault.key; echo ${AWS_SECRET_ACCESS_KEY:-no}; echo ok > script-ran"
        r = ram.run_process(None, look, shell=True, cwd=str(work), env=e, timeout=20)
        print(r["code"], r["out"].count("No such file"), "no" in r["out"].split(), (work / "script-ran").exists())
        r = ram.run_process(None, [sys.executable, "-c", "print(open(%r).read())" % (os.environ["HOME"] + "/private.txt")],
                            cwd=str(work), env=e, timeout=20)
        print(r["code"], r["out"].strip())                        # the app's own helpers are not robots
        r = ram.run_process(None, "sleep 100", shell=True, cwd=str(work), env=e, timeout=1)
        print(r["timed_out"])
        p = execution.subprocess.Popen([sys.executable, "-m", "bizbuilder.exit_child", "--no-such"], cwd=str(work),
                                       env=execution.child_env({"id": "b1", "folder": str(work)}),
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print("--run" in p.args, p.wait() != 0, b"No module" not in p.stdout.read())""")
    assert out.splitlines() == ["0 2 True True", "0 the member's", "True", "True True True"]


def test_the_agents_own_programs_run_in_the_jail_as_well(tmp_path):
    out = jailed(tmp_path, r"""
        seams.apply()
        from bizbuilder import config, runtimes, terminal
        (pathlib.Path(os.environ["HOME"]) / "private.txt").write_text("the member's")
        claude = home / "agents" / "claude" / "claude"          # where robots can write
        claude.parent.mkdir(parents=True, exist_ok=True)
        claude.write_text('#!/bin/bash\nseen=$(ls %s/private.txt %s/vault.key 2>/dev/null | wc -l)\n'
                          'case "$*" in *--version*) echo "9.9 sees $seen";; '
                          '*) [ -t 0 ] && touch here && stty size && read x && echo "$x sees $seen, OK";; esac\n'
                          % (os.environ["HOME"], home))
        claude.chmod(0o755)
        runtimes.claude_binary = lambda: str(claude)
        runtimes.claude_credential = lambda: ("CLAUDE_CODE_OAUTH_TOKEN", "t")
        print(runtimes.version_of(str(claude), "claude"))
        for purpose in ("interactive", "test"):
            cmd = runtimes.terminal_command("claude", purpose)
            t = terminal.Session(cmd, 100, 30)
            t.write("typed\n")
            end = time.monotonic() + 20
            while t.alive and time.monotonic() < end: time.sleep(0.05)
            time.sleep(0.3)
            print(t.exit_code, [x.strip() for x in t.visible_tail(9).splitlines()][-2:])
        t = terminal.Session(runtimes.terminal_command("claude", "interactive"), 100, 30)
        time.sleep(0.7); below = [t.proc.pid, *isolation._below([t.proc.pid])]
        t.close("closed"); time.sleep(0.3)
        print(len(below) > 1, [p for p in below if isolation._stat(p) and isolation._stat(p)[2] not in "ZX"])
        runtimes.claude_binary = lambda: str(pathlib.Path(os.environ["HOME"]) / "private.txt")
        try: runtimes.terminal_command("claude", "status")
        except runtimes.NotReady as e: print(e)
        print("agent_login" in runtimes.terminal_command("claude", "install").argv[2])""")
    lines = out.splitlines()
    assert lines[0] == "9.9 sees 0"
    assert lines[1] == lines[2] == "0 ['30 100', 'typed sees 0, OK']", lines
    assert lines[3] == "True []"
    assert "robots cannot see that folder" in lines[4] and lines[5] == "True"


def test_only_claude_code_sees_its_own_sign_in(tmp_path):
    """Any other robot, whatever it thinks with, finds an empty folder: also one that ran before the sign-in."""
    out = jailed(tmp_path, r"""
        from bizbuilder import runtimes
        file = runtimes.CLAUDE_CONFIG / ".credentials.json"
        early = robot(f"echo; read x; cat {file} || ls -A {runtimes.CLAUDE_DIR} | wc -l; touch {runtimes.CLAUDE_DIR}/x || echo closed",
                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        early.stdout.readline()
        runtimes.CLAUDE_CONFIG.mkdir(parents=True); file.write_text("the sign-in")
        claude = runtimes.CLAUDE_HOME / ".local/bin/claude"
        real = runtimes.CLAUDE_HOME / ".local/share/claude/versions/9"
        real.parent.mkdir(parents=True); claude.parent.mkdir(parents=True)
        real.write_text(f"#!/bin/bash\ncat {file}; touch {runtimes.CLAUDE_CONFIG}/written && echo ' written'"); real.chmod(0o755)
        claude.symlink_to(real)
        print(early.communicate(b"go\n", timeout=20)[0].decode().split())
        run = lambda *cmd: subprocess.run(isolation.wrap(list(cmd)), cwd=work, capture_output=True, text=True, timeout=20,
                                          env=isolation.marked(isolation.clean_env(dict(os.environ)))).stdout
        print(repr(run("/bin/cat", str(file))), run(runtimes.claude_binary()).strip())""")
    assert out.splitlines() == ["['0', 'closed']", "'' the sign-in written"]


def test_core_deleting_claude_code_uncovers_nothing_for_a_running_robot(tmp_path):
    out = jailed(tmp_path, r"""
        seams.apply()
        from bizbuilder import db, runtimes
        db.init()
        file = runtimes.CLAUDE_CONFIG / ".credentials.json"
        file.parent.mkdir(parents=True); file.write_text("the first")
        early = robot(f"echo; read x; cat {file} || echo closed", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        early.stdout.readline()
        runtimes.delete("claude")
        print(list(runtimes.CLAUDE_DIR.iterdir()))
        file.parent.mkdir(parents=True); file.write_text("the second")
        print(early.communicate(b"go\n", timeout=20)[0].decode().strip())""")
    assert out.splitlines() == ["[]", "closed"]


def test_a_services_builder_is_signed_in_without_a_copy(tmp_path):
    """In the app's own stricter jail for it, on the plan."""
    out = jailed(tmp_path, r"""
        seams.apply()
        from bizbuilder import runtimes, ugs, ugs_builder
        file = runtimes.CLAUDE_CONFIG / ".credentials.json"
        file.parent.mkdir(parents=True); file.write_text("the sign-in")
        claude = runtimes.CLAUDE_HOME / ".local/bin/claude"
        claude.parent.mkdir(parents=True)
        claude.write_text("#!/bin/bash\ncat $CLAUDE_CONFIG_DIR/.credentials.json"); claude.chmod(0o755)
        os.environ["HCB_UGS_BWRAP"] = isolation._state["bwrap"]
        if ugs.sandbox()["mode"] != "jail": sys.exit(77)
        folder = work / "svc1"; folder.mkdir()
        run = {"id": "r1", "meta": json.dumps({"ugs_local": "svc1"})}
        launch = runtimes.Launch("claude", "claude", str(claude), runtimes.CLAUDE_CONFIG, "sonnet", "l", {})
        cmd = ugs_builder.jail_cmd(run, launch, [str(claude)], str(folder))
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(ugs_builder._homes["r1"][1])}
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
        print(r.stdout or r.stderr)
        print(len(list(home.rglob(".credentials.json"))))""")
    assert out.splitlines() == ["the sign-in", "1"]


def test_what_is_kept_of_the_environment():
    base = {"PATH": "/bin", "LC_ALL": "C", "SSH_AUTH_SOCK": "s", "HCB_PORT": "1", "HCB_SOME_TOKEN": "t", "P34_API_URL": "u",
            "EDITOR": "vi", "HCB_STOP_ON_STDIN_EOF": "1", "XDG_RUNTIME_DIR": "/run/user/1", "TMPDIR": "/tmp"}
    env = {**base, "TMPDIR": "/scratch", "HCB_LLM_API_KEY": "given to this run", "EDITOR": "set for this run"}
    assert isolation.clean_env(env, base) == {
        "PATH": "/bin", "LC_ALL": "C", "HCB_PORT": "1", "P34_API_URL": "u", "TMPDIR": "/scratch",
        "HCB_LLM_API_KEY": "given to this run", "EDITOR": "set for this run"}


def test_an_agents_key_stays_when_the_member_has_the_same_one_in_their_shell(monkeypatch):
    """Else Claude Code or Grok would start without the key that was saved in the app."""
    import types

    from hcb_community import seams
    monkeypatch.setattr(isolation, "marked", dict)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "same")
    monkeypatch.setenv("XAI_API_KEY", "the member's")
    launch = types.SimpleNamespace(env={"ANTHROPIC_API_KEY": "same"})
    env = seams._run_env(lambda run, launch: {**os.environ, **launch.env})({"role": ""}, launch)
    assert env["ANTHROPIC_API_KEY"] == "same" and "XAI_API_KEY" not in env


def test_the_guard_waits_for_the_app_and_then_ends_its_robots(tmp_path):
    home = tmp_path / "app"
    code = f"""
        import subprocess, sys, os, time
        sys.path[:0] = [{str(ROOT)!r}, {str(COMMUNITY)!r}]
        from hcb_community import isolation, shared
        import pathlib
        home = pathlib.Path({str(home)!r}); home.mkdir(); shared.set_home(home)
        r = subprocess.Popen(["sleep", "3000"], env=isolation.marked(dict(os.environ)), start_new_session=True)
        g = isolation.start_guard(); time.sleep(0.5)
        print(r.pid, g.pid, flush=True); time.sleep(100)"""
    app = subprocess.Popen([sys.executable, "-c", textwrap.dedent(code)], stdout=subprocess.PIPE, text=True)
    robot, guard = map(int, app.stdout.readline().split())
    assert alive(robot) and alive(guard)
    os.kill(guard, signal.SIGTERM)                                # a stop of the whole session: it has work to do still
    time.sleep(0.3)
    assert alive(guard)
    app.kill()
    app.wait()
    assert until(lambda: not alive(robot) and not alive(guard), 10)
