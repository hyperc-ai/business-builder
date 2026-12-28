"""Git for Windows, cut down to what the app and its robots use: bash, the usual Unix tools, curl and git.

Collectors, process steps and the robots' commands are written for bash (community/winposix hands them to this one).
MinGit has no `timeout`, `tar`, `gzip`, `stat` or `bash.exe`; the full archive has them, with an editor, Perl, Tk, a
credential manager and a compiler's libraries beside them: 390 MB. So: the programs named here, the DLLs those import
(read from the files, not guessed), and the few data files they open."""
from __future__ import annotations

import pathlib
import shutil

import binfmt

# usr/bin: MSYS programs. Scripts (egrep, gunzip...) are kept under the same names.
SHELL = """
bash sh dash
[ arch b2sum base32 base64 basename basenc cat chmod cksum comm cp csplit cut date dd df dir dircolors dirname du echo env
expand expr factor false fmt fold groups head hostid hostname id install join link ln ls md5sum mkdir mkfifo mktemp mv
nice nl nohup nproc numfmt od paste pathchk pr printenv printf ptx pwd readlink realpath rm rmdir seq sha1sum sha224sum
sha256sum sha384sum sha512sum shred shuf sleep sort split stat stdbuf sum sync tac tail tee test timeout touch tr true
truncate tsort tty uname unexpand uniq unlink users vdir wc who whoami yes
grep egrep fgrep sed awk gawk find xargs which
tar gzip gunzip zcat zgrep bzip2 bunzip2 bzcat
diff cmp diff3 patch less column getopt iconv locale xxd dos2unix unix2dos
ps kill cygpath mount umount clear tput
""".split()
# ucrt64/bin: ordinary Windows programs. `xz` is what `tar -J` starts.
NATIVE = "git curl xz unxz".split()
# ucrt64/libexec/git-core: what git does not have inside git.exe. (git-remote-http, -ftp and the servers are left out.)
GIT_CORE = """git-remote-https.exe git-sh-i18n--envsubst.exe git-sh-i18n git-sh-setup git-submodule git-merge-octopus
git-merge-one-file git-merge-resolve git-filter-branch git-request-pull git-quiltimport""".split()
DATA = ["cmd/git.exe", "etc/bash.bashrc", "etc/fstab", "etc/inputrc", "etc/msystem", "etc/msystem.d", "etc/nsswitch.conf",
        "etc/profile", "etc/profile.d/lang.sh", "etc/profile.d/env.sh", "etc/DIR_COLORS", "etc/package-versions.txt",
        "ucrt64/etc/ssl/certs/ca-bundle.crt", "ucrt64/etc/ssl/openssl.cnf", "ucrt64/share/git-core/templates",
        "usr/lib/awk", "usr/lib/coreutils", "usr/lib/gawk", "usr/share/awk", "usr/share/terminfo"]
# What the unpacking may leave out at once: never needed, and most of the archive.
SKIP = ("ucrt64/share/doc/", "ucrt64/lib/", "usr/share/vim/", "usr/share/perl5/", "usr/lib/perl5/", "usr/share/mintty/",
        "usr/share/icons/", "usr/share/gtk-doc/", "mingw64/", "dev/", "tmp/", "etc/pki/", "etc/ssh/",
        "etc/mtab", "etc/hosts", "etc/networks", "etc/protocols", "etc/services")
SKIP_NAMES = ("libllvm", "rustc_driver")
# The archive's own settings turn line ends into CRLF, which breaks a robot's shell scripts, and name a credential
# manager that is not here.
GITCONFIG = """[core]
\tsymlinks = false
\tautocrlf = false
\tlongpaths = true
[color]
\tui = auto
"""


def wanted(name: str) -> bool:
    """Whether the first pass unpacks this member at all."""
    return not name.startswith(SKIP) and not name.rpartition("/")[2].lower().startswith(SKIP_NAMES)


def _find(folder: pathlib.Path, name: str) -> pathlib.Path:
    for candidate in (folder / f"{name}.exe", folder / name):
        if candidate.is_file():
            return candidate
    raise SystemExit(f"Git for Windows no longer has {name} in {folder.name}. Look at gitwin.py.")


def _with_dlls(files: list[pathlib.Path], folder: pathlib.Path) -> set[pathlib.Path]:
    """The programs and every DLL of `folder` they need, however deep. A DLL that is not there is Windows' own."""
    here = {p.name.lower(): p for p in folder.iterdir() if p.suffix.lower() == ".dll"}
    todo, seen = list(files), set()
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        info = binfmt.read(p)
        todo += [here[n] for n in (info or {}).get("needed", []) if n in here]
    return seen


def cut(source: pathlib.Path, out: pathlib.Path, licences: pathlib.Path) -> None:
    """Copy the kept part of an unpacked archive to `out`, and the licence texts of all of it to `licences`."""
    usr, native, core = source / "usr/bin", source / "ucrt64/bin", source / "ucrt64/libexec/git-core"
    keep = _with_dlls([_find(usr, n) for n in SHELL], usr)
    programs = [_find(native, n) for n in NATIVE]
    scripts = [_find(core, n) for n in GIT_CORE]
    keep |= _with_dlls([*programs, *scripts], native)
    # git-remote-https finds its DLLs through PATH, which git.exe and cmd/git.exe set; libcurl loads this one by name
    keep |= _with_dlls([_find(native, "libcurl-openssl-4.dll")], native)
    for name in DATA:
        p = source / name
        if not p.exists():
            raise SystemExit(f"Git for Windows no longer has {name}. Look at gitwin.py.")
        keep |= {f for f in p.rglob("*") if f.is_file()} if p.is_dir() else {p}
    for p in sorted(keep):
        to = out / p.relative_to(source)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, to)
    (out / "etc/gitconfig").write_text(GITCONFIG, encoding="utf-8", newline="\n")
    for folder in ("usr/share/licenses", "ucrt64/share/licenses"):
        shutil.copytree(source / folder, licences / folder.split("/")[0], dirs_exist_ok=True)
    shutil.copyfile(source / "etc/package-versions.txt", licences / "package-versions.txt")
