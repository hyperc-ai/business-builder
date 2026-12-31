"""The environment the app starts with: set once, before the first import of `bizbuilder` (config.py reads it then).

DESIGN.md section 3 lists every variable. A value the member set wins only where the table marks it."""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys

from . import VERSION

# A member's shell must not redirect the robots or give them another account's credentials.
DROP_PREFIXES = ("ANTHROPIC_", "OPENAI_", "CODEX_", "DEEPSEEK_")
DROP = ("CLAUDECODE", "HCB_UGS_URL", "P34_WS_UGS_URL")
# (HCB_BROWSER_LINK: a program that lets a hosted app open sites on the member's own computer, where this one runs.
# HCB_CONNECTIONS: websites' keys that the app gets and renews by itself: they need an address on the web for the site's answer)
OFF = ("HCB_HUB_COMMANDS", "HCB_LLM_JOURNAL", "HCB_ENGAGEMENT", "HCB_ACHIEVEMENTS", "HCB_BROWSER_LINK", "HCB_CONNECTIONS")
LOCAL = ("127.0.0.1", "localhost")
CA_LISTS = ("/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem")      # Fedora and its kin, openSUSE
# runtime.json's names and the variables the app (or the Windows layer) reads
TOOLS = {"codex": "HCB_CODEX_BIN", "dsh": "HCB_DSH_BIN", "bwrap": "HCB_UGS_BWRAP", "bash": "HCB_BASH"}


def default_home() -> pathlib.Path:
    return pathlib.Path.home() / ".hyperc-business"


def default_work() -> pathlib.Path:
    return pathlib.Path.home() / "hyperc-business" / "markets"


def folders(home: str | None = None, work: str | None = None, environ=None) -> tuple[pathlib.Path, pathlib.Path]:
    """(the app's home, the businesses' folder): the command line, else the environment, else the app's defaults."""
    e = os.environ if environ is None else environ
    h = home or e.get("HCB_HOME") or str(default_home())
    w = work or e.get("HCB_WORKDIR") or str(default_work())
    # (real paths: the jail shows folders by name, and a link inside the hidden home leads nowhere)
    return pathlib.Path(os.path.realpath(os.path.expanduser(h))), pathlib.Path(os.path.realpath(os.path.expanduser(w)))


def runtime_root(environ=None) -> pathlib.Path | None:
    """The folder that holds the bundle's runtime.json: HCB_COMMUNITY_RUNTIME (the folder or the file), else the first
    folder above this Python that has one."""
    e = os.environ if environ is None else environ
    named = (e.get("HCB_COMMUNITY_RUNTIME") or "").strip()
    if named:
        p = pathlib.Path(named)
        p = p.parent if p.name == "runtime.json" else p
        return p if (p / "runtime.json").is_file() else None
    here = pathlib.Path(os.path.abspath(sys.executable))
    for p in list(here.parents)[:3]:                  # python/bin/python3 (POSIX), python/python.exe (Windows)
        if (p / "runtime.json").is_file():
            return p
    return None


def bundle(environ=None) -> dict:
    """{root, version, app_sha, codex, dsh, bwrap, bash}: absolute paths of what the bundle really has. {} without
    one: the app then looks on PATH as it always did."""
    root = runtime_root(environ)
    if root is None:
        return {}
    try:
        said = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(said, dict):
        return {}
    out: dict = {"root": str(root), "version": said.get("version"), "app_sha": said.get("app_sha")}
    for name in TOOLS:
        rel = said.get(name)
        p = root / rel if isinstance(rel, str) and rel else None
        if p is not None and p.is_file():
            out[name] = str(p)
    return out


def no_proxy(value: str | None) -> str:
    """The value with this computer's own addresses added (the app talks to its gateway on loopback)."""
    have = [x.strip() for x in (value or "").split(",") if x.strip()]
    return ",".join(have + [x for x in LOCAL if x not in have])


def tls_roots(e) -> None:
    """https needs the list of authorities the system trusts. This Python looks where Debian keeps it. A system with
    another place gets that one named, and one without any the list that comes with the app."""
    import ssl
    known = ssl.get_default_verify_paths()
    try:                                              # (OpenSSL finds a file in the folder by this kind of name only)
        named = any(re.fullmatch(r"[0-9a-f]{8}\.\d+", n) for n in os.listdir(known.capath or ""))
    except OSError:
        named = False
    if e.get("SSL_CERT_FILE") or e.get("SSL_CERT_DIR") or known.cafile or named:
        return
    import certifi
    e["SSL_CERT_FILE"] = next((p for p in CA_LISTS if os.path.isfile(p)), None) or certifi.where()


def prepare(home: pathlib.Path, work: pathlib.Path, *, port: int, gateway_port: int, secret: str,
            environ=None) -> dict:
    """Write the table into the environment and return the bundle that was found."""
    e = os.environ if environ is None else environ
    for k in [k for k in e if k in DROP or k.upper().startswith(DROP_PREFIXES)]:
        del e[k]
    found = bundle(e)
    e.update({
        "HCB_EDITION": "community",
        "HCB_HOME": str(home),
        "HCB_WORKDIR": str(work),
        "HCB_WORKSPACE": str(home / "community" / "no-workspace"),
        "HCB_BIND": "127.0.0.1",
        "HCB_PORT": str(port),
        "P34_WS_DATAGW_URL": f"http://127.0.0.1:{gateway_port}/{secret}/datagw",
        "HCB_UGS_GATEWAY_PEERS": "",
        "FORWARDED_ALLOW_IPS": "",                    # uvicorn: no proxy in front, so no header names another caller
        "PYTHONUTF8": "1",
        **{k: "off" for k in OFF},
    })
    e.setdefault("HCB_BUILD_ID", f"community-{VERSION}")
    e.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(home / "browsers"))
    for name, var in TOOLS.items():
        if found.get(name) and not (e.get(var) or "").strip():
            e[var] = found[name]
    both = no_proxy(e.get("NO_PROXY") or e.get("no_proxy"))
    e["NO_PROXY"] = e["no_proxy"] = both
    if sys.platform == "win32":
        e["HCB_HEAP"] = "off"                         # heap.py asks for the C library in a way Windows refuses
    else:
        tls_roots(e)                                  # (Windows: Python asks the system's own store)
    return found
