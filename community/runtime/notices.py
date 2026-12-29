"""The licences of everything in a bundle: the texts under licenses/, and one list of it all, licenses/NOTICE.txt."""
from __future__ import annotations

import email.parser
import pathlib
import re
import shutil
import tarfile
import zipfile

import sources

_LICENCE = re.compile(r"(^|/)(licen[sc]es?/.+|(licen[sc]e|copying|notice|unlicense|authors|third.?party.?notices)[^/]*)$",
                      re.I)
_CODE = (".py", ".pyc", ".pyi", ".js", ".so", ".dll", ".pyd", ".h", ".json", ".map")
HEAD = """HyperC Business Builder, community edition: other people's software in this folder

The Business Builder itself is under the Apache License 2.0. It runs beside the programs and libraries listed here, each
under its own licence. The licence texts are in this folder, under the path named with each entry.
"""
CHANGES = """
What was changed: a sitecustomize.py keeps the user's own packages out of Python, and parts of Python that nothing here
uses (Tk, IDLE, the test suite, headers) were left out. Tests and build files of the packages were left out, and test programs of PyTorch. Codex's
code-mode helper and zsh were left out.{more}
Nothing else was changed.
"""
CHANGES_ON = {
    "linux-x64": "",
    "win-x64": " Git for Windows was cut down to\nthe programs the robots use, with a gitconfig of its own.",
    "mac-arm64": " Libraries built for two\nprocessors were cut down to the part for Apple silicon.",
}
GIT = """
Source code of the programs in the folder git
  Git, bash and the tools beside them are separate programs that the Business Builder starts, most of them under the GPL.
  They are the unchanged programs of the Git for Windows release named above, which builds some itself and takes the
  others from MSYS2. Below is the source package each was built from. HyperC publishes all of these packages beside every
  Windows installer, in one file whose name ends in win-x64-sources.tar. The addresses are where they came from; those
  servers may drop old versions.

"""
BWRAP = """
Source code of bubblewrap (LGPL-2.0-or-later)
  The unchanged program from Codex's release. Its source is in Codex's repository, at the tag named above, under
  codex-rs/vendor/bubblewrap and codex-rs/bwrap.
"""
# parts that PyTorch holds or needs and whose licence it does not carry
INSIDE = ("mkl", "openmp", "vcruntime")
GCC = """  GCC's libgomp, beside PyTorch
    GPL-3.0-or-later with the GCC Runtime Library Exception
    https://gcc.gnu.org/
    the texts are in licenses/python-packages/numpy/LICENSE.txt
"""


def _words(text: str) -> str:
    return " ".join(text.split())


def wheel_facts(wheel: pathlib.Path) -> dict:
    """{name, version, license, home} from a wheel's METADATA."""
    with zipfile.ZipFile(wheel) as z:
        meta = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1)
        m = email.parser.Parser().parsestr(z.read(meta).decode("utf-8", "replace"), headersonly=True)
    trove = [c.rpartition(" :: ")[2] for c in m.get_all("Classifier") or [] if c.startswith("License :: ")]
    stated = _words(m.get("License-Expression") or "")
    if not stated:
        free = _words(m.get("License") or "")
        stated = "; ".join(trove) or (free if len(free) < 80 else "") or "see its licence text"
    links = dict(re.split(r",\s*", u, maxsplit=1) for u in m.get_all("Project-URL") or [] if "," in u)
    named = {k.lower(): v for k, v in links.items()}
    home = m.get("Home-page") or next((named[k] for k in ("source", "source code", "repository", "github", "homepage", "home")
                                       if k in named), next(iter(links.values()), "")) or ""
    return {"name": m["Name"], "version": m["Version"], "license": stated, "home": home}


def _from_wheel(wheel: pathlib.Path, to: pathlib.Path) -> int:
    """Copy the licence files of a wheel; how many there were."""
    count = 0
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir() or not _LICENCE.search(name) or name.lower().endswith(_CODE):
                continue
            top, _, rest = name.partition("/")
            rest = rest.removeprefix("licenses/") if top.endswith(".dist-info") else f"{top}/{rest}"
            dest = to.joinpath(*pathlib.PurePosixPath(rest).parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(info))
            count += 1
    return count


def _texts(wheel: pathlib.Path, to: pathlib.Path) -> None:
    """The licence texts of a wheel of INSIDE, side by side."""
    with zipfile.ZipFile(wheel) as z:
        for name in z.namelist():
            base = name.rpartition("/")[2]
            if base in ("LICENSE", "LICENSE.txt") or (name.endswith(".txt") and "/licensing/" in name):
                to.mkdir(exist_ok=True)
                (to / ("LICENSE.txt" if base == "LICENSE" else base)).write_bytes(z.read(name))
    if not (to / "LICENSE.txt").is_file():
        raise SystemExit(f"{wheel.name} has no licence text")


def collect(stage: pathlib.Path, platform: str, lock: dict, got: dict, wheels: list[dict], site: pathlib.Path) -> None:
    root = stage / "licenses"
    root.mkdir(exist_ok=True)
    lines = [HEAD, CHANGES.format(more=CHANGES_ON[platform]), "\nPrograms\n"]
    for part in ("python", "codex", "dsh", "git", "jq"):
        if part not in lock or platform not in lock[part]["platforms"]:
            continue
        facts, folder = lock[part], root / part
        folder.mkdir(exist_ok=True)
        for name in facts.get("texts", {}):
            shutil.copyfile(got[f"text {part} {name}"], folder / name)
        if part == "dsh" and not _from_wheel(got["dsh"], folder):
            raise SystemExit("DSH's wheel has no licence text")
        if part == "python":
            with tarfile.open(got["python"]) as tar:
                own = next(m for m in tar if m.name.endswith("/LICENSE.txt") and "site-packages" not in m.name)
                (folder / "LICENSE.txt").write_bytes(tar.extractfile(own).read())
        version = facts.get("version") or facts["platforms"][platform]["version"]
        lines.append(f"  {facts['name']} {version}\n    {facts['license']}\n    {facts['home']}\n    licenses/{part}/\n")
    lines.append(BWRAP if platform == "linux-x64" else "")
    lines.append(GIT + sources.table(sources.read()) if "git" in got else "")
    inside = [part for part in INSIDE if part in got]
    if inside:
        lines.append("\nParts of PyTorch under a licence of their own\n")
        for part in inside:
            facts = lock[part]
            _texts(got[part], root / part)
            lines.append(f"  {facts['name']} {facts['version']}\n    {facts['license']}\n    {facts['home']}\n    licenses/{part}/\n")
        lines.append(GCC if platform == "linux-x64" else "")
    lines.append("\nPython packages\n")
    without = []
    for w in sorted(wheels, key=lambda w: w["name"].lower()):
        file = got[f"wheel {w['name']}"]
        facts = wheel_facts(file)
        if not _from_wheel(file, root / "python-packages" / w["name"]):
            without.append(facts["name"])
        lines.append(f"  {facts['name']} {facts['version']}\n    {facts['license']}\n    {facts['home']}\n"
                     f"    licenses/python-packages/{w['name']}/\n")
    pip = next(site.glob("pip-*.dist-info"))
    shutil.copytree(pip / "licenses", root / "python-packages/pip", dirs_exist_ok=True)
    lines.append(f"  pip {pip.name.split('-')[1].removesuffix('.dist')}\n    MIT, with vendored packages under their own\n"
                 "    https://github.com/pypa/pip\n    licenses/python-packages/pip/\n")
    if without:
        raise SystemExit(f"no licence text in the wheels of {', '.join(without)}: add them to update_lock.py")
    (root / "NOTICE.txt").write_text("\n".join(s for s in lines if s), encoding="utf-8", newline="\n")
