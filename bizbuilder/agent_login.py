from __future__ import annotations

import getpass
import os
import pathlib
import shutil
import subprocess
import sys

INSTALLER_URL = os.environ.get("HCB_CLAUDE_INSTALLER_URL", "https://claude.ai/install.sh")
NPM_PACKAGE = "@anthropic-ai/claude-code"


def _say(msg: str = "") -> None:
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def xai() -> int:
    import httpx

    from . import runtimes, vault
    _say("Grok (xAI) for the robots — paste your xAI API key (console.x.ai → API keys).")
    _say("It is not shown while you type or paste. Press Enter when done; Ctrl+C cancels.")
    _say()
    try:
        key = getpass.getpass("xAI API key: ").strip()
    except (EOFError, KeyboardInterrupt):
        _say("\ncancelled — nothing stored.")
        return 1
    if not runtimes.KEY_RE["grok"].match(key):
        _say("That does not look like an xAI API key (it starts with xai-). Nothing stored.")
        return 1
    _say("Checking the key with xAI…")
    try:
        r = httpx.get(f"{runtimes.XAI_URL}/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
    except httpx.HTTPError as e:
        _say(f"Could not reach xAI ({type(e).__name__}). Nothing stored — try again.")
        return 2
    if r.status_code in (401, 403):
        _say("xAI refused this key. Nothing stored.")
        return 1
    if r.status_code != 200:
        _say(f"xAI answered HTTP {r.status_code}. Nothing stored — try again.")
        return 2
    try:
        models = [m.get("id") for m in (r.json().get("data") or []) if isinstance(m, dict)]
    except ValueError:
        models = []
    vault.put(runtimes.V_XAI_KEY, kind="api_key", secret=key, notes="Grok (xAI) API key for the robots")
    _say("✓ Key accepted and stored in the vault.")
    if models:
        _say("Models on this key: " + ", ".join(str(m) for m in models[:12]))
    return 0


def _claude_works(path: pathlib.Path) -> str:
    try:
        out = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip().splitlines()[0] if out.returncode == 0 and out.stdout.strip() else ""


def install_claude(version: str) -> int:
    from . import runtimes
    if not runtimes.VERSION_RE.match(version or ""):
        _say(f"unsupported version {version!r}")
        return 2
    home = runtimes.CLAUDE_HOME
    home.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HOME": str(home), "DISABLE_AUTOUPDATER": "1"}
    native = home / ".local" / "bin" / "claude"
    _say(f"Installing Claude Code ({version}) into {runtimes.CLAUDE_DIR}")
    curl, bash = shutil.which("curl"), shutil.which("bash")
    if curl and bash:
        _say(f"$ curl -fsSL {INSTALLER_URL} | bash -s {version}")
        try:
            dl = subprocess.Popen([curl, "-fsSL", INSTALLER_URL], stdout=subprocess.PIPE, env=env, cwd=str(home))
            sh = subprocess.Popen([bash, "-s", version], stdin=dl.stdout, env=env, cwd=str(home))
            assert dl.stdout is not None
            dl.stdout.close()
            sh.wait()
            dl.wait()
            ok = dl.returncode == 0 and sh.returncode == 0
        except OSError as e:
            _say(f"installer could not run: {e}")
            ok = False
        ver = _claude_works(native) if ok or native.exists() else ""
        if ver:
            _say(f"✓ Claude Code {ver} installed.")
            return 0
        _say("The official installer did not finish.")
    else:
        _say("curl or bash is missing — skipping the official installer.")
    npm = shutil.which("npm")
    if not npm:
        _say("npm is not available either — Claude Code could not be installed on this machine.")
        return 1
    prefix = runtimes.CLAUDE_NPM
    for t in (["stable", "latest"] if version == "stable" else [version]):
        _say(f"$ npm install --prefix {prefix} {NPM_PACKAGE}@{t}")
        rc = subprocess.run([npm, "install", "--no-fund", "--no-audit", "--prefix", str(prefix), f"{NPM_PACKAGE}@{t}"],
                            env=env, cwd=str(home)).returncode
        ver = _claude_works(prefix / "node_modules" / ".bin" / "claude") if rc == 0 else ""
        if ver:
            _say(f"✓ Claude Code {ver} installed with npm.")
            return 0
    _say("npm could not install Claude Code.")
    return 1


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if a[:1] == ["xai"]:
        return xai()
    if a[:1] == ["install-claude"] and len(a) == 2:
        return install_claude(a[1])
    _say("usage: python -m bizbuilder.agent_login xai | install-claude VERSION")
    return 2


if __name__ == "__main__":
    sys.exit(main())
