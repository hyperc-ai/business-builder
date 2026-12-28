"""The locks the runtime is built from: whole, for the right system, and in step with the hosted app."""
from __future__ import annotations

import json
import pathlib
import re
import sys
import tomllib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "community" / "runtime"
sys.path.insert(0, str(RUNTIME))

import build  # noqa: E402
import sources  # noqa: E402
import update_lock  # noqa: E402

LOCK = json.loads((RUNTIME / "runtime.lock.json").read_text(encoding="utf-8"))


def lines(text: str) -> list[str]:
    return [x.split("#")[0].strip() for x in text.splitlines() if x.split("#")[0].strip()]


def test_the_bundle_asks_for_what_the_app_asks_for():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    head = (RUNTIME / "requirements.in").read_text(encoding="utf-8").split("# Windows only")[0]
    assert lines(head) == [*project["dependencies"], *project["optional-dependencies"]["browser"]]


def test_codex_and_dsh_are_the_hosted_ones():
    install = ROOT / "deploy" / "vm" / "install.sh"
    if not install.is_file():
        pytest.skip("this tree has no hosted installer")
    text = install.read_text(encoding="utf-8")
    assert re.search(r'^\s*CODEX_VERSION="([\d.]+)"', text, re.M)[1] == LOCK["codex"]["version"] == update_lock.CODEX
    assert re.search(r"^DSH_VERSION=(\S+)", text, re.M)[1] == LOCK["dsh"]["version"] == update_lock.DSH
    assert re.search(r"^DSH_WHEEL_SHA256=(\S+)", text, re.M)[1] == LOCK["dsh"]["platforms"]["linux-x64"]["sha256"]


@pytest.mark.parametrize("platform", build.PLATFORMS)
def test_every_wheel_is_locked_and_fits_its_platform(platform):
    python = LOCK["python"]["platforms"][platform]["version"]
    wheels = build.read_lock(platform)
    assert len({w["name"] for w in wheels}) == len(wheels) > 35
    for w in wheels:
        assert w["url"].startswith("https://files.pythonhosted.org/packages/")
        assert update_lock.wheel_rank(build.file_name(w["url"]), platform, python), w["url"]
    without = {w["name"] for w in build.read_lock(platform, local_model=False)}
    dropped = {w["name"] for w in wheels} - without
    assert {"scipy", "scikit-learn"} < dropped and not dropped & {"numpy", "pandas", "pyarrow", "fastapi", "playwright"}
    assert not {"nvidia-nccl-cu12", "nvidia-nccl-cu13"} & {w["name"] for w in wheels}


def test_the_platforms_hold_the_same_versions():
    versions: dict[str, set] = {}
    for platform in build.PLATFORMS:
        for w in build.read_lock(platform):
            versions.setdefault(w["name"], set()).add(build.file_name(w["url"]).split("-")[1])
    assert {k: v for k, v in versions.items() if len(v) > 1} == {}


def test_every_other_download_has_a_digest_and_an_official_address():
    hosts = ("https://github.com/astral-sh/", "https://github.com/openai/", "https://github.com/git-for-windows/",
             "https://files.pythonhosted.org/", "https://raw.githubusercontent.com/")
    seen = 0

    def walk(node):
        nonlocal seen
        if isinstance(node, dict):
            if "url" in node:
                seen += 1
                assert node["url"].startswith(hosts) and re.fullmatch("[0-9a-f]{64}", node["sha256"]) and node["size"] > 0
            for v in node.values():
                walk(v)
    walk(LOCK)
    assert seen >= 17
    for platform in build.PLATFORMS:
        assert LOCK["python"]["platforms"][platform]["version"] in LOCK["python"]["compilers"]


def test_the_source_code_of_the_windows_programs_is_locked():
    lock = sources.read()
    assert lock["archive"] == LOCK["git"]["platforms"]["win-x64"]["sha256"]
    held = [name for p in lock["packages"] for name in p["holds"]]
    assert len(held) == len(set(held)) > 150
    for p in lock["packages"]:
        assert p["url"].startswith(("https://repo.msys2.org/", "https://github.com/git-for-windows/pacman-repo/releases/download/"))
        assert build.file_name(p["url"]).startswith(f"{p['name']}-{p['version']}.src.tar.")
        assert re.fullmatch("[0-9a-f]{64}", p["sha256"]) and p["size"] > 0 and p["license"] and p["holds"]
    by = {name: p["name"] for p in lock["packages"] for name in p["holds"]}
    assert (by["usr/bin/ls.exe"], by["usr/bin/msys-2.0.dll"], by["cmd/git.exe"], by["ucrt64/bin/libintl-8.dll"]) == \
        ("coreutils", "msys2-runtime", "mingw-w64-git", "mingw-w64-gettext")
    ours = [p for p in lock["packages"] if p["name"] in ("bash", "msys2-runtime", "mingw-w64-git")]
    assert all("git-for-windows" in p["url"] for p in ours)     # MSYS2 has packages of the same name and other contents


@pytest.mark.parametrize("better, worse, platform, python", [
    ("a-1-cp314-cp314-manylinux_2_28_x86_64.whl", "a-1-cp314-cp314-manylinux_2_17_x86_64.whl", "linux-x64", "3.14.1"),
    ("a-1-cp314-cp314-manylinux2014_x86_64.whl", "a-1-cp311-abi3-manylinux_2_28_x86_64.whl", "linux-x64", "3.14.1"),
    ("a-1-cp311-abi3-manylinux_2_28_x86_64.whl", "a-1-py3-none-any.whl", "linux-x64", "3.14.1"),
    ("a-1-cp314-cp314-macosx_14_0_arm64.whl", "a-1-cp314-cp314-macosx_11_0_arm64.whl", "mac-arm64", "3.14.1"),
    ("a-1-cp314-cp314-macosx_11_0_arm64.whl", "a-1-cp314-cp314-macosx_11_0_universal2.whl", "mac-arm64", "3.14.1"),
    ("a-1-cp312-cp312-win_amd64.whl", "a-1-py3-none-win_amd64.whl", "win-x64", "3.12.1"),
])
def test_the_better_wheel_is_chosen(better, worse, platform, python):
    assert update_lock.wheel_rank(better, platform, python) > update_lock.wheel_rank(worse, platform, python)


@pytest.mark.parametrize("name, platform, python", [
    ("a-1-cp314-cp314-manylinux_2_39_x86_64.whl", "linux-x64", "3.14.1"),      # newer glibc than promised
    ("a-1-cp314-cp314-musllinux_1_2_x86_64.whl", "linux-x64", "3.14.1"),
    ("a-1-cp314-cp314t-manylinux_2_28_x86_64.whl", "linux-x64", "3.14.1"),     # the free-threaded build
    ("a-1-cp315-abi3-manylinux_2_28_x86_64.whl", "linux-x64", "3.14.1"),
    ("a-1-cp314-cp314-macosx_15_0_arm64.whl", "mac-arm64", "3.14.1"),
    ("a-1-cp314-cp314-macosx_14_0_x86_64.whl", "mac-arm64", "3.14.1"),
    ("a-1-cp314-cp314-win_amd64.whl", "win-x64", "3.12.1"),
    ("a-1-cp312-cp312-win_arm64.whl", "win-x64", "3.12.1"),
])
def test_a_wheel_that_would_not_run_is_refused(name, platform, python):
    assert update_lock.wheel_rank(name, platform, python) is None
