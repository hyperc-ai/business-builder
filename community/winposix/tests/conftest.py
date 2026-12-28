"""The layer's tests. Files named test_win_* need Windows and run there with the bundle's own Python, the layer in its
site-packages (README.md says how); elsewhere they are left out."""
import os
import pathlib
import shutil
import sys
import tempfile

import pytest

WINDOWS = sys.platform == "win32"
collect_ignore_glob = [] if WINDOWS else ["test_win_*"]
if not WINDOWS:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
# The app takes its folders when it is first imported, which a test file may do before any fixture
SCRATCH = tempfile.mkdtemp(prefix="hcb-winposix-")
os.environ.update(HCB_HOME=os.path.join(SCRATCH, "h"), HCB_WORKDIR=os.path.join(SCRATCH, "w"))


def pytest_unconfigure():
    shutil.rmtree(SCRATCH, ignore_errors=True)


@pytest.fixture(autouse=True)
def _own_home(tmp_path_factory, monkeypatch):
    """Never the data of an installed app."""
    d = tmp_path_factory.mktemp("home")
    for k, v in {"HCB_HOME": d / "h", "HCB_WORKDIR": d / "w", "HCB_WORKSPACE": d / "none"}.items():
        monkeypatch.setenv(k, os.fspath(v))
    monkeypatch.setenv("HCB_EDITION", "community")


@pytest.fixture
def python():
    """Run a piece of Python in a process of its own: (exit code, output)."""
    import subprocess

    def run(code, *args, timeout=60, **k):
        r = subprocess.run([sys.executable, "-X", "utf8", "-c", code, *args], capture_output=True, text=True,
                           timeout=timeout, **k)
        return r.returncode, (r.stdout + r.stderr).strip()
    return run
