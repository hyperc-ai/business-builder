"""A built bundle, checked and used. Name it in HCB_RUNTIME_BUNDLE (community/runtime/build.py makes one); the tests are
skipped without. Building takes a minute and about 2 GB, so it is a step of its own and not a part of every test run."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

RUNTIME = pathlib.Path(__file__).resolve().parents[1] / "runtime"
sys.path.insert(0, str(RUNTIME))

import build  # noqa: E402
import check  # noqa: E402
import sources  # noqa: E402

# (conftest.py clears HCB_* for the app; the name is read from the process as it was started)
NAMED = os.environ.get("HCB_RUNTIME_BUNDLE") or os.environ.get("RUNTIME_BUNDLE")
pytestmark = pytest.mark.skipif(not NAMED, reason="set RUNTIME_BUNDLE to a built runtime")
BUNDLE = pathlib.Path(NAMED or ".").resolve()


def facts() -> dict:
    return json.loads((BUNDLE / "runtime.json").read_text(encoding="utf-8"))


def test_nothing_is_wrong_with_its_files():
    assert check.problems(BUNDLE, secrets=check.builder_home()) == []


def test_it_holds_what_its_lock_says():
    platform = facts()["platform"]
    site = next(BUNDLE.glob("python/lib/python3*/site-packages"), BUNDLE / "python/Lib/site-packages")
    have = {p.name.removesuffix(".dist-info").rpartition("-")[0].lower().replace("_", "-") for p in site.glob("*.dist-info")}
    want = {w["name"].lower().replace("_", "-") for w in build.read_lock(platform, facts()["local_model"])}
    assert have == want | {"pip"}
    assert not list(BUNDLE.rglob("training_archive*"))
    notice = (BUNDLE / "licenses/NOTICE.txt").read_text(encoding="utf-8")
    for name in want:
        assert any((BUNDLE / "licenses/python-packages" / name).rglob("*")), name
        assert f"licenses/python-packages/{name}/" in notice
    if facts()["local_model"]:
        for part, on in (("mkl", platform != "mac-arm64"), ("openmp", platform == "win-x64"), ("vcruntime", platform == "win-x64")):
            assert (BUNDLE / "licenses" / part / "LICENSE.txt").is_file() == on == (f"licenses/{part}/" in notice), part
    if platform == "win-x64":
        packages = sources.read()["packages"]
        assert sources.programs(BUNDLE / "git") == sorted(name for p in packages for name in p["holds"])
        assert [p["url"] for p in packages if p["url"] not in notice] == [] and "win-x64-sources.tar" in notice


@pytest.mark.skipif(not NAMED or facts()["platform"] != build.host(), reason="the bundle is for another system")
def test_every_part_of_it_works():
    r = subprocess.run([sys.executable, str(RUNTIME / "smoke.py"), str(BUNDLE)], capture_output=True, text=True, timeout=900)
    last = [x for x in r.stdout.splitlines() if x.startswith("SMOKE ")]
    assert last, r.stdout[-2000:] + r.stderr[-2000:]
    said = json.loads(last[0][6:])
    assert said["ok"], [s for s in said["steps"] if not s["ok"]]
