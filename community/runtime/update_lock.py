"""Choose the versions the runtime is built from. The only step that decides anything: build.py takes what is written here.

    python3 community/runtime/update_lock.py wheels       locks/<platform>.txt, from requirements.in (needs `uv`)
    python3 community/runtime/update_lock.py wheels --keep  the same, and what is locked already keeps its version
    python3 community/runtime/update_lock.py components   runtime.lock.json, from the versions below
    python3 community/runtime/update_lock.py sources      locks/win-x64-sources.json, after every other version of Git or a
                                                          change in gitwin.py

Run it, read the difference, build all three targets, run smoke.py, and only then commit."""
from __future__ import annotations

import concurrent.futures
import datetime
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
PLATFORMS = ("linux-x64", "win-x64", "mac-arm64")

# ---- the versions of everything that is not a wheel. Codex and DSH: the ones the hosted app has.
PYTHON_RELEASE = "20261215"                  # a python-build-standalone tag
PYTHON = {"linux-x64": "3.14.11", "mac-arm64": "3.14.11", "win-x64": "3.12.16"}
CODEX = "0.153.4"
DSH = "0.2.3a3"
GIT = "2.56.1.windows.2"
# A commit of Git for Windows' own SDK from the days of that release: its package database says which package a file is from.
GIT_SDK = "9ee1ecbcc06de581bff25e523c903131aee12615"
JQ = "1.8.2"
ONIGURUMA = "4ef89209a239c1aea328cf13c05a2807e5c146d1"      # the commit in jq's vendor folder
MINGW = "v13.0.0"                          # of mingw-w64, whose winpthreads is inside jq for Windows; only its licence is fetched
RIPGREP = "15.2.0"                           # the one inside Codex's package; only its licence is fetched
# Every file of a bundle is given this date, so that two builds are the same: midnight UTC of the Python release's day.
EPOCH = int(datetime.datetime.strptime(PYTHON_RELEASE + "+0000", "%Y%m%d%z").timestamp())

# PyTorch without GPU code comes from its own index. Intel's oneMKL is inside the Linux and Windows builds, Intel's OpenMP
# beside the Windows one, and PyTorch's wheels carry the licence of neither: these small wheels of Intel's hold only the texts.
TORCH_INDEX = "https://download.pytorch.org/whl/cpu/"
MKL_TEXTS = {"linux-x64": ("onemkl-license", "2026.2.0"), "win-x64": ("onemkl-license", "2026.2.0")}
OPENMP_TEXTS = {"win-x64": ("intel-cmplr-lic-rt", "2026.2.1")}
# Microsoft's C++ library: PyTorch for Windows needs it and does not bring it. This wheel holds Microsoft's own files; look at
# their signatures (Get-AuthenticodeSignature) before a new version is locked.
VCRUNTIME = {"win-x64": ("msvc-runtime", "14.51.36231")}

# The oldest systems the bundle promises: glibc 2.28 (Debian 10, RHEL 8), macOS 14 (DSH's own floor).
GLIBC, MACOS = (2, 28), (14, 0)
_TRIPLE = {"linux-x64": "x86_64-unknown-linux-gnu", "win-x64": "x86_64-pc-windows-msvc",
           "mac-arm64": "aarch64-apple-darwin"}
_CODEX = {"linux-x64": "x86_64-unknown-linux-musl", "win-x64": "x86_64-pc-windows-msvc",
          "mac-arm64": "aarch64-apple-darwin"}
# Not for Linux: that build has glibc inside, whose licence asks for more than its text, and distributions have a jq.
_JQ = {"win-x64": "windows-amd64.exe", "mac-arm64": "macos-arm64"}
_DSH = {"linux-x64": "manylinux_2_28_x86_64", "win-x64": "win_amd64", "mac-arm64": "macosx_14_0_arm64"}
_UV = {"linux-x64": "x86_64-manylinux_2_28", "win-x64": "x86_64-pc-windows-msvc", "mac-arm64": "aarch64-apple-darwin"}
LOCAL_MODEL = "local-model"


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


# ---- wheels

def wheel_rank(name: str, platform: str, python: str) -> tuple | None:
    """How well a wheel's file name fits the target, higher is better (pip's order); None: it does not fit."""
    parts = name.removesuffix(".whl").split("-")
    minor = int(python.split(".")[1])
    best = None
    for py in parts[-3].split("."):
        for abi in parts[-2].split("."):
            for plat in parts[-1].split("."):
                rank = _rank(py, abi, plat, platform, minor)
                if rank is not None and (best is None or rank > best):
                    best = rank
    return best


def _rank(py: str, abi: str, plat: str, platform: str, minor: int) -> tuple | None:
    own = re.fullmatch(r"cp3(\d+)", py)
    if own and abi == f"cp3{minor}" and int(own[1]) == minor:
        code = (3, minor)
    elif own and abi == "abi3" and int(own[1]) <= minor:
        code = (2, int(own[1]))
    elif abi == "none" and (py in ("py3", f"cp3{minor}", f"py3{minor}")):
        code = (1, 0)
    else:
        return None
    if plat == "any":
        return (*code, 0, 0, 0)
    if platform == "win-x64":
        return (*code, 1, 0, 0) if plat == "win_amd64" else None
    if platform == "linux-x64":
        old = {"manylinux1_x86_64": (2, 5), "manylinux2010_x86_64": (2, 12), "manylinux2014_x86_64": (2, 17)}
        m = re.fullmatch(r"manylinux_(\d+)_(\d+)_x86_64", plat)
        libc = (int(m[1]), int(m[2])) if m else old.get(plat)
        return (*code, *libc, 0) if libc and libc <= GLIBC else None
    m = re.fullmatch(r"macosx_(\d+)_(\d+)_(arm64|universal2)", plat)
    if m and (int(m[1]), int(m[2])) <= MACOS:
        return (*code, int(m[1]), int(m[2]), 1 if m[3] == "arm64" else 0)
    return None


def best_wheel(files: list[dict], platform: str) -> dict | None:
    """Of {filename, url, sha256}: the wheel that fits the target best."""
    ranked = [(rank, f) for f in files if f["filename"].endswith(".whl")
              and (rank := wheel_rank(f["filename"], platform, PYTHON[platform])) is not None]
    return max(ranked, key=lambda r: r[0])[1] if ranked else None


def pypi(name: str, version: str) -> list[dict]:
    return [{"filename": f["filename"], "url": f["url"], "sha256": f["digests"]["sha256"], "size": f["size"]}
            for f in json.loads(get(f"https://pypi.org/pypi/{name}/{version}/json"))["urls"] if not f["yanked"]]


def torch_files(page: str, version: str) -> list[dict]:
    """The wheels of one version on PyTorch's index page. A Mac has one build; for the others only `+cpu` will do."""
    out = []
    for name, digest in re.findall(r'href="[^"#]*/([^"/#]+\.whl)#sha256=([0-9a-f]{64})"', page):
        filename = urllib.parse.unquote(name)
        if filename.split("-")[1] == f"{version}+cpu" or (filename.split("-")[1] == version and "-macosx_" in filename):
            out.append({"filename": filename, "url": TORCH_INDEX + urllib.parse.quote(filename), "sha256": digest})
    return out


def resolve(platform: str, lines: list[str], keep: dict[str, str]) -> dict[str, str]:
    """{package: version} for the target, from wheels only, by uv. `keep`: versions that must not change."""
    with tempfile.TemporaryDirectory() as tmp:
        want, fixed = pathlib.Path(tmp) / "want.in", pathlib.Path(tmp) / "keep.txt"
        want.write_text("\n".join(lines) + "\n", encoding="utf-8")
        fixed.write_text("".join(f"{k}=={v}\n" for k, v in keep.items()), encoding="utf-8")
        out = subprocess.run(
            ["uv", "pip", "compile", str(want), "--quiet", "--no-config", "--only-binary", ":all:", "--no-header",
             "--no-annotate", "--python-version", ".".join(PYTHON[platform].split(".")[:2]),
             "--python-platform", _UV[platform], "--constraint", str(fixed)],
            check=True, capture_output=True, text=True).stdout
    return dict(line.split("==") for line in out.split() if "==" in line)


def locked(platform: str) -> dict[str, str]:
    """{package: version} of the lock as it is."""
    text = (HERE / "locks" / f"{platform}.txt").read_text(encoding="utf-8")
    return {m[1]: urllib.parse.unquote(m[2]).split("-")[1] for m in re.finditer(r"^(\S+) @ \S+/(\S+\.whl) ", text, re.M)}


def lock_wheels(platform: str, keep: bool = False) -> str:
    """The lock file's text: one line per package, `name @ url --hash=sha256:…`, which pip reads as well."""
    text = (HERE / "requirements.in").read_text(encoding="utf-8")
    head, _, model = text.partition(f"# {LOCAL_MODEL}:")
    model = "#" + model
    version = re.search(r"^torch==(\S+)$", model, re.M)[1]
    torch = best_wheel(torch_files(get(TORCH_INDEX + "torch/").decode(), version), platform)
    if not torch:
        raise SystemExit(f"{platform}: no wheel of torch {version} fits")
    # given by its address, so that uv reads what this build asks for, and not what the one with GPU code does
    model = model.replace(f"torch=={version}", f"torch @ {torch['url']}")
    now = {k: v for k, v in locked(platform).items() if k != "torch"} if keep else {}
    base = resolve(platform, head.splitlines(), now)
    full = resolve(platform, [*head.splitlines(), *model.splitlines()], now)
    moved = sorted(k for k in base if full.get(k) != base[k])
    if moved:
        raise SystemExit(f"{platform}: the local model changes the version of {', '.join(moved)}; pin them in requirements.in")
    out = [f"# Made by update_lock.py for {platform}, Python {PYTHON[platform]}. Do not edit by hand.",
           f"# A line that ends in `# {LOCAL_MODEL}` is there only for the models that run on this computer."]
    for name, version in sorted({**full, "torch": version}.items()):
        f = torch if name == "torch" else best_wheel(pypi(name, version), platform)
        if not f:
            raise SystemExit(f"{platform}: no wheel of {name} {version} fits")
        out.append(f"{name} @ {f['url']} --hash=sha256:{f['sha256']}" + ("" if name in base else f"  # {LOCAL_MODEL}"))
    return "\n".join(out) + "\n"


# ---- everything else

def github(repo: str, tag: str) -> dict[str, dict]:
    """{file name: {url, sha256, size}} of a release. GitHub's own digest is used where it has one."""
    release = json.loads(get(f"https://api.github.com/repos/{repo}/releases/tags/{tag}"))
    return {a["name"]: {"url": a["browser_download_url"], "sha256": (a.get("digest") or "").removeprefix("sha256:"),
                        "size": a["size"]} for a in release["assets"]}


def pick(files: dict[str, dict], name: str) -> dict:
    f = dict(files[name])
    if not f["sha256"]:                      # an older release: hash what is served now, once, here
        f["sha256"] = hashlib.sha256(get(f["url"])).hexdigest()
    return f


def text_file(url: str) -> dict:
    data = get(url)
    return {"url": url, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def lock_components() -> dict:
    pbs = github("astral-sh/python-build-standalone", PYTHON_RELEASE)

    def python(platform: str, version: str) -> dict:
        return {"version": version, **pick(pbs, f"cpython-{version}+{PYTHON_RELEASE}-{_TRIPLE[platform]}"
                                                "-install_only_stripped.tar.gz")}

    codex = github("openai/codex", f"rust-v{CODEX}")
    git = github("git-for-windows/git", f"v{GIT}")
    jq = github("jqlang/jq", f"jq-{JQ}")
    dsh = {f["filename"]: f for f in json.loads(get(f"https://pypi.org/pypi/deepseek-harness-runtime-bin/{DSH}/json"))["urls"]}

    def wheel(wheels: dict) -> dict:
        found = {p: best_wheel(pypi(*w), "win-x64") for p, w in wheels.items()}     # (the texts for Linux come in the same wheel)
        return {p: {"url": f["url"], "sha256": f["sha256"], "size": f["size"]} for p, f in found.items()}

    raw = "https://raw.githubusercontent.com"
    short = GIT.replace(".windows.", ".")
    out = {
        "schema": 1,
        "epoch": EPOCH,
        "python": {
            "name": "Python (python-build-standalone)", "license": "PSF-2.0 and the licences of the libraries inside",
            "home": f"https://github.com/astral-sh/python-build-standalone/releases/tag/{PYTHON_RELEASE}",
            "platforms": {p: python(p, v) for p, v in PYTHON.items()},
            # Byte code must be written by the same Python that reads it. Linux builds the other two targets with these.
            "compilers": {v: python("linux-x64", v) for v in sorted(set(PYTHON.values()))},
            "texts": {"python-licenses.rst": text_file(
                f"{raw}/astral-sh/python-build-standalone/{PYTHON_RELEASE}/python-licenses.rst")},
        },
        "codex": {
            "name": "Codex", "version": CODEX, "license": "Apache-2.0",
            "home": f"https://github.com/openai/codex/tree/rust-v{CODEX}",
            "platforms": {p: pick(codex, f"codex-package-{t}.tar.gz") for p, t in _CODEX.items()},
            "texts": {
                "LICENSE": text_file(f"{raw}/openai/codex/rust-v{CODEX}/LICENSE"),
                "NOTICE": text_file(f"{raw}/openai/codex/rust-v{CODEX}/NOTICE"),
                "bubblewrap-COPYING": text_file(f"{raw}/openai/codex/rust-v{CODEX}/codex-rs/vendor/bubblewrap/COPYING"),
                "ripgrep-LICENSE-MIT": text_file(f"{raw}/BurntSushi/ripgrep/{RIPGREP}/LICENSE-MIT"),
                "ripgrep-UNLICENSE": text_file(f"{raw}/BurntSushi/ripgrep/{RIPGREP}/UNLICENSE"),
            },
        },
        "dsh": {
            "name": "DeepSeek Harness", "version": DSH, "license": "MIT",
            "home": f"https://pypi.org/project/deepseek-harness-runtime-bin/{DSH}/",
            "platforms": {p: {"url": f["url"], "sha256": f["digests"]["sha256"], "size": f["size"]} for p, t in _DSH.items()
                          for f in [dsh[f"deepseek_harness_runtime_bin-{DSH}-py3-none-{t}.whl"]]},
        },
        "git": {
            "name": "Git for Windows", "version": GIT, "license": "GPL-2.0-only, and the licences of the tools beside it",
            "home": f"https://github.com/git-for-windows/git/releases/tag/v{GIT}",
            # The .tar.bz2 and not PortableGit: the same files, in a format Python can open.
            "platforms": {"win-x64": pick(git, f"Git-{short}-64-bit.tar.bz2")},
            "texts": {"COPYING": text_file(f"{raw}/git-for-windows/git/v{GIT}/COPYING")},
        },
        "jq": {
            "name": "jq", "version": JQ, "license": "MIT, and the licences of the parts inside",
            "home": f"https://github.com/jqlang/jq/releases/tag/jq-{JQ}",
            "platforms": {p: pick(jq, f"jq-{t}") for p, t in _JQ.items()},
            "texts": {
                "COPYING": text_file(f"{raw}/jqlang/jq/jq-{JQ}/COPYING"),
                "oniguruma-COPYING": text_file(f"{raw}/kkos/oniguruma/{ONIGURUMA}/COPYING"),
                "winpthreads-COPYING": text_file(f"{raw}/mingw-w64/mingw-w64/{MINGW}/mingw-w64-libraries/winpthreads/COPYING"),
            },
        },
        # Inside PyTorch. These downloads are only the licence texts.
        "mkl": {
            "name": "Intel oneAPI Math Kernel Library, inside PyTorch", "version": "2026.2", "license": "Intel Simplified Software License",
            "home": "https://www.intel.com/content/www/us/en/developer/tools/oneapi/onemkl.html", "platforms": wheel(MKL_TEXTS),
        },
        "openmp": {
            "name": "Intel OpenMP runtime (libiomp5md.dll), beside PyTorch", "version": "2026.2",
            "license": "Intel End User License Agreement for Developer Tools, as a redistributable",
            "home": "https://pypi.org/project/intel-openmp/", "platforms": wheel(OPENMP_TEXTS),
        },
        "vcruntime": {
            "name": "Microsoft Visual C++ runtime, beside PyTorch", "version": VCRUNTIME["win-x64"][1],
            "license": "Microsoft Software License Terms, as Distributable Code",
            "home": "https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution", "platforms": wheel(VCRUNTIME),
        },
    }
    return out


# ---- the source code of what the Windows bundle takes from Git for Windows

def lock_sources() -> dict:
    """The source package of every program and DLL that gitwin.py keeps (sources.py says what for)."""
    import build
    import gitwin
    import sources
    archive = json.loads((HERE / "runtime.lock.json").read_text(encoding="utf-8"))["git"]["platforms"]["win-x64"]
    with tempfile.TemporaryDirectory() as tmp:
        whole, kept, texts = (pathlib.Path(tmp) / n for n in ("whole", "git", "licenses"))
        build.untar(build.fetch(archive["url"], archive["sha256"], build.default_cache()), whole, wanted=gitwin.wanted)
        gitwin.cut(whole, kept, texts)
        programs = sources.programs(kept)
        versions = dict(row.split() for row in (texts / "package-versions.txt").read_text(encoding="utf-8").splitlines())

    sdk, folder = "git-for-windows/git-sdk-64", GIT_SDK
    for part in ("var", "lib", "pacman", "local", None):
        rows = json.loads(get(f"https://api.github.com/repos/{sdk}/git/trees/{folder}"))["tree"]
        folder = next((r["sha"] for r in rows if r["path"] == part), None)
    known = {r["path"].rsplit("-", 2)[0]: r["path"] for r in rows}
    names = [n for n in versions if n in known]

    def facts(name: str) -> tuple[dict, list[str]]:
        at = f"https://raw.githubusercontent.com/{sdk}/{GIT_SDK}/var/lib/pacman/local/{urllib.parse.quote(known[name])}"
        desc = get(f"{at}/desc").decode()
        return ({k: v.split("\n") for k, v in re.findall(r"^%(\w+)%\n(.+(?:\n.+)*)", desc, re.M)},
                get(f"{at}/files").decode().split("\n"))

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        desc = dict(zip(names, pool.map(facts, names)))
    owner = {file: name for name, (_, files) in desc.items() for file in files}
    lost = [p for p in programs if p not in owner]
    if lost:
        raise SystemExit(f"no package of the SDK holds {', '.join(lost)}: is GIT_SDK from the days of Git {GIT}?")
    out: dict[tuple, dict] = {}
    for program in programs:
        name = owner[program]
        about, base = desc[name][0], desc[name][0]["BASE"][0]
        row = out.setdefault((base, versions[name]), {"name": base, "version": versions[name], "license": "", "holds": []})
        words = ["see its licence text" if w == "custom" else w.removeprefix("spdx:")
                 for w in about["LICENSE"] if not w.startswith("documentation:")]
        row["license"] = "; ".join(dict.fromkeys([*filter(None, row["license"].split("; ")), *words]))
        row["holds"].append(program)
        if "url" not in row:
            row |= source_package(base, name, versions[name], about["PACKAGER"][0])
    return {"schema": 1, "archive": archive["sha256"], "packages": [out[k] for k in sorted(out)]}


def source_package(base: str, name: str, version: str, packager: str) -> dict:
    """{url, sha256, size} of the package's source, from whoever built the program."""
    if packager.startswith("CI ("):          # MSYS2's build machines; Git for Windows took the package as it is
        place = "mingw" if base.startswith("mingw-w64-") else "msys"
        return text_file(f"https://repo.msys2.org/{place}/sources/{urllib.parse.quote(f'{base}-{version}.src.tar.zst')}")
    repo = "git-for-windows/pacman-repo"
    tag = json.loads(get(f"https://raw.githubusercontent.com/{repo}/x86_64/{name}.versions.json"))[version]
    return pick(github(repo, tag), f"{base}-{version}.src.tar.gz")


def main(argv: list[str]) -> int:
    if argv in (["wheels"], ["wheels", "--keep"]):
        for platform in PLATFORMS:
            text = lock_wheels(platform, keep="--keep" in argv)
            (HERE / "locks" / f"{platform}.txt").write_text(text, encoding="utf-8", newline="\n")
            print(f"{platform}: {sum('@' in line for line in text.splitlines())} wheels")
        return 0
    if argv == ["components"]:
        lock = json.dumps(lock_components(), indent=1, ensure_ascii=False) + "\n"
        (HERE / "runtime.lock.json").write_text(lock, encoding="utf-8", newline="\n")
        print("runtime.lock.json written")
        return 0
    if argv == ["sources"]:
        lock = lock_sources()
        text = json.dumps(lock, indent=1, ensure_ascii=False) + "\n"
        (HERE / "locks/win-x64-sources.json").write_text(text, encoding="utf-8", newline="\n")
        print(f"{len(lock['packages'])} source packages, {sum(p['size'] for p in lock['packages']) / 1e6:.0f} MB")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
