"""What check.py finds in a bundle before anybody runs it, and what binfmt.py reads from program files."""
from __future__ import annotations

import hashlib
import json
import pathlib
import struct
import sys

import pytest

RUNTIME = pathlib.Path(__file__).resolve().parents[1] / "runtime"
sys.path.insert(0, str(RUNTIME))

import binfmt  # noqa: E402
import check  # noqa: E402

ARM, INTEL = 0x0100000C, 0x01000007


def macho(cpu: int = ARM, needs: str = "/usr/lib/libSystem.B.dylib", minos: tuple = (11, 0), signed: bool = True) -> bytes:
    """A small library with one needed library, a system floor and an ad hoc signature over two pages."""
    name = needs.encode() + b"\0" * (8 - len(needs) % 8)
    commands = struct.pack("<IIIIII", 0xC, 24 + len(name), 24, 2, 0, 0) + name
    commands += struct.pack("<IIIIII", 0x32, 24, 1, minos[0] << 16 | minos[1] << 8, 0, 0)
    limit = 5000
    ident = b"test\0"
    head, pages = 88, 2
    directory_size = head + len(ident) + pages * 32
    blob_size = 20 + directory_size
    if signed:
        commands += struct.pack("<IIII", 0x1D, 16, limit, blob_size)
    body = struct.pack("<IIIIIIII", 0xFEEDFACF, cpu, 0, 6, 3 if signed else 2, len(commands), 0, 0) + commands
    body = body.ljust(limit, b"\x90")
    if not signed:
        return body
    directory = struct.pack(">IIIIIIIII", 0xFADE0C02, directory_size, 0x20400, 0x2, head + len(ident), head, 0, pages, limit)
    directory += struct.pack(">BBBB", 32, 2, 0, 12)
    directory = directory.ljust(head, b"\0") + ident
    directory += b"".join(hashlib.sha256(body[n:min(n + 4096, limit)]).digest() for n in (0, 4096))
    return body + struct.pack(">IIIII", 0xFADE0CC0, blob_size, 1, 0, 20) + directory


def fat(*parts: tuple[int, bytes]) -> bytes:
    head, body, at = struct.pack(">II", 0xCAFEBABE, len(parts)), b"", 4096
    for cpu, data in parts:
        head += struct.pack(">IIIII", cpu, 0, at + len(body), len(data), 12)
        body += data
    return head.ljust(at, b"\0") + body


def test_a_macos_file_says_what_it_needs_and_whether_its_signature_holds(tmp_path):
    p = tmp_path / "x.dylib"
    p.write_bytes(macho(minos=(13, 5)))
    info = binfmt.read(p)
    assert (info["cpu"], info["type"], info["needed"], info["minos"]) == \
        ("arm64", "library", ["/usr/lib/libSystem.B.dylib"], "13.5")
    assert info["signature"]["adhoc"] and info["signature"]["intact"] and info["signature"]["team"] is None
    changed = bytearray(p.read_bytes())
    changed[4500] ^= 1
    p.write_bytes(changed)
    assert binfmt.read(p)["signature"]["intact"] is False


def test_only_the_arm_part_of_a_universal_file_is_kept(tmp_path):
    arm, intel = macho(ARM), macho(INTEL)
    p = tmp_path / "x.so"
    p.write_bytes(fat((INTEL, intel), (ARM, arm)))
    assert binfmt.read(p) == {"format": "macho", "fat": True, "cpus": ["arm64", "x64"]}
    assert binfmt.thin(p.read_bytes(), "arm64") == arm
    p.write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x41" + b"\0" * 100)      # a Java class
    assert binfmt.read(p) is None


@pytest.mark.skipif(sys.platform != "linux", reason="reads this system's own programs")
def test_a_linux_program_names_its_libraries_as_the_loader_sees_them():
    info = binfmt.read(pathlib.Path("/bin/sh").resolve())
    assert info["format"] == "elf" and "libc.so.6" in info["needed"] and info["glibc"].startswith("2.")


# ---- a whole folder

@pytest.fixture
def bundle(tmp_path):
    """The smallest macOS bundle check.py is content with."""
    root = tmp_path / "rt"
    files = {"python/bin/python3": macho(), "codex/bin/codex": macho(), "dsh/dsh": macho(), "licenses/NOTICE.txt": b"n"}
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    facts = {"platform": "mac-arm64", "python": "python/bin/python3", "codex": "codex/bin/codex", "dsh": "dsh/dsh",
             "bwrap": None, "bash": None, "sign": "sign.json", "notices": "licenses/NOTICE.txt", "path": ["python/bin"]}
    (root / "runtime.json").write_text(json.dumps(facts))
    (root / "sign.json").write_text(json.dumps({"files": [{"path": n} for n in files if n != "licenses/NOTICE.txt"]}))
    assert check.problems(root) == []
    return root


def put(root: pathlib.Path, name: str, data: bytes) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(data)
    if data[:4] == b"\xcf\xfa\xed\xfe":
        listed = json.loads((root / "sign.json").read_text())
        listed["files"].append({"path": name})
        (root / "sign.json").write_text(json.dumps(listed))


@pytest.mark.parametrize("name, data, words", [
    ("python/a.py", b"x = '/home/builder/secret place'", "holds /home/builder/secret place"),
    ("python/bizbuilder/training_archive.py", b"", "must not be shipped"),
    ("python/BIN/other", b"", "differ only in case"),
    ("python/a.so", macho(INTEL), "is for x64"),
    ("python/b.so", macho(needs="/opt/homebrew/lib/libomp.dylib"), "will not find"),
    ("python/c.so", macho(needs="@loader_path/../lib/libomp.dylib"), "will not find"),
    ("python/d.so", macho(minos=(15, 0)), "needs macOS 15.0"),
    ("python/e.so", macho(signed=False), "has no signature"),
    ("python/f.so", macho()[:4500] + b"!" + macho()[4501:], "is not the file that was signed"),
    ("python/g.so", b"\x7fELF" + b"\0" * 200, "is a elf file"),
])
def test_a_fault_is_found(bundle, name, data, words):
    put(bundle, name, data)
    found = check.problems(bundle, secrets=["/home/builder/secret place"])
    assert len([f for f in found if words in f]) == 1, found


def test_links_must_stay_inside_and_lead_somewhere(bundle, tmp_path):
    (bundle / "ok").symlink_to("python/bin/python3")
    (bundle / "abs").symlink_to(bundle / "python/bin/python3")
    (bundle / "up").symlink_to("../elsewhere")
    (bundle / "gone").symlink_to("python/nothing")
    found = check.problems(bundle)
    assert sorted(f.split()[0] for f in found) == ["abs", "gone", "up"]


def test_the_signing_list_is_whole_and_true(bundle):
    (bundle / "python/new.so").write_bytes(macho())
    assert check.problems(bundle) == ["python/new.so is not in the list of files to sign"]
    (bundle / "python/new.so").unlink()
    (bundle / "dsh/dsh").write_bytes(b"text")
    assert check.problems(bundle) == ["sign.json names dsh/dsh, which is no program"]


def test_a_library_that_is_in_the_bundle_is_found(bundle):
    put(bundle, "python/lib/libomp.dylib", macho())
    put(bundle, "python/x/c.so", macho(needs="@loader_path/../lib/libomp.dylib"))
    assert check.problems(bundle) == []


@pytest.mark.parametrize("home, looked_for", [("/home/member", True), ("/home/runner", False), ("/Users/runner", False),
                                              ("C:\\Users\\runneradmin", False), ("/home/name", True)])
def test_the_home_of_githubs_machines_is_no_secret(bundle, monkeypatch, home, looked_for):
    """Public packages are built there and hold it. A build below it is still found by its own directory."""
    monkeypatch.setattr(check.pathlib.Path, "home", classmethod(lambda cls: home))
    put(bundle, "python/lib/wheel.json", f"built in {home}/work/x".encode())
    assert check.problems(bundle, secrets=check.builder_home()) == \
        ([f"python/lib/wheel.json holds {home}"] if looked_for else [])
    assert check.problems(bundle, secrets=[f"{home}/work/x"]) == [f"python/lib/wheel.json holds {home}/work/x"]
