"""How a command of the app becomes a Windows command line: /bin/sh and `shell=True` are the bundled bash, a script with
a "#!" line runs with the program it names, and an MSYS program gets its arguments in the quoting it reads.

Two facts about the MSYS2 runtime (bash and everything in git/usr/bin), measured, decide the form:
 * it does not read a command line as other Windows programs do. What subprocess.list2cmdline writes loses quotes and
   backslashes, and `*`, `{a,b}` and `~` are expanded. quote() writes what it reads back exactly;
 * it cuts an argument after 8,186 characters without a word. So a shell command never travels in the command line: it
   goes in an environment variable, and one longer than a variable may be goes in a file."""
from __future__ import annotations

import os
import subprocess
import sys

from .files import fix

VAR, VAR_FILE = "HCB_SHELL", "HCB_SHELL_FILE"
ARG_MAX = 8000                           # characters of one argument an MSYS program still reads whole
VAR_MAX = 32000                          # Windows allows 32,767 in a variable, and in a whole command line
# The variable is gone before the command runs: its own children do not carry it.
_EVAL = f'eval "unset {VAR};${VAR}"'
_EVAL_FILE = (f'_hcb_f=${VAR_FILE};unset {VAR_FILE};IFS= read -r -d "" _hcb_s < "$_hcb_f";rm -f "$_hcb_f";unset _hcb_f;'
              'eval "unset _hcb_s;$_hcb_s"')
SHELLS = {"sh", "bash", "dash", "sh.exe", "bash.exe", "dash.exe"}
OWN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")    # our pwsh, and hcb
_root = [None]


def git_root() -> str:
    """The folder of the bundled Git for Windows, which holds bash: from HCB_BASH, else beside the bundled Python, else
    an installed one."""
    if _root[0] is None:
        named = os.environ.get("HCB_BASH")
        beside = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "git")
        for cand in (os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(named)))) if named else "", beside,
                     "C:/Program Files/Git", os.path.expanduser("~/AppData/Local/Programs/Git")):
            if cand and os.path.isfile(os.path.join(cand, "usr", "bin", "bash.exe")):
                _root[0] = os.path.abspath(cand)
                break
        else:
            raise FileNotFoundError(2, "Business Builder's own bash is missing. Install the app again", named or beside)
    return _root[0]


def bash() -> str:
    return git_root() + "/usr/bin/bash.exe"


def tool_dirs() -> list[str]:
    """What a robot finds without a path, in this order: pwsh and hcb, the app's own Python, bash's programs. Before the
    system's: Windows has a find, a sort and a timeout that do something else."""
    root = git_root()
    dirs = [OWN, os.path.dirname(sys.executable), root + "/usr/bin",
            *[d for d in (root + "/ucrt64/bin", root + "/mingw64/bin") if os.path.isdir(d)]]
    return [d.replace("/", "\\") for d in dirs]


def quote(arg: str) -> str:
    """One argument for an MSYS program. A leading drive letter switches its backslash rules off, so an empty pair of
    quotes hides it."""
    q = '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "''" + q if arg[1:2] == ":" and ("\\" in arg or '"' in arg) else q


def is_msys(exe: str) -> bool:
    e = os.path.normcase(os.path.abspath(exe)).replace("\\", "/")
    return "/usr/bin/" in e and os.path.isfile(os.path.join(os.path.dirname(exe), "msys-2.0.dll"))


def _shebang(path: str) -> list[str] | None:
    try:
        with open(path, "rb") as f:
            line = f.readline(200)
    except OSError:
        return None
    if line[:2] != b"#!":
        return None
    words = line[2:].decode("utf-8", "replace").split()
    if words and os.path.basename(words[0]) == "env":
        words = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
    name = os.path.basename(words[0]) if words else ""
    if name.startswith("python"):
        return [sys.executable]
    if name in SHELLS:
        return [bash()]
    return None


def argv(args, shell: bool) -> list[str]:
    """The program and its arguments, with POSIX's names for programs translated."""
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [os.fsdecode(args)]
    else:
        args = [os.fsdecode(a) for a in args]
    if not args:
        raise ValueError("an empty command")
    if shell:
        return [bash(), "-c", *args]
    first = args[0].replace("\\", "/")
    if first in SHELLS or first.startswith(("/bin/", "/usr/bin/")):
        name = first.rsplit("/", 1)[-1]
        if name in SHELLS:
            return [bash(), *args[1:]]
        if name in ("python", "python3"):
            return [sys.executable, *args[1:]]
        return [f"{git_root()}/usr/bin/{name}.exe", *args[1:]]
    if first.startswith("/"):
        args[0] = os.fspath(fix(args[0]))
    if "/" in first and not first.lower().endswith((".exe", ".com", ".bat", ".cmd")) and os.path.isfile(args[0]):
        run = _shebang(args[0])
        if run:
            return [*run, *args]
    return args


def _script_at(args: list[str]) -> int:
    """Where the command text is in [bash, -c, TEXT, ...] and [bash, -lc, TEXT, ...]; 0 when there is none."""
    for i in range(1, len(args) - 1):
        a = args[i]
        if a[:1] != "-" or a[:2] == "--":
            return 0
        if "c" in a[1:]:
            return i + 1
        if a in ("-o", "-O"):
            return 0
    return 0


def command_line(args: list[str], env: dict) -> tuple[str, str]:
    """(the program, its command line) for `args`; a shell command moves to `env` (this child's own copy)."""
    import shlex
    if not is_msys(args[0]):
        # cmd.exe reads its own name too, and would take a "/" in it for an option
        return args[0], subprocess.list2cmdline([args[0].replace("/", "\\"), *args[1:]])
    name = os.path.basename(args[0]).lower()
    at = _script_at(args) if name in SHELLS else 0
    if not at and any(len(a) > ARG_MAX for a in args[1:]):
        # a long argument for another MSYS program: started by bash, which hands it over whole
        args = [bash(), "-c", "exec " + shlex.join([os.path.abspath(args[0]), *args[1:]])]
        at = 2
    if at:
        text = args[at]
        if len(text) <= VAR_MAX:
            env[VAR] = text
            put = _EVAL
        else:
            import tempfile
            fd, path = tempfile.mkstemp(prefix="hcb-sh-", suffix=".sh")
            with os.fdopen(fd, "wb") as f:
                f.write(text.encode("utf-8", "surrogateescape"))
            env[VAR_FILE] = path
            put = _EVAL_FILE
        rest = args[at + 1:]
        if any(len(a) > ARG_MAX for a in rest):
            raise OSError(7, "Argument list too long", args[0])
        args = [*args[:at], put, *rest]
    return args[0], " ".join([subprocess.list2cmdline(args[:1]), *[quote(a) for a in args[1:]]])
