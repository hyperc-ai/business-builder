"""The source code of the Windows bundle's GPL programs, in one file to publish beside the installer.

    python3 community/runtime/sources.py --out DIR [--cache DIR]

The bundle holds bash, git and the Unix tools of Git for Windows, most of them under the GPL. Whoever passes them on has to
offer their source code at the same place. locks/win-x64-sources.json names, with its SHA-256, the source package of every
program and DLL that gitwin.py keeps (update_lock.py writes it, and build.py stops when a program is not in it). This
fetches them all, about 480 MB, and makes DIR/HyperC-Business-Builder-<version>-win-x64-sources.tar."""
from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import pathlib
import tarfile

import binfmt

HERE = pathlib.Path(__file__).resolve().parent
README = """The source code of the programs in the folder resources/runtime/git of HyperC Business Builder for Windows.

They are the unchanged programs of Git for Windows, which builds some itself and takes the others from MSYS2. Each file
here is the source package that one or more of them were built from: the program's own source, the changes made to it
and the build script (PKGBUILD).

"""


def read() -> dict:
    return json.loads((HERE / "locks/win-x64-sources.json").read_text(encoding="utf-8"))


def programs(git: pathlib.Path) -> list[str]:
    """Every program and DLL below the bundle's git/."""
    return sorted(p.relative_to(git).as_posix() for p in git.rglob("*")
                  if p.is_file() and (binfmt.read(p) or {}).get("format") == "pe")


def problems(git: pathlib.Path, archive: str, lock: dict) -> list[str]:
    """What keeps `lock` from being the sources of this folder, cut from the archive with the SHA-256 `archive`."""
    if lock["archive"] != archive:
        return ["it was made for another release of Git for Windows"]
    held = {name for p in lock["packages"] for name in p["holds"]}
    return [f"it names no source for {name}" for name in programs(git) if name not in held]


def table(lock: dict) -> str:
    """The packages in words: what each is, where it comes from, what was built from it."""
    out = []
    for p in lock["packages"]:
        names = ", ".join(n.rpartition("/")[2] for n in p["holds"][:4]) + (" and others" if len(p["holds"]) > 4 else "")
        out.append(f"  {p['name']} {p['version']}\n    {p['license']}\n    {p['url']}\n    {names}\n")
    return "\n".join(out)


def collect(lock: dict, to: pathlib.Path, cache: pathlib.Path, epoch: int) -> None:
    import build
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        files = list(pool.map(lambda p: build.fetch(p["url"], p["sha256"], cache), lock["packages"]))
    to.parent.mkdir(parents=True, exist_ok=True)
    part = to.with_name(to.name + ".part")
    with tarfile.open(part, "w") as tar:
        def add(name: str, size: int, data) -> None:
            info = tarfile.TarInfo(f"{to.stem}/{name}")
            info.size, info.mtime = size, epoch
            tar.addfile(info, data)
        text = (README + table(lock)).encode()
        add("README.txt", len(text), io.BytesIO(text))
        for p, file in zip(lock["packages"], files):
            with open(file, "rb") as f:
                add(build.file_name(p["url"]), file.stat().st_size, f)
    part.replace(to)


def main(argv: list[str] | None = None) -> int:
    import build
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=pathlib.Path, required=True, help="the folder the file goes to")
    ap.add_argument("--version", help="default: hcb_community's VERSION")
    ap.add_argument("--cache", type=pathlib.Path, default=build.default_cache(), help="where downloads are kept")
    a = ap.parse_args(argv)
    version = a.version or build.version_of(HERE.parent.parent)
    to = a.out / f"HyperC-Business-Builder-{version}-win-x64-sources.tar"
    epoch = json.loads((HERE / "runtime.lock.json").read_text(encoding="utf-8"))["epoch"]
    collect(read(), to, a.cache, epoch)
    print(f"{to}: {to.stat().st_size / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
