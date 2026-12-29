"""Build one self-contained runtime: Python with its packages and the app, Codex, DSH, and on Windows a bash.

    python3 community/runtime/build.py --platform linux-x64|win-x64|mac-arm64 --out DIR [--app-src DIR]

Runs on Linux for all three targets, and on each target for itself. Needs Python 3.12 or newer and, the first time, the
network. Every file it fetches is named with its SHA-256 in runtime.lock.json or locks/<platform>.txt; nothing is
resolved here (update_lock.py does that). An interrupted build is simply run again: finished downloads are kept in the
cache, half ones are continued, and the bundle is put in place only when it is whole and has passed check.py.

The result can be moved, may be read-only, and holds no trace of where it was built. The same inputs on the same kind of
machine give the same bytes. (Byte code written on another system can differ in marks that Python ignores.)"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import http.client
import io
import json
import os
import pathlib
import platform as machine
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import binfmt  # noqa: E402
import check  # noqa: E402
import gitwin  # noqa: E402
import notices  # noqa: E402
import sources  # noqa: E402

PLATFORMS = ("linux-x64", "win-x64", "mac-arm64")
# A tool of the hosted service. It has no place on a member's computer.
NOT_SHIPPED = ("training_archive.py",)
# The app copies these into business folders, where robots edit them: their byte code must follow the source.
CHECKED = ("bizbuilder/data/", "bizbuilder/ugs_templates/")

# Taken out of the Python tree, as patterns below python/. Two lists, because "lib/thread*" (Tcl's threads on Linux) is
# also Lib/threading.py on a disk that takes capitals and small letters as one. Two things that look spare are not here:
# pyarrow links libarrow_substrait and libarrow_flight, and `python -m venv` needs ensurepip.
PRUNE_POSIX = """
include share lib/pkgconfig lib/libpython3* lib/libtcl* lib/libtk* lib/tcl* lib/tk* lib/itcl* lib/thread* lib/tdbc*
lib/sqlite3* bin/idle3* bin/pydoc3* bin/python3*-config
lib/python3*/idlelib lib/python3*/turtledemo lib/python3*/turtle.py lib/python3*/tkinter lib/python3*/test
lib/python3*/config-3* lib/python3*/lib-dynload/_tkinter* lib/python3*/lib-dynload/_test*
lib/python3*/lib-dynload/_ctypes_test* lib/python3*/lib-dynload/xx*
""".split()
PRUNE_WINDOWS = """
include libs tcl DLLs/_tkinter.pyd DLLs/tcl* DLLs/tk* DLLs/_test* DLLs/_ctypes_test.pyd DLLs/xx*
Lib/idlelib Lib/turtledemo Lib/turtle.py Lib/tkinter Lib/test
""".split()
# The same for the packages, below site-packages: tests, C headers, sources for building against them. torch does not start
# without torch/bin/torch_shm_manager, and nothing asks for its libgfortran. setuptools' .exe files are launchers for every Windows processor.
PRUNE_PACKAGES = """
*/tests */*/tests */*/*/tests */*/*/*/tests numpy/_core/include numpy/_core/lib numpy/random/lib
pyarrow/include pyarrow/src pyarrow/*.lib pyarrow/*.pxd pyarrow/includes
scipy/*/*.pxd scipy/*/*.pyi sklearn/datasets/data sklearn/datasets/images sklearn/datasets/descr
playwright/driver/package/types playwright/driver/package/lib/vite playwright/driver/package/lib/tools/skills
torch/include torch/share torch/test torch/bin/test_* torch/bin/protoc* torch/bin/*Test torch/bin/*.ptl torch/bin/upgrader_models
torch/lib/*.lib torch/lib/mimalloc* torch/lib/libshm*/ torch/lib/libgfortran*
torch/lib/libtorchbind_test* torch/lib/libjitbackend_test* torch/lib/libbackend_with_compiler* torch/lib/libaoti_custom_ops*
torch/lib/libiompstubs* torch-*.dist-info/licenses/third_party
setuptools/*.exe
""".split()


def say(words: str) -> None:
    print(words, file=sys.stderr, flush=True)


def host() -> str:
    """The platform this machine is, in our names; "" for one that is no target."""
    system = {"linux": "linux", "darwin": "mac", "win32": "win"}.get(sys.platform, "")
    cpu = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine.machine().lower(), "")
    name = f"{system}-{cpu}"
    return name if name in PLATFORMS else ""


# ---- fetching

def default_cache() -> pathlib.Path:
    if os.environ.get("HCB_RUNTIME_CACHE"):
        return pathlib.Path(os.environ["HCB_RUNTIME_CACHE"])
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else os.environ.get("XDG_CACHE_HOME")
    return pathlib.Path(base or pathlib.Path.home() / ".cache") / "hyperc-runtime-build"


def file_name(url: str) -> str:
    return urllib.parse.unquote(url.rpartition("/")[2])


def sha256(path: pathlib.Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(url: str, digest: str, cache: pathlib.Path) -> pathlib.Path:
    """The file behind `url`, from the cache or the network. Never one whose SHA-256 is not `digest`."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise SystemExit(f"no SHA-256 is locked for {url}")
    to = cache / f"{digest[:16]}-{file_name(url)}"
    if to.is_file():
        if sha256(to) == digest:
            return to
        say(f"the cached {file_name(url)} is damaged: fetching it again")
        to.unlink()
    cache.mkdir(parents=True, exist_ok=True)
    part = to.with_name(to.name + ".part")
    for attempt in range(5):
        have = part.stat().st_size if part.exists() else 0
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        try:
            with urllib.request.urlopen(request, timeout=60) as r:
                with open(part, "ab" if have and r.status == 206 else "wb") as f:
                    whole = f.tell() + int(r.headers["Content-Length"] or 0)
                    shutil.copyfileobj(r, f, 1 << 20)
                    if f.tell() < whole:     # http.client gives what came and says nothing
                        raise OSError(f"the line dropped at {f.tell()} of {whole} bytes")
        except urllib.error.HTTPError as e:
            if e.code == 416:                # the part is already whole, or longer than the file
                pass
            elif e.code < 500 and e.code != 429:
                raise SystemExit(f"{url}: the server answered {e.code}") from None
            else:
                time.sleep(2 ** attempt)
                continue
        except (OSError, http.client.HTTPException) as e:      # go on from where it stopped
            say(f"{file_name(url)}: {e}; trying again")
            time.sleep(2 ** attempt)
            continue
        if sha256(part) == digest:
            os.replace(part, to)
            return to
        size = part.stat().st_size
        part.unlink()
        if have == 0:
            raise SystemExit(f"{url}: {size} bytes came, but their SHA-256 is not the locked one. Nothing was used.")
    raise SystemExit(f"{url}: could not be fetched. Run the build again to go on from here.")


def read_lock(platform: str, local_model: bool = True) -> list[dict]:
    """The wheels of locks/<platform>.txt: {name, url, sha256}."""
    out = []
    for line in (HERE / "locks" / f"{platform}.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        m = re.fullmatch(r"(\S+) @ (https://\S+\.whl) --hash=sha256:([0-9a-f]{64})(  # local-model)?", line)
        if not m:
            raise SystemExit(f"locks/{platform}.txt: this line cannot be read: {line[:100]}")
        if local_model or not m[4]:
            out.append({"name": m[1], "url": m[2], "sha256": m[3]})
    return out


# ---- unpacking

def untar(archive: pathlib.Path, to: pathlib.Path, wanted=lambda name: True, strip: str = "") -> None:
    """Unpack below `to`, with Python's own guard against paths and links that leave it.

    A hard link becomes a file of its own, also when its target is not `wanted`. Read once from front to back: going
    back in a .bz2 means unpacking it from the start again."""
    with tarfile.open(archive) as tar:
        members = {m.name.removeprefix("./"): m for m in tar.getmembers()}
        copies: dict[str, list[str]] = {}    # an ordinary file: every name it is wanted under
        for name, m in members.items():
            if not name.startswith(strip) or m.isdir() or not wanted(name):
                continue
            if m.issym():
                tar.extract(m.replace(name=name[len(strip):], deep=False), to, filter="data")
                continue
            source = name
            while members[source].islnk():
                source = members[source].linkname.removeprefix("./")
            if not members[source].isfile():
                raise SystemExit(f"{archive.name} holds something that is not a file: {name}")
            copies.setdefault(source, []).append(name[len(strip):])
        for source, m in members.items():
            for i, name in enumerate(copies.get(source, ())):
                tarfile.data_filter(m.replace(name=name, deep=False), str(to))
                dest = to.joinpath(*pathlib.PurePosixPath(name).parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if i:
                    shutil.copyfile(first, dest)
                else:
                    first = dest
                    with tar.extractfile(m) as src, open(dest, "wb") as f:
                        shutil.copyfileobj(src, f, 1 << 20)
                dest.chmod(0o755 if m.mode & 0o100 else 0o644)


def install_wheel(wheel: pathlib.Path, site: pathlib.Path) -> None:
    """What an installer does with a wheel, less the scripts: those carry an absolute path, and nothing here uses them."""
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir() or name.endswith(".pyc"):
                continue
            m = re.match(r"[^/]+\.data/(purelib|platlib|scripts|headers|data)/(.+)", name)
            if m:
                if m[1] not in ("purelib", "platlib"):
                    continue
                name = m[2]
            parts = pathlib.PurePosixPath(name).parts
            if name.startswith("/") or ".." in parts or ":" in parts[0]:
                raise SystemExit(f"{wheel.name} holds an unsafe path: {name}")
            to = site.joinpath(*parts)
            to.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(to, "wb") as f:
                shutil.copyfileobj(src, f)
            to.chmod(0o755 if info.external_attr >> 16 & 0o111 else 0o644)


def remove(root: pathlib.Path, patterns: list[str]) -> None:
    for pattern in patterns:
        for p in sorted(root.glob(pattern, case_sensitive=True)):
            shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()


# ---- the app

def source_files(folder: pathlib.Path) -> list[pathlib.Path]:
    """Every file of a package, without what running or editing it leaves behind."""
    out = []
    for p in sorted(folder.rglob("*"), key=lambda p: p.as_posix()):      # (Windows sorts paths without regard to case)
        parts = p.relative_to(folder).parts
        if p.is_file() and "__pycache__" not in parts and not any(x.startswith(".") for x in parts) \
                and p.suffix not in (".pyc", ".orig", ".rej") and not p.name.endswith("~"):
            out.append(p)
    return out


def app_parts(src: pathlib.Path, platform: str) -> dict[str, pathlib.Path]:
    """{folder in site-packages: its source}. The Windows layer goes to Windows only."""
    community = src / "community" if (src / "community").is_dir() else src
    parts = {"bizbuilder": src / "bizbuilder", "hcb_community": community / "hcb_community"}
    for name, p in parts.items():
        if not (p / "__init__.py").is_file():
            raise SystemExit(f"{p} is not there. Give the source tree with --app-src.")
    if platform == "win-x64":
        parts["winposix"] = community / "winposix"
    return parts


def copy_app(src: pathlib.Path, platform: str, site: pathlib.Path) -> None:
    for name, folder in app_parts(src, platform).items():
        if name == "winposix":
            copy_winposix(folder, site)
            continue
        for p in source_files(folder):
            rel = p.relative_to(folder)
            if name == "bizbuilder" and rel.as_posix() in NOT_SHIPPED:
                continue
            to = site / name / rel
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, to)


def copy_winposix(folder: pathlib.Path, site: pathlib.Path) -> None:
    """The POSIX layer. Its .pth goes beside the package and starts it in every Python of the bundle: without it the app
    cannot even be imported on Windows."""
    pth = sorted(folder.glob("*.pth"))
    if len(pth) != 1 or not (folder / "__init__.py").is_file():
        raise SystemExit(f"{folder} is not the Windows layer: it needs an __init__.py and one .pth file")
    for p in source_files(folder):
        rel = p.relative_to(folder)
        if rel.parts[0] in ("tests", "native", "prove") or p.suffix in (".md", ".pth"):
            continue
        to = site / "winposix" / rel
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, to)
    shutil.copyfile(pth[0], site / pth[0].name)


def version_of(src: pathlib.Path) -> str:
    text = (app_parts(src, "")["hcb_community"] / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^(?:VERSION|__version__)\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("hcb_community/__init__.py has no VERSION. Give --version.")
    return m[1]


def tree_hash(src: pathlib.Path, platform: str) -> str:
    h = hashlib.sha256()
    for name, folder in app_parts(src, platform).items():
        for p in source_files(folder):
            h.update(f"{name}/{p.relative_to(folder).as_posix()}\0{sha256(p)}\n".encode())
    return h.hexdigest()


def commit_of(src: pathlib.Path, tree: str) -> str:
    """The commit the source is at; for a source without git, the hash of its files, said as such."""
    try:
        r = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20)
        if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", r.stdout.strip()):
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return f"tree-{tree[:32]}"


# ---- the parts of a bundle

def put_python(stage: pathlib.Path, platform: str, archive: pathlib.Path) -> pathlib.Path:
    """Unpack Python, take out what no part uses, and return its site-packages."""
    untar(archive, stage / "python", strip="python/", wanted=lambda name: "/__pycache__/" not in name)
    root = stage / "python"
    lib = root / "Lib" if platform == "win-x64" else next((root / "lib").glob("python3.*"))
    remove(root, PRUNE_WINDOWS if platform == "win-x64" else PRUNE_POSIX)
    shutil.copyfile(HERE / "launchers/sitecustomize.py", lib / "site-packages/sitecustomize.py")
    (lib / "EXTERNALLY-MANAGED").write_text(
        "[externally-managed]\nError=This Python belongs to HyperC Business Builder. To install packages, make a\n"
        " virtual environment first: python3 -m venv --system-site-packages DIR\n", encoding="utf-8", newline="\n")
    return lib / "site-packages"


def put_codex(stage: pathlib.Path, archive: pathlib.Path) -> None:
    """The package layout is kept as it is: `bin/codex` finds `codex-resources` (bwrap) and `codex-path` (rg) by it.
    Two parts are left out, both for features that are off unless a setting turns them on: codex-code-mode-host (60-70 MB)
    and a zsh, whose Linux build asks for a newer glibc than everything else here."""
    untar(archive, stage / "codex", wanted=lambda name: "code-mode-host" not in name and "/zsh/" not in name)


def put_dsh(stage: pathlib.Path, wheel: pathlib.Path) -> None:
    """The native program and its helpers, side by side under their own names: it looks for them by name."""
    (stage / "dsh").mkdir()
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            folder, _, name = info.filename.rpartition("/")
            if folder == "deepseek_harness_runtime/runtime" and name.startswith("deepseek-harness-sdk-runtime-"):
                with z.open(info) as src, open(stage / "dsh" / name, "wb") as f:
                    shutil.copyfileobj(src, f, 1 << 20)
                (stage / "dsh" / name).chmod(0o755)


def put_vcruntime(wheel: pathlib.Path, to: pathlib.Path) -> None:
    """The parts of Microsoft's C++ library that a new Windows does not have and Python does not bring, beside PyTorch's own."""
    with zipfile.ZipFile(wheel) as z:
        top = next(n for n in z.namelist() if n.endswith(".data/data/msvcp140.dll")).removesuffix("msvcp140.dll")
        for name in ("msvcp140.dll", "msvcp140_atomic_wait.dll", "vcruntime140_threads.dll"):
            (to / name).write_bytes(z.read(top + name))


def put_launchers(stage: pathlib.Path, platform: str, site: pathlib.Path, jq: pathlib.Path | None = None) -> None:
    """`hcb`, `python3`, `rg` and `jq` beside python: robots get that folder first on their PATH. `jq`: its program, on the
    systems that may have none (the app's guides use it)."""
    if platform == "win-x64":
        python = stage / "python"
        shutil.copyfile(python / "python.exe", python / "python3.exe")
        shutil.copyfile(stage / "codex/codex-path/rg.exe", python / "rg.exe")
        if jq:
            shutil.copyfile(jq, python / "jq.exe")
        (python / "hcb.exe").write_bytes(windows_launcher(site, "bizbuilder.hcb"))
        for name in ("pwsh.exe", "hcb.exe"):           # the layer's own, which come first on the robots' PATH
            if not (site / "winposix/bin" / name).is_file():
                raise SystemExit(f"winposix/bin/{name} is missing: build it first (community/winposix/native)")
        return
    folder = stage / "python/bin"
    for name in ("hcb", "timeout") if platform == "mac-arm64" else ("hcb",):
        shutil.copyfile(HERE / "launchers" / name, folder / name)
        (folder / name).chmod(0o755)
    if jq:
        shutil.copyfile(jq, folder / "jq")
        (folder / "jq").chmod(0o755)
    (folder / "rg").symlink_to("../../codex/codex-path/rg")


def windows_launcher(site: pathlib.Path, module: str) -> bytes:
    """An .exe that runs `module.main()` with the python.exe beside it: the launcher pip itself makes (distlib's, PSF
    licence), whose `<launcher_dir>` form carries no path."""
    stub = (site / "pip/_vendor/distlib/t64.exe").read_bytes()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        info = zipfile.ZipInfo("__main__.py", (1980, 1, 1, 0, 0, 0))
        info.create_system = 3               # else it says which system built it
        z.writestr(info, f"import sys\nfrom {module} import main\nsys.exit(main())\n")
    return stub + b"#!<launcher_dir>\\python.exe\r\n" + buffer.getvalue()


def thin_macos(stage: pathlib.Path) -> None:
    """Some macOS wheels hold the Intel code too. Only the arm64 part is kept, with its own signature."""
    for p in files_of(stage):
        with open(p, "rb") as f:
            if f.read(4) not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
                continue
        slim = binfmt.thin(p.read_bytes(), "arm64")
        if slim:
            p.write_bytes(slim)


def files_of(root: pathlib.Path) -> list[pathlib.Path]:
    """Every ordinary file below `root`, links left out, in a fixed order."""
    out = []
    for folder, dirs, names in os.walk(root):
        dirs.sort()
        out += [pathlib.Path(folder, n) for n in sorted(names)]
    return [p for p in out if not p.is_symlink()]


def compile_all(stage: pathlib.Path, site: pathlib.Path, python: pathlib.Path) -> None:
    """Byte code for every module, written once here: four fixed shares, so the result does not hang on the machine."""
    root = site.parent
    listed = []
    for p in files_of(root):
        rel = p.relative_to(root).as_posix()
        inside = rel.removeprefix("site-packages/")
        # Templates and Python 2 leftovers inside pip's and setuptools' trees are data, not modules
        if p.suffix == ".py" and "lib2to3/tests" not in rel:
            listed.append(("c " if inside.startswith(CHECKED) else "u ") + rel)
    shares = [listed[i::4] for i in range(4)]
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}

    def one(share: list[str]) -> str:
        r = subprocess.run([str(python), "-I", "-S", "-B", "-X", "utf8", str(HERE / "compile_tree.py"), str(root)],
                           input="\n".join(share), capture_output=True, text=True, encoding="utf-8",
                           env={**env, "PYTHONHASHSEED": "0"})
        if r.returncode:
            raise SystemExit(f"compiling failed: {r.stderr[-2000:]}")
        return r.stdout

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for line in "".join(pool.map(one, shares)).splitlines():
            if "/bizbuilder/" in line or "/hcb_community/" in line:
                raise SystemExit(f"the app does not compile with this Python: {line}")
            say(f"not compiled (never imported here): {line}")


def settle(stage: pathlib.Path, epoch: int) -> None:
    """One date and two modes for every file, whatever the archives and this machine's umask said."""
    for p in files_of(stage):
        p.chmod(0o755 if p.stat().st_mode & 0o100 else 0o644)
        os.utime(p, (epoch, epoch))
    for folder, dirs, names in os.walk(stage, topdown=False):
        for n in [*dirs, *names]:
            p = pathlib.Path(folder, n)
            if p.is_symlink() and os.utime in os.supports_follow_symlinks:
                os.utime(p, (epoch, epoch), follow_symlinks=False)
        os.chmod(folder, 0o755)
        os.utime(folder, (epoch, epoch))


def describe(platform: str, version: str, commit: str, lock: dict, build: str, local_model: bool,
             needs: list[str]) -> dict:
    """runtime.json: where the parts are, relative to the file itself."""
    exe = ".exe" if platform == "win-x64" else ""
    native = {"linux-x64": "linux-x64", "win-x64": "win-x64.exe", "mac-arm64": "macos-arm64"}[platform]
    return {
        "v": 1,
        "platform": platform,
        "version": version,
        "app_sha": commit,
        "build": build,
        "python": "python/python.exe" if exe else "python/bin/python3",
        "python_version": lock["python"]["platforms"][platform]["version"],
        "codex": f"codex/bin/codex{exe}",
        "codex_version": lock["codex"]["version"],
        "dsh": f"dsh/deepseek-harness-sdk-runtime-{native}",
        "dsh_version": lock["dsh"]["version"],
        "bwrap": "codex/codex-resources/bwrap" if platform == "linux-x64" else None,
        "bash": "git/usr/bin/bash.exe" if exe else None,
        # Folders for the front of the robots' PATH, first one first
        "path": ["python/Lib/site-packages/winposix/bin", "python", "git/usr/bin", "git/ucrt64/bin"] if exe else ["python/bin"],
        "local_model": local_model,
        # Libraries the system must have, beyond glibc: the .deb's dependencies come from here
        "needs": needs,
        "sign": "sign.json" if platform == "mac-arm64" else None,
        "notices": "licenses/NOTICE.txt",
    }


def signing(stage: pathlib.Path) -> dict:
    """What the desktop's signing step must sign: every Mach-O file, the deepest first, programs after libraries.

    `entitlements` are the ones a program needs once it is signed for the hardened runtime. `signed_by` is the team that
    signed it already; signing it again is allowed, and needed where `why` says so."""
    jit = ["com.apple.security.cs.allow-jit", "com.apple.security.cs.allow-unsigned-executable-memory"]
    out = []
    for p in files_of(stage):
        info = binfmt.read(p)
        if not info or info["format"] != "macho":
            continue
        rel = p.relative_to(stage).as_posix()
        signature = info["signature"] or {}
        row = {"path": rel, "type": info["type"], "signed_by": signature.get("team"), "entitlements": []}
        if info["type"] == "executable":
            if rel.startswith("codex/bin/") or rel.endswith(("/node", "-macos-arm64")):
                row["entitlements"] = list(jit)      # Codex, node and DSH compile code while they run
            if "get-task-allow" in (signature.get("entitlements") or ""):
                row["why"] = "its own signature carries get-task-allow, which Apple's notary may refuse"
        out.append(row)
    out.sort(key=lambda r: (r["type"] == "executable", -r["path"].count("/"), r["path"]))
    return {"v": 1, "files": out}


# ---- one build

def build(args: argparse.Namespace) -> int:
    started = time.time()
    platform, src = args.platform, args.app_src.resolve()
    if sys.version_info < (3, 12):
        raise SystemExit("this needs Python 3.12 or newer")
    if host() not in (platform, "linux-x64"):
        raise SystemExit(f"{platform} can be built on Linux or on itself, not here")
    lock = json.loads((HERE / "runtime.lock.json").read_text(encoding="utf-8"))
    wheels = read_lock(platform, args.local_model)
    tree = tree_hash(src, platform)
    version, commit = args.version or version_of(src), args.app_sha or commit_of(src, tree)
    own = "".join(sha256(p) for p in sorted([*HERE.glob("*.py"), *(HERE / "launchers").iterdir()]) if p.is_file())
    origin = sources.read() if platform == "win-x64" else None
    build_id = hashlib.sha256(json.dumps([platform, version, commit, tree, wheels, lock, own, origin], sort_keys=True)
                              .encode()).hexdigest()[:16]
    out = args.out.resolve()
    try:
        if json.loads((out / "runtime.json").read_text(encoding="utf-8")).get("build") == build_id and not args.force:
            say(f"{out} is already this build ({build_id})")
            return 0
    except (OSError, ValueError):
        pass
    if out.exists() and any(out.iterdir()) and not (out / "runtime.json").is_file():
        raise SystemExit(f"{out} has other files in it. Give an empty or a new folder.")

    parts = {k: lock[k]["platforms"][platform] for k in ("python", "codex", "dsh", "git", "jq", *(notices.INSIDE if args.local_model else ()))
             if platform in lock[k]["platforms"]}
    need = {**{k: (v["url"], v["sha256"]) for k, v in parts.items()},
            **{f"wheel {w['name']}": (w["url"], w["sha256"]) for w in wheels},
            **{f"text {k} {name}": (t["url"], t["sha256"]) for k in parts for name, t in lock[k].get("texts", {}).items()}}
    if host() != platform:
        c = lock["python"]["compilers"][parts["python"]["version"]]
        need["compiler"] = (c["url"], c["sha256"])
    say(f"{platform}: {len(need)} files to have")
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        got = dict(zip(need, pool.map(lambda n: fetch(*need[n], args.cache), need)))

    stage, tools = out.with_name(f".{out.name}.building"), out.with_name(f".{out.name}.tools")
    for p in (stage, tools):
        shutil.rmtree(p, ignore_errors=True)
        p.mkdir(parents=True)
    say("unpacking")
    site = put_python(stage, platform, got["python"])
    for w in wheels:
        install_wheel(got[f"wheel {w['name']}"], site)
    put_codex(stage, got["codex"])
    put_dsh(stage, got["dsh"])
    licences = stage / "licenses"
    if "git" in parts:
        untar(got["git"], tools / "git", wanted=gitwin.wanted)
        gitwin.cut(tools / "git", stage / "git", licences / "git")
        wrong = sources.problems(stage / "git", parts["git"]["sha256"], origin)
        if wrong:
            raise SystemExit(f"locks/win-x64-sources.json: {'; '.join(wrong[:5])}. Run update_lock.py sources.")
    notices.collect(stage, platform, lock, got, wheels, site)      # (before the pruning: some lie in what goes)
    remove(site, PRUNE_PACKAGES)
    if "vcruntime" in got:
        put_vcruntime(got["vcruntime"], site / "torch/lib")
    copy_app(src, platform, site)
    put_launchers(stage, platform, site, got.get("jq"))
    if platform == "mac-arm64":
        thin_macos(stage)
        (stage / "sign.json").write_text(json.dumps(signing(stage), indent=1) + "\n", encoding="utf-8", newline="\n")
    say("compiling")
    if "compiler" in got:
        untar(got["compiler"], tools / "python", strip="python/")
        python = tools / "python/bin/python3"
    else:
        python = stage / ("python/python.exe" if platform == "win-x64" else "python/bin/python3")
    compile_all(stage, site, python)
    needs = check.system_needs(stage) if platform == "linux-x64" else []
    facts = describe(platform, version, commit, lock, build_id, args.local_model, needs)
    (stage / "runtime.json").write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8", newline="\n")
    settle(stage, lock["epoch"])
    say("checking")
    problems = check.problems(stage, secrets=[str(stage), str(tools), str(src), str(args.cache.resolve()),
                                             *check.builder_home()])
    shutil.rmtree(tools)
    if problems:
        for p in problems[:50]:
            say(f"  {p}")
        raise SystemExit(f"{len(problems)} problems. The bundle is left in {stage} to look at; {out} was not touched.")
    old = out.with_name(f".{out.name}.old")
    shutil.rmtree(old, ignore_errors=True)
    if out.exists():
        os.replace(out, old)
    os.replace(stage, out)
    shutil.rmtree(old, ignore_errors=True)
    files = files_of(out)
    say(f"{out}: {len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.0f} MB, {time.time() - started:.0f} s")
    if args.manifest:
        args.manifest.write_text("".join(f"{sha256(p)}  {p.relative_to(out).as_posix()}\n" for p in files),
                                 encoding="utf-8", newline="\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build one self-contained runtime (see the top of this file).")
    p.add_argument("--platform", choices=PLATFORMS, default=host() or None, required=not host())
    p.add_argument("--out", type=pathlib.Path, help="the folder to make; default: out/<platform> beside this file")
    p.add_argument("--app-src", type=pathlib.Path, default=HERE.parent.parent, help="the tree with bizbuilder/ in it")
    p.add_argument("--version", help="default: hcb_community's VERSION")
    p.add_argument("--app-sha", help="default: the commit of --app-src")
    p.add_argument("--cache", type=pathlib.Path, default=default_cache(), help="where downloads are kept")
    p.add_argument("--manifest", type=pathlib.Path, help="also write every file's SHA-256 here")
    p.add_argument("--without-local-model", dest="local_model", action="store_false",
                   help="leave out what runs models on this computer: torch, scikit-learn and scipy")
    p.add_argument("--force", action="store_true", help="build again although the folder is already this build")
    args = p.parse_args(argv)
    args.out = args.out or HERE / "out" / args.platform
    return build(args)


if __name__ == "__main__":
    raise SystemExit(main())
