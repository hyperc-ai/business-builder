"""Installs Claude Code into the app's own folder on Windows: python -m hcb_community.claude_install VERSION, in the app's
terminal. Anthropic's own installer for Windows does it (https://claude.ai/install.ps1). It downloads the program, checks
its SHA-256 and puts it into the user's folder, which is here the app's. Elsewhere the app installs it (bizbuilder/
agent_login.py)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

INSTALLER = "https://claude.ai/install.ps1"
TLS = "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12"      # (PowerShell 5 starts older)


def command(version: str, powershell: str) -> list[str]:
    url = os.environ.get("HCB_CLAUDE_INSTALLER_URL") or INSTALLER
    if "'" in url:
        raise ValueError("the installer's address")
    return [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
            f"{TLS}; & ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing '{url}'))) '{version}'"]


def environment(home: str) -> dict[str, str]:
    """The installer writes below USERPROFILE. LOCALAPPDATA and APPDATA go along, so nothing lands in the member's own."""
    local, roaming = os.path.join(home, "AppData", "Local"), os.path.join(home, "AppData", "Roaming")
    for d in (local, roaming):
        os.makedirs(d, exist_ok=True)
    return {**os.environ, "USERPROFILE": home, "HOME": home, "LOCALAPPDATA": local, "APPDATA": roaming, "DISABLE_AUTOUPDATER": "1"}


def _works(path: str) -> str:
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else ""


def install(version: str) -> int:
    from bizbuilder import runtimes
    if not runtimes.VERSION_RE.match(version or ""):
        print(f"unsupported version {version!r}", flush=True)
        return 2
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        print("Windows PowerShell was not found, so Claude Code could not be installed.", flush=True)
        return 1
    home = str(runtimes.CLAUDE_HOME)
    os.makedirs(home, exist_ok=True)
    print(f"Installing Claude Code ({version}) into {runtimes.CLAUDE_DIR}", flush=True)
    try:
        code = subprocess.run(command(version, powershell), env=environment(home), cwd=home).returncode
    except OSError as e:
        print(f"The installer could not run: {e}", flush=True)
        return 1
    said = _works(os.path.join(home, ".local", "bin", "claude.exe"))
    print(f"Claude Code {said} is installed." if said and code == 0 else "The installer did not finish.", flush=True)
    return 0 if said and code == 0 else 1


if __name__ == "__main__":
    sys.exit(install(sys.argv[1] if len(sys.argv) > 1 else ""))
