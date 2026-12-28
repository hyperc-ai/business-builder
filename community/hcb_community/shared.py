"""What the parts of the community package share: its folder under the app's home, private files, the gateway's secret.

Imports `bizbuilder.config` only inside functions: host.py sets the environment before the app's first import."""
from __future__ import annotations

import json
import os
import pathlib
import secrets
import tempfile
import time

PATIENCE_S = (0.02, 0.05, 0.1, 0.2, 0.4)              # how often, and after how long, a file that was refused is tried again
_home: pathlib.Path | None = None
_secrets = {"path": secrets.token_urlsafe(32), "token": "local-" + secrets.token_urlsafe(32),
            "p34": "p34-here-" + secrets.token_urlsafe(32)}


def set_home(home: pathlib.Path | None) -> None:
    """host.py names the home before the app's first import (the gateway's secret is part of the app's environment)."""
    global _home
    _home = home


def home() -> pathlib.Path:
    if _home is not None:
        return _home
    from bizbuilder import config
    return config.HOME


def base() -> pathlib.Path:
    """`<home>/community`, made private on first use."""
    p = home() / "community"
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    return p


def _patiently(fn):
    """`fn()`, tried again for a moment when the system refuses the file: on Windows a virus scanner, a backup or an
    open editor holds it for a blink. What stays refused is raised."""
    for wait in PATIENCE_S:
        try:
            return fn()
        except FileNotFoundError:
            raise
        except OSError:
            time.sleep(wait)
    return fn()


def read_json(name: str, default):
    """A file of ours, or `default` when there is none or what it holds is damaged (that one is set aside, never
    overwritten). A file that cannot be read is not a damaged one: OSError, and it stays where it is."""
    p = base() / name
    try:
        return json.loads(_patiently(p.read_bytes))
    except FileNotFoundError:
        return default
    except ValueError:                                # (no JSON, or no UTF-8)
        try:
            os.replace(p, p.with_suffix(p.suffix + ".damaged"))
        except OSError:
            pass
        return default


def write_json(name: str, value) -> None:
    """Written whole or not at all, readable by the member only."""
    p = base() / name
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{name}.")      # mkstemp: 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        _patiently(lambda: os.replace(tmp, p))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def gateway_secrets() -> dict:
    """{path, token, p34}: the random path of the data gateway's bridge, the bearer the model router takes, and the one the
    P34 on this computer takes (robots never get that one). New at every start and in no file: no robot outlives the app, so
    nobody needs the old ones. None is ever shown or logged."""
    return dict(_secrets)
