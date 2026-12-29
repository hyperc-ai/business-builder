"""Where the app reads Linux's own signs and another system has different ones (DESIGN.md section 8). Each function wraps the
app's and changes nothing elsewhere."""
from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Callable
from typing import Any

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
PS = "/bin/ps"


def _processes() -> list[tuple[int, int, str]]:
    """(pid, parent, command line) of this user's processes."""
    out = subprocess.run([PS, "-axww", "-o", "pid=,ppid=,uid=,command="], capture_output=True, timeout=10).stdout
    rows = (r.split(None, 3) for r in out.decode("utf-8", "replace").splitlines())
    return [(int(r[0]), int(r[1]), r[3]) for r in rows if len(r) == 4 and r[0].isdigit() and r[1].isdigit() and r[2] == str(os.getuid())]


def chromium(app: Callable) -> Callable:
    """The app finds a business's browser in /proc, which a Mac does not have: a browser that hangs was then never ended, and
    every business waited for it."""
    def _chromium(bid: str, tag: str | None = None) -> tuple[list[int], dict[int, str]]:
        if not MAC:
            return app(bid, tag)
        from bizbuilder import browser, config
        if tag is not None:
            ours = re.compile(r"(?:^|\s)" + re.escape(f"{browser.VERIFY_FLAG}={tag}") + r"(?:\s|$)")
        else:
            d = config.HOME / "browser" / bid
            ours = re.compile(r"(?:^|\s)--user-data-dir=(?:" + "|".join(re.escape(h) for h in {str(d), os.path.realpath(d)}) + r")(?:/[^/\s]+)?(?:\s|$)")
        rows = _processes()
        roots = [pid for pid, _up, line in rows if ours.search(line) and not browser._TYPE_ARG.search(line)]
        below: dict[int, str] = {}
        todo = list(roots)
        while todo:
            up = todo.pop()
            for pid, parent, line in rows:
                if parent == up and pid not in below and pid not in roots:
                    below[pid] = line
                    todo.append(pid)
        return roots, below
    return _chromium


def read_inside(app: Callable) -> Callable:
    r"""On Windows "\Users\..." and "D:name" are not absolute and still lead out of the business's folder."""
    def read_inside_(b: dict, path: Any, most: int) -> bytes:
        p = pathlib.PureWindowsPath(str(path or "").strip())
        if WINDOWS and (p.drive or p.root) and not p.is_absolute():
            from bizbuilder import images
            raise images.Invalid(images.WORDS["err"]["path"].format(path=images._line(path, 200)))
        return app(b, path, most)
    return read_inside_


def _without(app: Callable, false: Callable[[dict], bool]) -> Callable:
    return lambda *a, **k: [f for f in app(*a, **k) if not (WINDOWS and false(f))]


def details_review(app: Callable) -> Callable:
    """Windows gives every folder the mode 0777, whoever may read it: chmod has closed this one (winposix), and the review would
    say every half hour that others can read the owner's documents."""
    return _without(app, lambda f: f["check"] == "identity_folder" and f["fix"] == "closed")


def storage_review(app: Callable) -> Callable:
    from bizbuilder import browser
    return _without(app, lambda f: f["problem"] == browser.WORDS["storage_mode"])


def signin_words(app: dict) -> dict:
    """The robots' browser runs on this computer, not on HyperC's server. (In place: other modules hold the same table.)"""
    app["state_gate"] = app["state_gate"].replace("it runs on our server", "it is an automated browser")
    app["google_gate"] = app["google_gate"].replace("an automated browser on our server", "an automated browser")
    app["unsupported"] = app["unsupported"].replace("it runs on a server", "it is an automated browser")
    return app


HERE = (("this workspace has no disk space", "this computer has no disk space"), ("the disk of this workspace", "the disk of this computer"),
        ("run in your workspace", "run on your computer"), ("removed from this workspace", "removed from this computer"),
        ("encrypted in this workspace", "encrypted on this computer"), ("This workspace cannot close", "This computer cannot close"),
        ("this workspace cannot close", "this computer cannot close"), ("This workspace's browser", "The browser on this computer"),
        ("A browser on the workspace itself.", "The app's own browser, on this computer."),
        (" Your computer can be off.", " Leave this computer on until it is done."))


def here_words(app: dict) -> dict:
    """What the hosted app calls its workspace is this computer: the details are kept here, and the robots run here."""
    for k, v in app.items():
        if isinstance(v, str):
            for hosted, here in HERE:
                v = v.replace(hosted, here)
            app[k] = v
    return app
