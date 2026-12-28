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


def test_the_hcb_script_has_unix_line_ends():
    data = (HERE / "bin/hcb").read_bytes()
    assert data.startswith(b"#!/usr/bin/bash\n") and b"\r" not in data
