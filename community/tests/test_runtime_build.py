"""The builder's own steps, on small real files: fetching, unpacking, the app's copy, byte code, launchers."""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import threading
import tomllib
import zipfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "community" / "runtime"
sys.path.insert(0, str(RUNTIME))

import build  # noqa: E402
import notices  # noqa: E402
import sources  # noqa: E402

DATA = os.urandom(300_000)
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def server():
    """Serves DATA; `cut` ends that many first answers after 100,000 bytes, as a dropped line does."""
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            self.server.asked.append(start)
            if self.path == "/missing":
                return self.send_error(404)
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(DATA) - start))
            self.end_headers()
            if self.server.cut:
                self.server.cut -= 1
                self.wfile.write(DATA[start:start + 100_000])
            else:
                self.wfile.write(DATA[start:])

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    s.asked, s.cut = [], 0
    threading.Thread(target=s.serve_forever, daemon=True).start()
    s.url = f"http://127.0.0.1:{s.server_port}/a%2Bb.bin"
    yield s
    s.shutdown()


def test_a_dropped_download_goes_on_from_where_it_stopped(server, tmp_path, monkeypatch):
    monkeypatch.setattr(build.time, "sleep", lambda s: None)
    server.cut = 2
    p = build.fetch(server.url, DIGEST, tmp_path)
    assert p.read_bytes() == DATA and p.name.endswith("-a+b.bin")
    assert server.asked == [0, 100_000, 200_000]
    build.fetch(server.url, DIGEST, tmp_path)                 # from the cache now
    assert len(server.asked) == 3
    p.write_bytes(DATA[:-1] + b"x")                           # damaged on the disk: noticed and fetched again
    assert build.fetch(server.url, DIGEST, tmp_path).read_bytes() == DATA and len(server.asked) == 4


def test_other_bytes_than_the_locked_ones_are_never_used(server, tmp_path):
    with pytest.raises(SystemExit, match="not the locked one"):
        build.fetch(server.url, "0" * 64, tmp_path)
    with pytest.raises(SystemExit, match="answered 404"):
        build.fetch(server.url.replace("a%2Bb.bin", "missing"), DIGEST, tmp_path)
    with pytest.raises(SystemExit, match="no SHA-256"):
        build.fetch(server.url, "", tmp_path)
    assert list(tmp_path.iterdir()) == []


def tar(path: pathlib.Path, *members: tuple) -> pathlib.Path:
    with tarfile.open(path, "w:gz") as t:
        for name, kind, value in members:
            info = tarfile.TarInfo(name)
            info.mode = 0o755 if name.endswith("tool") else 0o600
            if kind == "file":
                info.size = len(value)
                t.addfile(info, io.BytesIO(value))
            else:
                info.type, info.linkname = kind, value
                t.addfile(info)
    return path


def test_hard_links_become_files_even_when_their_target_stays_out(tmp_path):
    a = tar(tmp_path / "a.tgz", ("top/doc/tool", "file", b"1"), ("top/bin/x", tarfile.LNKTYPE, "top/doc/tool"),
            ("top/bin/y", tarfile.LNKTYPE, "top/bin/x"), ("top/bin/s", tarfile.SYMTYPE, "x"), ("other/z", "file", b"2"))
    out = tmp_path / "out"
    build.untar(a, out, wanted=lambda n: "/doc/" not in n, strip="top/")
    assert {p.relative_to(out).as_posix() for p in out.rglob("*") if not p.is_dir()} == {"bin/x", "bin/y", "bin/s"}
    assert (out / "bin/y").read_bytes() == b"1" and os.readlink(out / "bin/s") == "x"
    assert (out / "bin/y").stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("member", [("../up", "file", b"x"), ("in/../../up", "file", b"x"),
                                    ("l", tarfile.SYMTYPE, "/etc/passwd"), ("l", tarfile.SYMTYPE, "../../up")])
def test_an_archive_cannot_write_or_point_outside(tmp_path, member):
    with pytest.raises(tarfile.FilterError):
        build.untar(tar(tmp_path / "a.tgz", member), tmp_path / "out")
    assert not (tmp_path / "up").exists()


def wheel(path: pathlib.Path, files: dict[str, bytes]) -> pathlib.Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o755 if name.endswith("tool") else 0o644) << 16
            z.writestr(info, data)
    return path


def test_a_wheel_is_unpacked_without_its_scripts(tmp_path):
    w = wheel(tmp_path / "a-1-py3-none-any.whl", {
        "a/__init__.py": b"", "a/tool": b"#!", "a-1.data/purelib/b.py": b"", "a-1.data/scripts/a": b"#!python",
        "a-1.data/headers/a.h": b"", "a-1.dist-info/METADATA": b""})
    site = tmp_path / "site"
    build.install_wheel(w, site)
    assert sorted(p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()) == \
        ["a-1.dist-info/METADATA", "a/__init__.py", "a/tool", "b.py"]
    assert (site / "a/tool").stat().st_mode & 0o111 and not (site / "b.py").stat().st_mode & 0o111
    with pytest.raises(SystemExit, match="unsafe path"):
        build.install_wheel(wheel(tmp_path / "b-1-py3-none-any.whl", {"b/../../x": b""}), site)


def test_pruning_never_takes_a_part_of_python_itself(tmp_path):
    """On Windows and macOS `lib` and `Lib` are one folder: "lib/thread*" took threading.py away once."""
    import re
    needed = ["Lib/threading.py", "Lib/sqlite3/__init__.py", "Lib/tkinter_not.py", "Lib/ensurepip/__init__.py", "python.exe",
              "DLLs/_sqlite3.pyd", "DLLs/_ssl.pyd", "DLLs/libcrypto-3-x64.dll", "Lib/testing.py"]
    for pattern in build.PRUNE_WINDOWS:
        as_disk = re.compile(re.escape(pattern).replace(r"\*", "[^/]*"), re.I)
        assert not [n for n in needed if as_disk.fullmatch(n) or as_disk.fullmatch(n.rpartition("/")[0])], pattern
    for name in ("Lib/threading.py", "lib/thread3.0/x", "lib/python3.14/threading.py", "lib/python3.14/tkinter/x"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    build.remove(tmp_path, build.PRUNE_POSIX)
    left = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert {"Lib/threading.py", "lib/python3.14/threading.py"} == left


def test_pruning_leaves_what_torch_starts_with(tmp_path):
    keep = ["torch/__init__.py", "torch/lib/libtorch_cpu.so", "torch/lib/torch_cpu.dll", "torch/lib/libgomp.so.1", "torch/lib/libshm.so",
            "torch/lib/libiomp5md.dll", "torch/bin/torch_shm_manager", "torch/testing/__init__.py", "torch-2.dist-info/licenses/LICENSE"]
    go = ["torch/include/a.h", "torch/share/cmake/x", "torch/test/a", "torch/bin/protoc", "torch/bin/HashStoreTest", "torch/lib/torch_cpu.lib",
          "torch/lib/libgfortran.so.5", "torch/lib/libiompstubs5md.dll", "torch-2.dist-info/licenses/third_party/a/LICENSE"]
    for name in keep + go:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    build.remove(tmp_path, build.PRUNE_PACKAGES)
    assert {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()} == set(keep)


def test_microsofts_library_and_the_licences_torch_does_not_carry(tmp_path):
    top = "msvc_runtime-1.data/data/"
    w = wheel(tmp_path / "msvc_runtime-1-py3-none-any.whl", {
        **{top + n: n.encode() for n in ("msvcp140.dll", "msvcp140_atomic_wait.dll", "vcruntime140_threads.dll", "vcamp140.dll")},
        top + "Scripts/msvcp140.dll": b"copy", "msvc_runtime-1.dist-info/licenses/LICENSE": b"terms"})
    (tmp_path / "lib").mkdir()
    build.put_vcruntime(w, tmp_path / "lib")
    assert {p.name: p.read_text() for p in (tmp_path / "lib").iterdir()} == \
        {n: n for n in ("msvcp140.dll", "msvcp140_atomic_wait.dll", "vcruntime140_threads.dll")}
    notices._texts(w, tmp_path / "vcruntime")
    assert (tmp_path / "vcruntime/LICENSE.txt").read_text() == "terms"
    with pytest.raises(SystemExit, match="has no licence text"):
        notices._texts(wheel(tmp_path / "b-1-py3-none-any.whl", {"b.py": b""}), tmp_path / "b")


def test_the_app_is_copied_as_an_installer_would_less_the_operators_tool(tmp_path):
    build.copy_app(ROOT, "linux-x64", tmp_path)
    got = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    app = {n for n in got if n.startswith("bizbuilder/")}
    folder = ROOT / "bizbuilder"
    wanted = {p.relative_to(ROOT).as_posix() for p in folder.rglob("*.py")}
    for pattern in tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]["bizbuilder"]:
        wanted |= {p.relative_to(ROOT).as_posix() for p in folder.glob(pattern) if p.is_file() and "__pycache__" not in p.parts}
    assert app == wanted - {"bizbuilder/training_archive.py"}
    assert "hcb_community/__init__.py" in got and not any(n.startswith("winposix") or n.endswith(".pth") for n in got)
    assert not any("__pycache__" in n for n in got)


def test_windows_gets_its_layer_and_the_file_that_starts_it(tmp_path):
    build.copy_app(ROOT, "win-x64", tmp_path)
    assert (tmp_path / "winposix/__init__.py").is_file()
    assert [p.name for p in tmp_path.glob("*.pth")] == ["hcb_winposix.pth"]
    assert {p.name for p in (tmp_path / "winposix").iterdir() if p.is_dir()} == {"bin", "dsh", "modules"}   # no tests, no tools


def compiled(root: pathlib.Path, mode: str, name: str) -> pathlib.Path:
    r = subprocess.run([sys.executable, "-I", "-S", "-B", str(RUNTIME / "compile_tree.py"), str(root)],
                       input=f"{mode} {name}", capture_output=True, text=True, check=True)
    assert r.stdout == ""
    return pathlib.Path(importlib.util.cache_from_source(str(root / name)))


def answer(folder: pathlib.Path) -> str:
    return subprocess.run([sys.executable, "-B", "-c", "import m; print(m.f(), m.f.__code__.co_filename)"], cwd=folder,
                          capture_output=True, text=True, check=True).stdout.strip()


def test_byte_code_follows_a_kit_that_was_edited_and_names_no_build_folder(tmp_path):
    for mode in ("u", "c"):
        folder = tmp_path / mode
        folder.mkdir()
        (folder / "m.py").write_text("def f():\n    return 1\n")
        pyc = compiled(folder, mode, "m.py")
        assert str(tmp_path).encode() not in pyc.read_bytes()
        assert answer(folder) == f"1 {folder / 'm.py'}"         # Python puts the real place in
        (folder / "m.py").write_text("def f():\n    return 2\n")
    assert answer(tmp_path / "c").startswith("2 ")            # the app copies kits, robots edit them
    assert answer(tmp_path / "u").startswith("1 ")            # the bundle's own files never change


def test_a_module_that_cannot_be_compiled_is_named(tmp_path):
    (tmp_path / "bad.py").write_text("def (:\n")
    r = subprocess.run([sys.executable, "-I", "-S", "-B", str(RUNTIME / "compile_tree.py"), str(tmp_path)],
                       input="u bad.py", capture_output=True, text=True)
    assert r.stdout.startswith("bad.py: ")


# ---- the source code of the Windows programs

def test_a_program_without_a_locked_source_is_named(tmp_path):
    shutil.copy(ROOT / "community/winposix/bin/hcb.exe", tmp_path / "ls.exe")
    (tmp_path / "egrep").write_text("#!/bin/sh\n")                         # a script is its own source
    lock = {"archive": "aa", "packages": [{"holds": ["ls.exe"]}]}
    assert sources.programs(tmp_path) == ["ls.exe"] and sources.problems(tmp_path, "aa", lock) == []
    assert "another release" in sources.problems(tmp_path, "bb", lock)[0]
    (tmp_path / "ls.exe").rename(tmp_path / "new.dll")
    assert sources.problems(tmp_path, "aa", lock) == ["it names no source for new.dll"]


def test_the_sources_are_collected_in_one_file(server, tmp_path):
    lock = {"archive": "aa", "packages": [{"name": "a", "version": "1-2", "license": "GPL", "url": server.url, "sha256": DIGEST,
                                           "size": len(DATA), "holds": ["usr/bin/a.exe"]}]}
    to = [tmp_path / "x/B-0.1-win-x64-sources.tar", tmp_path / "y/B-0.1-win-x64-sources.tar"]
    for t in to:
        sources.collect(lock, t, tmp_path / "cache", 1_700_000_000)
    with tarfile.open(to[0]) as tar:
        assert tar.getnames() == ["B-0.1-win-x64-sources/README.txt", "B-0.1-win-x64-sources/a+b.bin"]
        assert tar.extractfile(tar.getmembers()[1]).read() == DATA
        readme = tar.extractfile(tar.getmembers()[0]).read().decode()
    assert server.url in readme and "a.exe" in readme
    assert to[0].read_bytes() == to[1].read_bytes() and [p.name for p in to[0].parent.iterdir()] == [to[0].name]
    lock["packages"][0]["sha256"] = "0" * 64
    with pytest.raises(SystemExit, match="not the locked one"):
        sources.collect(lock, tmp_path / "z/B.tar", tmp_path / "cache", 0)
    assert not (tmp_path / "z").exists()


# ---- launchers

@pytest.fixture
def beside(tmp_path):
    """A folder as the bundle's python/bin, under a name a shell script could trip over."""
    folder = tmp_path / "a b (ü)" / "bin"
    folder.mkdir(parents=True)
    (folder / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    for name in ("hcb", "timeout"):
        shutil.copy(RUNTIME / "launchers" / name, folder / name)
    for p in folder.iterdir():
        p.chmod(0o755)
    return folder


posix = pytest.mark.skipif(sys.platform == "win32", reason="the launchers of Linux and macOS")


@posix
def test_hcb_starts_through_a_link_and_ignores_modules_of_the_folder_it_runs_in(beside, tmp_path):
    (tmp_path / "json.py").write_text("raise SystemExit('the wrong json')")
    (tmp_path / "link").symlink_to(beside / "hcb")
    r = subprocess.run([str(tmp_path / "link"), "--help"], cwd=tmp_path, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert r.returncode == 0 and "robot interface" in r.stdout, r.stderr


def test_the_members_own_packages_are_left_out(tmp_path):
    """The path as Python makes it: its library, the user's packages, what their .pth files name, then our packages.
    (smoke.py plants such packages for a whole bundle.)"""
    ours = tmp_path / "site-packages"
    ours.mkdir()
    shutil.copy(RUNTIME / "launchers" / "sitecustomize.py", ours)
    code = ("import site, sys; ours, mode = sys.argv[1:]; user = site.getusersitepackages(); lib = sys.path[-1]\n"
            "site.ENABLE_USER_SITE = mode != 'off'\n"
            "sys.path[:] = [lib, *([] if mode == 'none' else [user, '/more']), ours, '/ours too']\n"
            "file = ours + '/sitecustomize.py'; exec(open(file, encoding='utf-8').read(), {'__file__': file})\n"
            "print(sys.path == [lib, ours, '/ours too'], site.ENABLE_USER_SITE)")
    env = {**os.environ, "PYTHONUSERBASE": str(tmp_path / "base")}
    said = {mode: subprocess.run([sys.executable, "-c", code, str(ours), mode], env=env, capture_output=True, text=True,
                                 check=True).stdout.strip() for mode in ("on", "none", "off")}
    assert said == {"on": "True False", "none": "True False", "off": "False False"}     # off: nothing is touched


@posix
def test_timeout_answers_as_the_one_of_linux(beside, tmp_path):
    def run(*argv, **kw):
        return subprocess.run([str(beside / "timeout"), *argv], capture_output=True, text=True, timeout=30, **kw)

    assert run("5", "sh", "-c", "cat; exit 7", input="in").returncode == 7
    assert run("5", "sh", "-c", "cat", input="in").stdout == "in"
    assert run("0.3", "sleep", "10").returncode == 124
    assert run("--preserve-status", "0.3", "sleep", "10").returncode == 143
    assert run("-s", "KILL", "0.3", "sleep", "10").returncode == 137
    assert run("-k", "0.3", "0.3", "sh", "-c", "trap '' TERM; while :; do sleep 0.1; done").returncode == 137
    assert run("5", "no-such-program-here").returncode == 127
    assert run("5", str(tmp_path)).returncode == 126
    bad = run("soon", "true")
    assert bad.returncode == 125 and "Use: timeout" in bad.stderr


@posix
def test_timeout_ends_what_the_command_started(beside, tmp_path):
    mark = tmp_path / "late"
    r = subprocess.run([str(beside / "timeout"), "0.5", "sh", "-c", f"(sleep 1.5; echo > '{mark}') & wait"], timeout=30)
    assert r.returncode == 124
    build.time.sleep(2)
    assert not mark.exists()
