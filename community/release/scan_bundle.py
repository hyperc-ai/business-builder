"""Look for private names, secrets and leftovers in what a member downloads.

    python community/release/scan_bundle.py DIR [--export EXPORTED_TREE] [--show]

DIR is an unpacked installer, or the runtime directory that goes into it. An installer is packed: unpack it first
(README.md says how for each system). Archives inside (app.asar, .zip, .whl, .gz) are read too.

- HyperC's own files (the app, the community package, the desktop's code) are checked with every rule of leaks.py.
- Everybody else's are checked for private names, for secrets, and for the home directory of the computer that built them.
- A file that has no place in an installer (.env, a database, .git, this directory's private list) is a finding.
- With --export, every file of the app must be the same as in the exported tree: what ships is what is published.

Exit 0: nothing found. 1: findings, one a line. 2: DIR is not a bundle. Without the private name list the answer is 1:
half a scan must not look like a whole one. `--without-names` accepts that, for the public repository."""
from __future__ import annotations

import argparse
import concurrent.futures
import fnmatch
import gzip
import io
import json
import os
import pathlib
import re
import struct
import sys
import zipfile
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(1, str(pathlib.Path(__file__).resolve().parents[1] / "runtime"))
import check                                                                                               # noqa: E402
import leaks                                                                                               # noqa: E402

PACKAGES = ("bizbuilder", "hcb_community", "winposix")
OURS = re.compile(r"(?:^|/)(?:site-packages/(?:bizbuilder|hcb_community|winposix|hcb_winposix[^/]*)(?:/|$)"
                  r"|app\.asar!/(?!node_modules/)|runtime\.json$|sign\.json$)")
NEVER = ["*/.git/*", "*/.env", "*/.env.*", "*/.npmrc", "*/.netrc", "*/id_rsa*", "*/id_ed25519*", "*/vault.key", "*/state.db*",
         "*/DEPLOYED_INFO", "*/DEPLOYED_SHA", "*/release/private/*", "*/names.toml", "*/bizbuilder/training_archive*",
         "*/.claude/*", "*/ports.json"]
CHUNK = 64 << 20
OVERLAP = 4096
# Other people's files that hold something shaped like a secret: a pattern of the path, the rule, and what it is.
FOREIGN_OK: list[tuple[str, str, str]] = []


def asar(data: bytes):
    """(name, contents) of every file in an Electron archive."""
    size = struct.unpack_from("<I", data, 12)[0]
    header = json.loads(data[16:16 + size])
    base = 8 + struct.unpack_from("<I", data, 4)[0]

    def walk(node, path):
        for name, child in node.get("files", {}).items():
            if "files" in child:
                yield from walk(child, f"{path}{name}/")
            elif "offset" in child:
                at = base + int(child["offset"])
                yield path + name, data[at:at + child["size"]]
    yield from walk(header, "")


def inside(name: str, data: bytes, depth: int = 0):
    """(name, contents) of a file and of everything packed in it, two archives deep."""
    yield name, data
    if depth > 1:
        return
    try:
        if name.endswith(".asar"):
            for n, d in asar(data):
                yield from inside(f"{name}!/{n}", d, depth + 1)
        elif data[:4] == b"PK\3\4":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for i in z.infolist():
                    if not i.is_dir():
                        yield from inside(f"{name}!/{i.filename}", z.read(i), depth + 1)
        elif data[:2] == b"\x1f\x8b":
            yield f"{name}!", gzip.decompress(data)
    except (ValueError, KeyError, struct.error, zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error,
            NotImplementedError, AttributeError):
        yield f"{name}!unreadable", b""                      # looks like an archive and is none: read as it is, above


class Scan:
    def __init__(self, rules: leaks.Rules, builders: list[str]):
        self.rules = rules
        self.home = re.compile(b"|".join(re.escape(b.encode()) for b in builders)) if builders else None

    def one(self, name: str, data: bytes) -> list[leaks.Hit]:
        ours = bool(OURS.search(name))
        hits = []
        if self.home and (m := self.home.search(data)):
            hits.append(leaks.Hit(name, 0, "place", "a path of the computer that built it", m.group(0).decode()))
        if ours and b"\0" not in data[:8192]:
            hits += self.rules.scan_text(name, data.decode("utf-8", "replace"))
        else:
            for at in range(0, max(1, len(data)), CHUNK):
                hits += self.rules.scan_bytes(name, data[max(0, at - OVERLAP):at + CHUNK])
        return [h for h in dict.fromkeys(hits)
                if not any(h.rule == rule and fnmatch.fnmatch("/" + name, p) for p, rule, _why in FOREIGN_OK)]

    def file(self, root: pathlib.Path, path: pathlib.Path) -> list[leaks.Hit]:
        rel = path.relative_to(root).as_posix()
        out = []
        for name, data in inside(rel, path.read_bytes()):
            out += [leaks.Hit(name, 0, "file", "has no place in an installer", p)
                    for p in NEVER if fnmatch.fnmatch("/" + name, p)]
            out += self.one(name, data)
        return out


def not_as_published(root: pathlib.Path, exported: pathlib.Path) -> list[leaks.Hit]:
    """The app's files in the bundle against the exported tree. The build may leave files out; it may not change any."""
    out = []
    homes = [p for p in root.rglob("bizbuilder") if p.is_dir() and p.parent.name == "site-packages"]
    if not homes:
        return [leaks.Hit(".", 0, "file", "the app is not in it", "bizbuilder")]
    for home in homes:
        for package, source in (("bizbuilder", exported / "bizbuilder"),
                                ("hcb_community", exported / "community" / "hcb_community")):
            for p in sorted((home.parent / package).rglob("*")):
                rel = p.relative_to(home.parent / package)
                if p.is_file() and p.suffix != ".pyc":
                    same = source / rel
                    if not same.is_file() or same.read_bytes() != p.read_bytes():
                        out.append(leaks.Hit(p.relative_to(root).as_posix(), 0, "file", "not as in the exported tree",
                                             package))
    return out


def files_of(root: pathlib.Path) -> list[pathlib.Path]:
    out = []
    for folder, dirs, names in os.walk(root):
        dirs.sort()
        out += [p for n in sorted(names) if (p := pathlib.Path(folder, n)).is_file() and not p.is_symlink()]
    return out


_scan: Scan | None = None


def _start(without_names: bool, builders: list[str]) -> None:
    global _scan
    _scan = Scan(leaks.Rules({"missing": True} if without_names else None), builders)


def _some(root: pathlib.Path, paths: list[pathlib.Path]) -> list[leaks.Hit]:
    return [h for p in paths for h in _scan.file(root, p)]


def build_places(exported: pathlib.Path | None = None) -> list[str]:
    """The directories of the build, in both kinds of slash: the builder's home, this checkout and the exported tree, in
    which the installer is made."""
    places = {*check.builder_home(), str(pathlib.Path(__file__).resolve().parents[2]), *([str(exported)] if exported else [])}
    return sorted((places | {p.replace("\\", "/") for p in places}) - {"/", "/root"})


def scan(root: pathlib.Path, exported: pathlib.Path | None = None, without_names: bool = False, workers: int = 4) -> list:
    paths = files_of(root)
    builders = build_places(exported)
    shares = [paths[i::workers * 8] for i in range(workers * 8)]
    with concurrent.futures.ProcessPoolExecutor(workers, initializer=_start, initargs=(without_names, builders)) as pool:
        hits = [h for found in pool.map(_some, [root] * len(shares), shares) for h in found]
    if exported:
        hits += not_as_published(root, exported)
    return sorted(hits, key=lambda h: (h.file, h.line, h.rule))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dir", type=pathlib.Path)
    ap.add_argument("--export", type=pathlib.Path, help="the exported tree the bundle was built from")
    ap.add_argument("--show", action="store_true", help="print what was found, not only where (it may be a secret)")
    ap.add_argument("--without-names", action="store_true", help="go on without the private name list")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    root = a.dir.resolve()
    n = len(files_of(root)) if root.is_dir() else 0
    if not n:
        print(f"{a.dir} holds no files", file=sys.stderr)
        return 2
    complete = leaks.Rules().complete
    hits = scan(root, a.export and a.export.resolve(), a.without_names, a.workers)
    print("\n".join(h.words(a.show) for h in hits))
    names = "" if complete and not a.without_names else ", WITHOUT the private name list"
    print(f"{n} files, {len(hits)} findings{names}")
    return 1 if hits or not (complete or a.without_names) else 0


if __name__ == "__main__":
    sys.exit(main())
