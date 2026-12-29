"""Codex on Windows runs every command as `pwsh [-NoProfile] -Command "<a line about UTF-8>\\n<command>"` and has no setting
for another shell (0.153.4). It takes the first `pwsh` on PATH, and that is ours: native/launcher.c gives the command to
the bundled bash, so the app's guides (heredocs, pipes, `hcb ...`) hold here too. This module undoes the same wrapping for
the page, which shows the command a robot ran."""
from __future__ import annotations

import re
import shlex

UTF8 = "try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}"
# What a robot on Codex is told: Codex itself puts "<shell>powershell</shell>" into every conversation here, and robots then
# began with Get-Content and its like, which bash does not know.
RULE = ("This computer runs Windows, but your commands run in bash (Git for Windows), whatever the environment context says "
        "about PowerShell: write bash with cat, ls, sed and rg, never PowerShell commands such as Get-Content.")
_CALL = re.compile(r"""^\s*(?:"[^"]*[\\/]pwsh(?:\.exe)?"|'[^']*[\\/]pwsh(?:\.exe)?'|\S*pwsh(?:\.exe)?)\s+(?:-NoProfile\s+)?-Command\s+""", re.I)


def inner(cmd: str) -> str | None:
    """The command in a `pwsh ... -Command <command>` line; None when it is no such line."""
    m = _CALL.match(cmd or "")
    if not m:
        return None
    rest = cmd[m.end():]
    try:
        words = shlex.split(rest)
    except ValueError:
        words = []
    text = words[0] if len(words) == 1 else rest.strip()
    if len(words) != 1 and len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return text[len(UTF8):].lstrip("\r\n") if text.startswith(UTF8) else text


def main() -> int:
    """The same as bin/pwsh.exe, slower, for a bundle that makes its own launcher: `python -m winposix.pwsh -Command ...`"""
    import subprocess
    import sys
    args = sys.argv[1:]
    at = next((i for i, a in enumerate(args) if a.lower() in ("-command", "-c")), None)
    if at is None or at + 1 >= len(args):
        print("This is Business Builder's own shell for its robots. It takes -Command <command> only.", file=sys.stderr)
        return 127
    text = args[at + 1]
    code = subprocess.call(["bash", "-c", text[len(UTF8):].lstrip("\r\n") if text.startswith(UTF8) else text])
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
