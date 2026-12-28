"""Look a built bundle over without starting anything: what can be told from the files, for all three targets.

    python3 community/runtime/check.py DIR

Every program is for the right processor, every library it needs is in the bundle or part of the system, the system it
asks for is not newer than promised, links stay inside, nothing names the machine it was built on, and nothing that must
not be shipped is there."""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys

import binfmt

CPU = {"linux-x64": "x64", "win-x64": "x64", "mac-arm64": "arm64"}
GLIBC, MACOS = (2, 28), (14, 0)
# What a Linux bundle may leave to the system. zlib and GCC's libraries are on every desktop we know of, but a bare server
# may lack them (libatomic is asked for by Playwright's node), so runtime.json lists them: system_needs().
GLIBC_PARTS = re.compile(r"(libc|libm|libdl|libpthread|librt|libutil|libresolv|ld-linux-x86-64)\.so\.\d+$")
LINUX_SYSTEM = ("libgcc_s.so.1", "libstdc++.so.6", "libz.so.1", "libatomic.so.1")
MAC_SYSTEM = ("/usr/lib/", "/System/Library/")
# Windows' own DLLs that the bundle's files ask for. A name that is neither here nor in the bundle is a missing file.
WINDOWS_SYSTEM = set("""advapi32 authz bcrypt bcryptprimitives cabinet combase comctl32 comdlg32 crypt32 cryptbase cryptnet d2d1 d3d11
d3dcompiler_47 dbgeng dbghelp dnsapi dsound dwmapi dwrite dxgi gdi32 gdi32full icu imagehlp imm32 iphlpapi kernel32 mpr mscoree msi msvcrt mswsock
ncrypt netapi32 normaliz ntdll ole32 oleaut32 pdh powrprof profapi propsys psapi rpcrt4 rstrtmgr secur32 setupapi shell32
shlwapi synchronization uiautomationcore ucrtbase urlmon user32 userenv usp10 uxtheme version virtdisk webservices winhttp wininet
winmm winspool wintrust wldap32 ws2_32 wsock32 wtsapi32 fwpuclnt firewallapi kernelbase""".split())
NEVER = ("training_archive.py", ".git", ".pytest_cache", "vault.key")
# Windows opens paths up to 259 characters; the folder a member installs into takes the rest
LONGEST = 150


def _version(text: str | None) -> tuple[int, ...]:
    return tuple(int(n) for n in (text or "0").split("."))


# the home directory of GitHub's build machines. It names nobody, and it is in public packages, whose makers build there too
SHARED_HOMES = ("/home/runner", "/Users/runner", "C:\\Users\\runneradmin")


def builder_home() -> list[str]:
    """The home directory of the computer that builds, to look for in what it built. Not one of SHARED_HOMES: there the
    directories of the build itself, which lie below it, are what gives it away."""
    home = str(pathlib.Path.home())
    return [] if home in SHARED_HOMES else [home]


def problems(root: pathlib.Path, secrets: list[str] = ()) -> list[str]:
    """What is wrong with the bundle, in words. `secrets`: strings no file may hold (where it was built)."""
    facts = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    platform = facts["platform"]
    out: list[str] = []
    for key in ("python", "codex", "dsh", "bwrap", "bash", "sign", "notices"):
        if facts.get(key) and not (root / facts[key]).is_file():
            out.append(f"runtime.json names {facts[key]}, which is not there")
    out += [f"runtime.json names the folder {p}, which is not there" for p in facts["path"] if not (root / p).is_dir()]
    needles = [s.encode() for s in {*secrets, *(s.replace("\\", "/") for s in secrets), *(s.replace("/", "\\") for s in secrets)}
               if len(s) > 5]
    files, links, lower = [], [], {}
    for folder, dirs, names in os.walk(root):
        for name in [*dirs, *names]:
            p = pathlib.Path(folder, name)
            rel = p.relative_to(root).as_posix()
            if name in NEVER:
                out.append(f"{rel} must not be shipped")
            if lower.setdefault(rel.lower(), rel) != rel and platform != "linux-x64":
                out.append(f"{rel} and {lower[rel.lower()]} differ only in case")
            if platform == "win-x64" and len(rel) > LONGEST:
                out.append(f"the path is too long for Windows ({len(rel)}): {rel}")
            if p.is_symlink():
                links.append((p, rel))
            elif not p.is_dir():
                files.append((p, rel))
    top = root.resolve()
    for p, rel in links:
        target = os.readlink(p)
        if platform == "win-x64":
            out.append(f"{rel} is a link, which Windows may not have")
        elif os.path.isabs(target) or not p.resolve().is_relative_to(top):
            out.append(f"{rel} links out of the bundle: {target}")
        elif not p.exists():
            out.append(f"{rel} links to nothing: {target}")
    libraries = {p.name.lower() if platform == "win-x64" else p.name for p, _ in [*files, *links]}
    for p, rel in files:
        data = p.read_bytes()
        out += [f"{rel} holds {n.decode()}" for n in needles if n in data]
        try:
            info = binfmt.read(p) if len(data) > 64 else None
        except Exception as e:  # noqa: BLE001 (a file that only looks like a program (test data) is reported, not fatal)
            out.append(f"{rel}: its header cannot be read ({type(e).__name__})")
            continue
        if info:
            out += [f"{rel}: {w}" for w in _program(rel, info, platform, libraries, root)]
    if platform == "mac-arm64" and facts.get("sign"):
        listed = {f["path"] for f in json.loads((root / facts["sign"]).read_text(encoding="utf-8"))["files"]}
        there = {rel for p, rel in files if (i := _quiet(p)) and i["format"] == "macho"}
        out += [f"{rel} is not in the list of files to sign" for rel in sorted(there - listed)]
        out += [f"sign.json names {rel}, which is no program" for rel in sorted(listed - there)]
    return out


def system_needs(root: pathlib.Path) -> list[str]:
    """The libraries outside glibc that a Linux bundle takes from the system."""
    out = set()
    for folder, _, names in os.walk(root):
        for name in names:
            info = _quiet(pathlib.Path(folder, name))
            out |= {n for n in (info or {}).get("needed", ()) if n in LINUX_SYSTEM}
    return sorted(out)


def _quiet(p: pathlib.Path) -> dict | None:
    try:
        return binfmt.read(p)
    except Exception:  # noqa: BLE001 (reported by problems())
        return None


def _program(rel: str, info: dict, platform: str, libraries: set[str], root: pathlib.Path) -> list[str]:
    kind = {"linux-x64": "elf", "win-x64": "pe", "mac-arm64": "macho"}[platform]
    if info["format"] != kind:
        # pip and setuptools carry their launcher for every Windows processor; they are data there
        return [] if rel.endswith(".exe") and "/pip/" in rel else [f"is a {info['format']} file, not {kind}"]
    if info.get("fat"):
        return [f"holds code for {', '.join(info['cpus'])}"]
    if info["cpu"] != CPU[platform]:
        return [] if "/pip/_vendor/distlib/" in rel else [f"is for {info['cpu']}"]
    out = []
    if platform == "linux-x64":
        out += [f"needs {n}, which is not in the bundle" for n in info["needed"]
                if n not in libraries and n not in LINUX_SYSTEM and not GLIBC_PARTS.match(n)]
        out += [f"looks for libraries in {p}" for p in info["runpath"] if not p.startswith("$ORIGIN")]
        if _version(info["glibc"]) > GLIBC:
            out.append(f"needs glibc {info['glibc']}")
    elif platform == "win-x64":
        for n in info["needed"]:
            stem = re.sub(r"\.(dll|drv)$", "", n)
            if n not in libraries and stem not in WINDOWS_SYSTEM and not stem.startswith(("api-ms-win-", "ext-ms-")):
                out.append(f"needs {n}, which is neither in the bundle nor a known part of Windows")
    else:
        here = (root / rel).parent
        for n in info["needed"]:
            if n.startswith(MAC_SYSTEM) or n == info["id"]:
                continue
            spots = [n] if not n.startswith("@rpath/") else [f"{r.rstrip('/')}/{n[7:]}" for r in info["rpath"]]
            found = [here / s.replace("@loader_path/", "").replace("@executable_path/", "") for s in spots
                     if s.startswith(("@loader_path/", "@executable_path/"))]
            if not any(f.exists() for f in found):
                out.append(f"needs {n}, which it will not find")
        if _version(info["minos"]) > MACOS:
            out.append(f"needs macOS {info['minos']}")
        if not info["signature"]:
            out.append("has no signature: Apple's processors refuse to run it")
        elif not info["signature"]["intact"]:
            out.append("is not the file that was signed: Apple's processors refuse to run it")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    found = problems(pathlib.Path(argv[0]))
    for p in found:
        print(p)
    print(f"{len(found)} problems")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
