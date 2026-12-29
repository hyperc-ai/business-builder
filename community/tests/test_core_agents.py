"""Claude Code on the member's own plan: the unmodified program signs in and keeps its sign-in, this app keeps nothing.
A small script stands in for the program; the seams, the terminal and the app's own functions are the real ones."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import textwrap

import pytest
from test_core_support import App, UI, hyperc, until

ROOT = pathlib.Path(__file__).resolve().parents[2]
# `auth login` writes the file as the program does and prints a token-like text; every call is written down
CLAUDE = r"""#!/bin/bash
d="$CLAUDE_CONFIG_DIR"
echo "$* | HOME=$HOME key=${ANTHROPIC_API_KEY:+set} token=${CLAUDE_CODE_OAUTH_TOKEN:+set}" >> "$d/calls"
case "$1 $2" in
  "--version ") echo "$(cat "$d/version" 2>/dev/null || echo 2.1.358) (Claude Code)";;
  "auth login") echo "Paste code here:"; read code; [ "$code" = good ] || exit 1; echo '{"claudeAiOauth":{"accessToken":"sk-ant-oat01-fake-SECRETSECRETSECRET"}}' > "$d/.credentials.json"; echo "Login successful.";;
  "auth status") if [ -f "$d/.credentials.json" ] && [ ! -f "$d/ended" ]; then echo '{"loggedIn":true,"authMethod":"claude.ai"}'; else echo '{"loggedIn":false,"authMethod":"none"}'; exit 1; fi;;
  "auth logout") rm -f "$d/.credentials.json";;
  "-p "*) echo OK;;
esac
"""
BEGIN = """
import json, os, pathlib, sys, time
from hcb_community import seams, agents_own
seams.apply()
from bizbuilder import db, runtimes, terminal, vault
db.init()
binary = runtimes.CLAUDE_HOME / ".local/bin/claude"
binary.parent.mkdir(parents=True); runtimes.CLAUDE_CONFIG.mkdir(parents=True)
binary.write_text(os.environ["CLAUDE"]); binary.chmod(0o755)
calls = lambda: (runtimes.CLAUDE_CONFIG / "calls").read_text().splitlines()
def open_(purpose, typed=""):
    s = terminal.Session(runtimes.terminal_command("claude", purpose), 100, 30)
    if typed: s.write(typed + "\\n")
    end = time.monotonic() + 20
    while (s.alive or s.result is None and purpose != "interactive") and time.monotonic() < end: time.sleep(0.05)
    return s
def login(code="good"): return open_("login", code)
"""


def app(tmp_path, code: str) -> list[str]:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("HCB_", "CLAUDE", "ANTHROPIC_"))}
    e.update(HOME=str(tmp_path / "me"), HCB_HOME=str(tmp_path / "app"), HCB_WORKDIR=str(tmp_path / "work"), HCB_EDITION="community",
             CLAUDE=CLAUDE, PYTHONPATH=f"{ROOT}{os.pathsep}{ROOT / 'community'}")
    (tmp_path / "me").mkdir()
    r = subprocess.run([sys.executable, "-c", BEGIN + textwrap.dedent(code)], env=e, capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout.splitlines()


def test_the_member_signs_in_in_claude_code_and_the_app_keeps_nothing(tmp_path):
    out = app(tmp_path, """
        vault.put(runtimes.V_CLAUDE_TOKEN, kind="api_key", secret="sk-ant-oat01-OLDOLDOLDOLD", notes="")
        runtimes.set_state("claude", signed_in_via="token")
        print(runtimes._ready_claude())
        print(repr(vault.secret(runtimes.V_CLAUDE_TOKEN)), runtimes.state("claude").get("signed_in_via"))
        cmd = runtimes.terminal_command("claude", "login")
        print(cmd.argv[-2:], cmd.on_secret, "Anthropic" in cmd.help)
        print(login("wrong").result["ok"], runtimes.signed_in("claude")[0])
        s = login()
        print(s.result, runtimes.signed_in("claude"))
        print([r["name"] for r in db.q("SELECT name FROM vault")])
        launch = runtimes._REGISTRY["claude"].prepare({"id": "r1"})
        print(launch.model, sorted(launch.env), any("SECRET" in v for v in launch.env.values()))
        print(any("setup-token" in c for c in calls()), all(c.endswith("key= token=") for c in calls()))
        print(open_("test").result["ok"])
    """)
    assert out[0].startswith("(False, 'Claude Code is not signed in") and out[1] == "'' None"
    assert out[2] == "['auth', 'login'] None True"
    assert out[3] == "False False"
    assert out[4] == "{'ok': True, 'message': 'Signed in. Claude Code keeps the sign-in itself.'} (True, 'Claude account')"
    assert out[5] == "[]"
    assert out[6].startswith("sonnet ['CLAUDE_CONFIG_DIR', 'DISABLE_AUTOUPDATER'") and out[6].endswith("False")
    assert out[7:] == ["False True", "True"]


def test_a_console_key_stays_possible_and_the_newest_choice_counts(tmp_path):
    out = app(tmp_path, """
        def key():
            vault.put(runtimes.V_ANTHROPIC_KEY, kind="api_key", secret="sk-ant-api03-KEYKEYKEYKEY", notes="")
            runtimes.set_state("claude", signed_in_via="api_key")
        key()
        print(runtimes.claude_credential()[0], runtimes.signed_in("claude")[1])
        login()
        print(runtimes.claude_credential()[0], "ANTHROPIC_API_KEY" in runtimes._REGISTRY["claude"].prepare({}).env)
        key()
        print(runtimes.claude_credential()[0], runtimes._REGISTRY["claude"].prepare({}).env["ANTHROPIC_API_KEY"][:10])
    """)
    assert out == ["ANTHROPIC_API_KEY Anthropic API key", "login False", "ANTHROPIC_API_KEY sk-ant-api"]


def test_the_state_says_whether_the_plan_or_a_key_pays(tmp_path):
    out = app(tmp_path, """
        via = lambda: (agents_own._claude()["signed_in"], agents_own._claude()["via"])
        print(via())
        vault.put(runtimes.V_ANTHROPIC_KEY, kind="api_key", secret="sk-ant-api03-KEYKEYKEYKEY", notes="")
        runtimes.set_state("claude", signed_in_via="api_key")
        print(via())
        login()
        print(via())
    """)
    assert out == ["(False, '')", "(True, 'key')", "(True, 'plan')"]


def test_the_sign_in_is_never_copied_for_a_services_builder(tmp_path):
    out = app(tmp_path, """
        from bizbuilder import config, ugs_builder
        kept = lambda: [str(p.relative_to(config.HOME)) for p in config.HOME.rglob("*credentials.json*")]
        login()
        prepare = runtimes._REGISTRY["claude"].prepare
        print(ugs_builder.agent_home(prepare({"id": "r1"}), "svc1") == runtimes.CLAUDE_CONFIG, kept())
        vault.put(runtimes.V_ANTHROPIC_KEY, kind="api_key", secret="sk-ant-api03-KEYKEYKEYKEY", notes="")
        runtimes.set_state("claude", signed_in_via="api_key")
        own = ugs_builder.agent_home(prepare({"id": "r2"}), "svc1")
        print(own.relative_to(config.HOME), own.is_dir(), kept())
        codex = runtimes.Launch("codex", "codex", "codex", runtimes.home("codex"), "m", "l", {})
        codex.home.mkdir(parents=True, exist_ok=True); (codex.home / "config.toml").write_text("x = 1")
        print((ugs_builder.agent_home(codex, "svc1") / "config.toml").read_text())        # (the others as before)
        reg = ugs_builder.agent_home(codex, "work", homes="registrations/7/agent")        # (a registration's robot: its own place)
        print(reg.relative_to(config.HOME), ugs_builder.agent_home(prepare({"id": "r3"}), "work", homes="registrations/7/agent").relative_to(config.HOME))
    """)
    assert out == ["True ['agents/claude/config/.credentials.json']", "ugs-agents/svc1/claude True ['agents/claude/config/.credentials.json']",
                   "x = 1", "registrations/7/agent/codex registrations/7/agent/claude"]


def test_a_registrations_conversations_go_with_it_wherever_they_stand(tmp_path):
    """On a Claude plan, and where there is no jail, a robot's conversation stands in the folder that all robots share."""
    out = app(tmp_path, """
        from bizbuilder import agent_api, codex_runner, registration_records as R, registration_run
        reg = R.create({"business_id": "b1", "site": "shop.example", "url": "https://shop.example/join", "state": "ready", "address": "me@acme.example"})
        projects, codex = runtimes.CLAUDE_CONFIG / "projects/-work", runtimes.home("codex") / "sessions/2026/12/28"
        def talk(role, runtime, thread, f, folder=None):
            rid = codex_runner.new_run("b1", kind="subtask", role=role, title="t", prompt="p")
            db.update("runs", "id", rid, {"runtime": runtime, "thread_id": thread, "status": "running", "started_at": 1})
            f.parent.mkdir(parents=True, exist_ok=True); f.write_text("{}")
            if folder: folder.mkdir(); (folder / "x.jsonl").write_text("{}")
            return rid
        mine = registration_run.role(reg)
        runs = [talk(mine, "claude", "aaaaaaaa-1111", projects / "aaaaaaaa-1111.jsonl", projects / "aaaaaaaa-1111"),
                talk(mine, "codex", "bbbbbbbb-2222", codex / "rollout-2026-bbbbbbbb-2222.jsonl"),
                talk(mine, "claude", "*", projects / "star.jsonl")]
        talk("main", "claude", "cccccccc-3333", projects / "cccccccc-3333.jsonl")
        talk("main", "codex", "dddddddd-4444", codex / "rollout-2026-dddddddd-4444.jsonl")
        left = lambda: sorted(p.name for d in (projects, codex) for p in d.iterdir())
        registration_run.forget(reg)                     # its robot is still at work
        print(len(left()))
        for r in runs: db.update("runs", "id", r, {"status": "done", "ended_at": 2})
        registration_run.forget(reg)
        print(left())
    """)
    assert out == ["6", "['cccccccc-3333.jsonl', 'rollout-2026-dddddddd-4444.jsonl', 'star.jsonl']"]


def test_copies_of_an_earlier_build_go_at_the_start_and_at_the_sign_out(tmp_path):
    """Only they: what a link leads to, and everything beside them, stays."""
    homes, other = tmp_path / "app" / "ugs-agents", tmp_path / "other"
    (other / "claude").mkdir(parents=True)
    (other / "claude" / ".credentials.json").write_text("theirs")
    for n in ("one", "two"):
        (homes / n / "claude" / "projects").mkdir(parents=True)
        (homes / n / "claude" / "settings.json").write_text("{}")
        (homes / n / "codex").mkdir()
        (homes / n / "codex" / "auth.json").write_text("codex")
    copies = [homes / "one" / "claude" / ".credentials.json", homes / "two" / "claude" / "..credentials.json.tmp"]
    (homes / "two" / "claude" / ".credentials.json").symlink_to(other / "claude" / ".credentials.json")
    (homes / "linked").symlink_to(other)
    (homes / "three").mkdir()
    (homes / "three" / "claude").symlink_to(other / "claude")
    for c in copies:
        c.write_text("copy")
    before = {p for p in homes.rglob("*")} - set(copies)
    out = app(tmp_path, f"""
        copies = [pathlib.Path(p) for p in {[str(c) for c in copies]!r}]
        print([p.exists() for p in copies])
        for p in copies: p.write_text("copy")
        binary.unlink()                                    # (also when the program is gone)
        runtimes.logout("claude")
        print([p.exists() for p in copies])
    """)
    assert out == ["[False, False]"] * 2
    assert {p for p in homes.rglob("*")} == before and (other / "claude" / ".credentials.json").read_text() == "theirs"


def test_core_a_folder_that_cannot_be_looked_into_keeps_no_app_from_starting(tmp_path, monkeypatch, capsys):
    """Python 3.12, which some of the bundles have, raises there where a newer one says no."""
    from bizbuilder import config
    from hcb_community import agents_own
    copies = [tmp_path / "ugs-agents" / n / "claude" / ".credentials.json" for n in ("closed", "open")]
    for c in copies:
        c.parent.mkdir(parents=True)
        c.write_text("copy")
    real = pathlib.Path.is_symlink

    def is_symlink(p):
        if "closed" in p.parts and p.name != "closed":
            raise PermissionError(13, "Permission denied")
        return real(p)
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(pathlib.Path, "is_symlink", is_symlink)
    agents_own.remove_copies()
    assert [c.exists() for c in copies] == [True, False] and "PermissionError" in capsys.readouterr().out


def test_signing_out_and_deleting_end_the_programs_own_sign_in(tmp_path):
    out = app(tmp_path, """
        login()
        runtimes.logout("claude")
        print("auth logout" in calls()[-1], runtimes.claude_credential(), (runtimes.CLAUDE_CONFIG / ".credentials.json").exists())
        login()
        seen = []
        real = agents_own.runtimes_run = runtimes.subprocess.run
        runtimes.subprocess.run = lambda argv, *a, **kw: (seen.append(argv[-2:]), real(argv, *a, **kw))[1]
        runtimes.delete("claude")
        print(["auth", "logout"] in seen, runtimes.claude_binary(), any(runtimes.CLAUDE_DIR.iterdir()))
    """)
    assert out == ["True None False", "True None False"]


def test_a_sign_in_that_ended_at_anthropic_is_noticed(tmp_path):
    out = app(tmp_path, """
        login()
        asked = lambda: sum(c.startswith("auth status") for c in calls())
        n = asked()
        for _ in range(20): runtimes._ready_claude()
        print(asked() - n)                                 # (asked once a minute at most)
        (runtimes.CLAUDE_CONFIG / "ended").write_text("")
        agents_own._login["at"] -= 100
        print(runtimes._ready_claude()[0])                 # the page does not wait for the program
        end = time.monotonic() + 10
        while runtimes._ready_claude()[0] and time.monotonic() < end: time.sleep(0.05)
        print(runtimes._ready_claude()[0], runtimes.claude_credential())
    """)
    assert out == ["0", "True", "False None"]


def test_a_version_too_old_for_the_default_model(tmp_path):
    out = app(tmp_path, """
        login()
        def version(v):
            (runtimes.CLAUDE_CONFIG / "version").write_text(v); runtimes._versions.clear()
        ready = runtimes._REGISTRY["claude"].ready
        for v in ("2.1.353", "2.1.354", "2.2.0", "nothing"):
            version(v); print(v, ready()[0])
        version("2.1.353")
        for go in (lambda: runtimes._REGISTRY["claude"].prepare({}), lambda: runtimes.terminal_command("claude", "login")):
            try: go()
            except runtimes.NotReady as e: print(e)
        db.set_setting("claude_model", "opus")             # the member's own choice: not ours to refuse
        print(ready()[0], runtimes._REGISTRY["claude"].prepare({}).model)
        print(runtimes.DEFAULTS["claude_version"], runtimes.terminal_command("claude", "install").argv[-1])
    """)
    assert out[:4] == ["2.1.353 False", "2.1.354 True", "2.2.0 True", "nothing True"]
    assert out[4] == out[5] and "2.1.353 is too old" in out[4] and "Reinstall" in out[4]
    assert out[6:] == ["True opus", "2.1.358 2.1.358"]


def test_a_mac_signs_in_with_the_members_real_home(tmp_path):
    """Its Keychain belongs to that folder, and robots run with it."""
    out = app(tmp_path, """
        import types
        agents_own.sys = types.SimpleNamespace(platform="darwin", executable=sys.executable)
        me = str(pathlib.Path.home())
        print(runtimes.terminal_command("claude", "login").env["HOME"] == me, runtimes.claude_credential())
        print(all(f"HOME={me} " in c for c in calls() if c.startswith("auth")), any(c.startswith("auth status") for c in calls()))
    """)
    assert out == ["True None", "True True"]


def test_windows(tmp_path):
    out = app(tmp_path, """
        import types
        binary.rename(binary.with_name("claude.exe"))
        from hcb_community import seams_agents, claude_install
        for m in (agents_own, seams_agents):
            m.sys = types.SimpleNamespace(platform="win32", executable=sys.executable)
        print(pathlib.Path(runtimes.claude_binary()).name)
        cmd = runtimes.terminal_command("claude", "install")
        print(cmd.argv[1:], "hcb_community" in os.listdir(cmd.env["PYTHONPATH"].split(os.pathsep)[-1]))
        print(agents_own.hides()); os.environ["HCB_CLAUDE_WINDOWS"] = "1"; print(agents_own.hides())
        runtimes.remove_claude_binary()
        print(runtimes.claude_binary())
        # the installer: a stand-in for PowerShell that puts the program where Anthropic's would
        ps = pathlib.Path(os.environ["HOME"]) / "powershell"
        ps.write_text('#!/bin/bash\\nprintf "%s\\\\n" "$@" > "$USERPROFILE/args"\\nmkdir -p "$USERPROFILE/.local/bin"\\n'
                      'printf "#!/bin/bash\\\\necho 2.1.358" > "$USERPROFILE/.local/bin/claude.exe"\\nchmod +x "$USERPROFILE/.local/bin/claude.exe"\\n')
        ps.chmod(0o755)
        os.environ["PATH"] = f"{ps.parent}:{os.environ['PATH']}"
        print(claude_install.install("2.1.358"), claude_install.install("1; calc"))
        print((runtimes.CLAUDE_HOME / "args").read_text().splitlines()[-1])
        print(claude_install.environment(str(runtimes.CLAUDE_HOME))["LOCALAPPDATA"].startswith(str(runtimes.CLAUDE_HOME)))
    """)
    assert out[0] == "claude.exe" and out[1] == "['-m', 'hcb_community.claude_install', '2.1.358'] True"
    assert out[2:5] == ["['claude']", "[]", "None"]
    assert "Claude Code 2.1.358 is installed." in out and "0 2" in out
    assert out[-2].endswith("(Invoke-RestMethod -UseBasicParsing 'https://claude.ai/install.ps1'))) '2.1.358'") and out[-1] == "True"


MODELS = {"own/chatgpt/gpt-6.2-sol": "openai", "own/openai/gpt-x": "openai", "own/anthropic/claude-x": "anthropic",
          "own/openrouter/anthropic/claude-x": "anthropic", "own/openrouter/openai/gpt-oss-120b": "openai",
          "own/openrouter/qwen/qwen3": "other", "own/deepseek/deepseek-flash": "other", "own/ollama/qwen3": "local",
          "own/home/llama": "local", "own/away/llama": "other", "own/gone/claude-x": "anthropic", "own/gone/x": "other"}


def test_whose_model_wrote_a_run(tmp_path):
    out = app(tmp_path, """
        from hcb_community import shared
        kinds = {"chatgpt": "chatgpt", "openai": "openai", "anthropic": "anthropic", "openrouter": "openrouter", "deepseek": "deepseek",
                 "ollama": "ollama", "home": "custom", "away": "custom"}
        ids = json.loads(os.environ.get("IDS", "null")) or %r
        shared.write_json("models.json", {"providers": [{"id": p, "kind": k, "label": p, "max_parallel": 1, "created_at": 0,
            "base_url": "https://example.com/v1" if p == "away" else "http://127.0.0.1:9/v1",
            "models": [{"id": i, "model": i.split("/", 2)[2], "label": "x"} for i in ids if i.startswith(f"own/{p}/")]} for p, k in kinds.items()]})
        of = agents_own.source_of
        print(json.dumps({i: of({"runtime": "hyperc", "model": i}) for i in ids}))
        print([of({"runtime": r, "model": ""}) for r in ("codex", "claude", "senior_claude", "senior_openai", "grok")], of(None))
        print(of({"runtime": "hyperc", "model": "deepseek-flash"}))
        vault.put("__p34_key", kind="api_key", secret="test-" + "A" * 32, notes="")
        print(of({"runtime": "hyperc", "model": "deepseek-flash"}), of({"runtime": "hyperc", "model": "claude-opus-5-6"}))
    """ % list(MODELS))
    assert json.loads(out[0]) == MODELS
    assert out[1] == "['openai', 'anthropic', 'anthropic', 'openai', 'other'] other"
    assert out[2] != "hyperc" and out[3] == "hyperc anthropic"


def test_the_running_app(tmp_path):
    """The state the page reads, and the same sign-in through the app's own routes."""
    with hyperc() as h, App(tmp_path, hyperc=h, env={"CLAUDE": CLAUDE}) as a:
        a.http.headers["X-HCB-Client"] = "app"
        a.post("/api/skip")
        s = a.state()
        assert s["agents"]["claude"]["installed"] is False and s["agents"]["robots"] == "hyperc" and s["chatgpt"]["state"] == "out"
        b = a.home / "agents/claude/home/.local/bin/claude"
        b.parent.mkdir(parents=True)
        b.write_text(CLAUDE)
        b.chmod(0o755)
        t = a.post("/api/agents/claude/terminal", {"purpose": "login"})
        assert t.status_code == 200, t.text
        tid = t.json().get("id") or t.json()["terminal"]["id"]
        assert a.post(f"/api/terminal/{tid}/input", {"data": "good\n"}).status_code == 200
        until(lambda: a.state()["agents"]["claude"]["ready"])
        assert a.post("/api/agents/use", {"runtime": "claude"}).status_code == 200
        assert a.state()["agents"]["robots"] == "claude"
        assert "SECRETSECRET" not in a.said and UI


@pytest.mark.parametrize("name", ["claude_install", "agents_own", "chatgpt"])
def test_no_setup_token_and_no_claude_sign_in_of_our_own(name):
    text = (ROOT / "community" / "hcb_community" / f"{name}.py").read_text()
    for never in ("setup-token", "claude.ai/oauth", "console.anthropic.com/oauth", "sk-ant-oat"):
        assert never not in text
