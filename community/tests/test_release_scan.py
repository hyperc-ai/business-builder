"""The scan of an unpacked installer (community/release/scan_bundle.py)."""
import gzip
import io
import json
import pathlib
import struct
import subprocess
import sys
import zipfile

import pytest

RELEASE = pathlib.Path(__file__).resolve().parents[1] / "release"
sys.path.insert(0, str(RELEASE))
import leaks                                                                                               # noqa: E402
import scan_bundle                                                                                         # noqa: E402

SITE = "python/lib/python3.14/site-packages"
KEY = "sk-proj-" + "a1B2" * 8


def asar(files: dict) -> bytes:
    """An Electron archive, laid out as @electron/asar writes it."""
    tree, body = {"files": {}}, b""
    for name, data in files.items():
        node = tree
        *folders, last = name.split("/")
        for f in folders:
            node = node["files"].setdefault(f, {"files": {}})
        node["files"][last] = {"size": len(data), "offset": str(len(body))}
        body += data
    text = json.dumps(tree).encode()
    padded = text + b"\0" * (-len(text) % 4)
    return struct.pack("<4I", 4, len(padded) + 8, len(padded) + 4, len(text)) + padded + body


@pytest.fixture
def bundle(tmp_path):
    def make(files: dict) -> pathlib.Path:
        root = tmp_path / "bundle"
        for name, data in {f"{SITE}/bizbuilder/__init__.py": b"", **files}.items():
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return root
    return make


def found(root):
    scan = scan_bundle.Scan(leaks.Rules({"names": ["acmeworks"], "short_names": ["q9"]}), ["/build/machine"])
    return {(h.file, h.rule) for p in scan_bundle.files_of(root) for h in scan.file(root, p)}


def test_a_clean_bundle_is_clean(bundle):
    root = bundle({"resources/app.asar": asar({"src/main.js": b"start()\n"}), "codex/bin/codex": b"\x7fELF\0\0",
                   "python/lib/libz.so": b"\0 q9 \0 10.0.0.1 \0"})          # a short name in a library proves nothing
    assert found(root) == set()


def test_our_own_files_meet_every_rule(bundle):
    root = bundle({f"{SITE}/bizbuilder/a.py": b"# q9\n", f"{SITE}/hcb_community/b.py": b"H = '10.9.8.7'\n",
                   "resources/app.asar": asar({"src/main.js": b"// q9\n", "node_modules/x/i.js": b"// q9\n"})})
    assert found(root) == {(f"{SITE}/bizbuilder/a.py", "a short private name"),
                           (f"{SITE}/hcb_community/b.py", "private address"),
                           ("resources/app.asar!/src/main.js", "a short private name")}


def test_names_and_secrets_are_found_in_binaries_and_archives(bundle):
    wheel = io.BytesIO()
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("pkg/mod.py", f"K = '{KEY}'\n")
    root = bundle({f"{SITE}/other/lib.so": b"\0\0AcmeWorks\0", "a/x.whl": wheel.getvalue(),
                   "a/doc.gz": gzip.compress(b"see acmeworks")})
    assert found(root) == {(f"{SITE}/other/lib.so", "a private name"), ("a/x.whl!/pkg/mod.py", "openai-like key"),
                           ("a/doc.gz!", "a private name")}


def test_a_name_on_the_border_of_two_chunks_is_found(bundle, monkeypatch):
    monkeypatch.setattr(scan_bundle, "CHUNK", 1000)
    monkeypatch.setattr(scan_bundle, "OVERLAP", 100)
    root = bundle({"lib.so": b"\0" * 996 + b"acmeworks" + b"\0" * 2000})
    assert found(root) == {("lib.so", "a private name")}


def test_leftovers_and_the_builders_paths_are_found(bundle):
    root = bundle({f"{SITE}/bizbuilder/training_archive.py": b"", "x/.env": b"A=1", "x/lib.pyc": b"\0/build/machine/src",
                   "community/release/private/list.txt": b""})
    assert found(root) == {(f"{SITE}/bizbuilder/training_archive.py", "has no place in an installer"),
                           ("x/.env", "has no place in an installer"),
                           ("community/release/private/list.txt", "has no place in an installer"),
                           ("x/lib.pyc", "a path of the computer that built it")}


def test_the_directory_the_installer_was_made_in_is_found_on_githubs_machines_too(bundle, tmp_path, monkeypatch):
    """The home directory is not looked for there (check.SHARED_HOMES), and the exported tree is not this checkout."""
    monkeypatch.setattr(scan_bundle.check.pathlib.Path, "home", classmethod(lambda cls: "/home/runner"))
    tree = tmp_path / "public-tree"
    tree.mkdir()
    root = bundle({"x/own.so": f"\0{tree}/community/runtime/out".encode(), "x/theirs.so": b"\0/home/runner/work/other/src"})
    hits = scan_bundle.scan(root, tree, without_names=True, workers=1)
    assert [h.file for h in hits if h.rule == "a path of the computer that built it"] == ["x/own.so"]
    monkeypatch.setattr(scan_bundle.check, "builder_home", lambda: ["C:\\Users\\name"])
    assert {"C:\\Users\\name", "C:/Users/name", str(tree)} <= set(scan_bundle.build_places(tree))


def test_a_file_that_is_not_the_published_one_is_found(bundle, tmp_path):
    root = bundle({f"{SITE}/bizbuilder/a.py": b"A = 1\n", f"{SITE}/bizbuilder/b.py": b"B = 1\n",
                   f"{SITE}/bizbuilder/__pycache__/a.pyc": b"\0"})
    tree = tmp_path / "tree"
    (tree / "bizbuilder").mkdir(parents=True)
    for name, text in {"__init__.py": "", "a.py": "A = 1\n", "b.py": "B = 2\n", "not_shipped.py": ""}.items():
        (tree / "bizbuilder" / name).write_text(text)
    assert [h.file for h in scan_bundle.not_as_published(root, tree)] == [f"{SITE}/bizbuilder/b.py"]


def run(*args):
    return subprocess.run([sys.executable, str(RELEASE / "scan_bundle.py"), *map(str, args)], capture_output=True, text=True)


def test_the_check_of_the_public_repository(tmp_path):
    """leaks.py alone, in a tree without the private list: what every pull request there has to pass."""
    tool = tmp_path / "community/release/leaks.py"
    tool.parent.mkdir(parents=True)
    tool.write_bytes((RELEASE / "leaks.py").read_bytes())
    (tmp_path / "notes.md").write_text("A stand-in: sk-local-fake-0000000000000000\n")

    def check():
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run(["git", "-C", str(tmp_path), *args], check=True)
        return subprocess.run([sys.executable, "-B", str(tool)], capture_output=True, text=True)
    r = check()
    assert r.returncode == 0 and "2 files, 0 findings. The private names" in r.stdout
    (tmp_path / "notes.md").write_text(f"HOST = 10.9.8.7\n\nkey {KEY}\n")
    (tmp_path / "lib.bin").write_bytes(b"\0" + KEY.encode())
    r = check()
    assert r.returncode == 1 and KEY not in r.stdout
    assert r.stdout.splitlines()[:3] == ["lib.bin: secret (openai-like key)", "notes.md:1: place (private address)",
                                         "notes.md:3: secret (openai-like key)"]


def test_the_command(bundle, tmp_path):
    root = bundle({"a/key.txt": KEY.encode()})
    r = run(root, "--without-names", "--workers", 2)
    assert r.returncode == 1 and "a/key.txt: secret (openai-like key)" in r.stdout and KEY not in r.stdout
    assert "WITHOUT the private name list" in r.stdout
    (root / "a/key.txt").unlink()
    assert run(root, "--without-names", "--workers", 2).returncode == 0
    assert run(tmp_path / "nothing").returncode == 2
    has_names = leaks.PRIVATE.exists()
    assert run(root, "--workers", 2).returncode == (0 if has_names else 1)      # half a scan is no pass
