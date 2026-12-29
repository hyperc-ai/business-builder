"""What holds on every system: the layer leaves Linux and macOS alone, and its text rules."""
import os
import pathlib
import re
import subprocess
import sys
import types

import pytest

import winposix
from winposix import pwsh

HERE = pathlib.Path(winposix.__file__).resolve().parent


@pytest.mark.skipif(sys.platform == "win32", reason="for the other systems")
def test_it_does_nothing_elsewhere():
    code = ("import os, sys, pathlib, subprocess; a = (os.open, os.kill, os.path.join, open, len(sys.meta_path));"
            "import winposix; assert winposix.install() is False;"
            "assert a == (os.open, os.kill, os.path.join, open, len(sys.meta_path));"
            "assert not [m for m in sys.modules if m.startswith('winposix.')], 'a part was loaded'")
    r = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(HERE.parent)}, capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr


def test_the_apps_stop_handler_finds_every_signal_function(monkeypatch):
    """The app calls them before it serves a page: one that Windows' own module lacks, and the layer too, ends the start."""
    from winposix import hooks
    monkeypatch.setattr(hooks, "real", {})
    m = types.SimpleNamespace(signal=None, getsignal=None, raise_signal=None)          # what Windows' own module has
    hooks._signal(m)
    text = (pathlib.Path(__file__).resolve().parents[3] / "bizbuilder" / "codex_runner.py").read_text(encoding="utf-8")
    used = set(re.findall(r"(?<![\w.])signal\.([a-z_]\w*)\(", text))
    assert "siginterrupt" in used and [n for n in sorted(used) if not hasattr(m, n)] == []


def test_every_robot_on_codex_hears_that_its_shell_is_bash():
    """Codex says "powershell" in every conversation on Windows. These are the app's instructions of its Codex robots."""
    from winposix import hooks
    app = pathlib.Path(__file__).resolve().parents[3] / "bizbuilder"
    if not app.is_dir():                                                     # (a built bundle: the app is beside the layer)
        app = HERE.parent / "bizbuilder"
    text = {n: (app / f"{n}.py").read_text(encoding="utf-8") for n in ("codex_runner", "senior", "bot/codex", "bizchat_harness")}
    assert re.search(r"^WAIT_RULE = ", text["codex_runner"], re.M) and re.search(r"else \[\]\), WAIT_RULE\]", text["codex_runner"])
    assert "codex_runner.WAIT_RULE])" in text["bizchat_harness"]
    assert re.search(r"^REVIEW_DEVELOPER = ", text["senior"], re.M) and "_toml(codex_runner.DEVELOPER_INSTRUCTIONS)" in text["senior"]
    assert re.search(r"^DEVELOPER_INSTRUCTIONS = ", text["bot/codex"], re.M)
    assert not {"codex_runner", "senior", "bot.codex"} - {n.partition(".")[2] for n in hooks._AFTER if n.startswith("bizbuilder.")}

    runner = types.SimpleNamespace(_strip_shell=lambda cmd: cmd, WAIT_RULE="Wait.", DEVELOPER_INSTRUCTIONS="Go on.", other=5)
    senior = types.SimpleNamespace(codex_runner=runner, REVIEW_DEVELOPER="Review.")
    bot = types.SimpleNamespace(DEVELOPER_INSTRUCTIONS="Answer.")
    hooks._codex_runner(runner), hooks._senior(senior), hooks._bot_codex(bot)
    assert runner.WAIT_RULE == "Wait. " + pwsh.RULE and "commands run in bash" in pwsh.RULE
    assert senior.REVIEW_DEVELOPER == "Review. " + pwsh.RULE and bot.DEVELOPER_INSTRUCTIONS == "Answer. " + pwsh.RULE
    assert senior.codex_runner.DEVELOPER_INSTRUCTIONS == "Go on. " + pwsh.RULE and senior.codex_runner.other == 5
    assert runner.DEVELOPER_INSTRUCTIONS == "Go on."                         # (Claude Code and DSH get this one too)


def test_a_mail_servers_root_is_known_before_windows_needed_it():
    import ssl

    from winposix import hooks
    certifi = pytest.importorskip("certifi")
    asked = []

    class Context:
        def load_default_certs(self, purpose=ssl.Purpose.SERVER_AUTH):
            asked.append("the system's")

        def load_verify_locations(self, cafile):
            asked.append(cafile)
    hooks._ssl(types.SimpleNamespace(SSLContext=Context, Purpose=ssl.Purpose))
    Context().load_default_certs()
    Context().load_default_certs(ssl.Purpose.CLIENT_AUTH)
    assert asked == ["the system's", certifi.where(), "the system's"]


def test_the_pth_starts_it():
    # in the source tree inside the package; in a built bundle beside it (community/runtime/build.py puts it there)
    pth = next(p for p in (HERE / "hcb_winposix.pth", HERE.parent / "hcb_winposix.pth") if p.is_file())
    lines = pth.read_text().splitlines()
    assert lines == ["import winposix; winposix.install()"]          # one line: site runs each `import` line by itself


@pytest.mark.parametrize("version", [(3, 11, 9), (3, 13, 1), (3, 14, 0)])
def test_another_python_is_refused_in_clear_words(version):
    code = ("import sys, collections\n"
            "import winposix\n"
            "V = collections.namedtuple('V', 'major minor micro releaselevel serial')\n"
            f"sys.platform = 'win32'; sys.version = '{'.'.join(map(str, version))} (main)'\n"
            f"sys.version_info = V(*{version}, 'final', 0)\n"
            "winposix._done = False\n"
            "winposix.install()\n"
            "print('went on')")
    r = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(HERE.parent)}, capture_output=True,
                       text=True)
    assert r.returncode == 3 and "went on" not in r.stdout
    assert "needs Python 3.12" in r.stderr and ".".join(map(str, version)) in r.stderr and "Install the app again" in r.stderr


WRAPPED = pwsh.UTF8 + "\n"


@pytest.mark.parametrize("shown, command", [
    (f"\"C:\\\\Program Files\\\\hb\\\\python\\\\pwsh.exe\" -NoProfile -Command '{WRAPPED}hcb me'", "hcb me"),
    (f"/c/x/pwsh -Command '{WRAPPED}echo \"a b\" | wc -c'", 'echo "a b" | wc -c'),
    ("pwsh.exe -Command 'ls -la'", "ls -la"),
    ("pwsh.exe -Command ls", "ls"),
    ("bash -lc 'ls'", None), ("ls -la", None), ("", None),
])
def test_the_page_shows_the_command_itself(shown, command):
    assert pwsh.inner(shown) == command


def test_the_programs_are_what_the_source_gives():
    pytest.importorskip("ziglang", reason="uv run --no-project --with ziglang==0.17.1")
    r = subprocess.run([sys.executable, str(HERE / "native/build.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("name", ["hcb", "jq"])
def test_a_script_for_bash_has_unix_line_ends(name):
    data = (HERE / "bin" / name).read_bytes()
    assert data.startswith(b"#!/usr/bin/bash\n") and b"\r" not in data
