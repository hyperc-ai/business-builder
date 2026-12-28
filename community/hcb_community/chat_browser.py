"""The Business chat's private browser without a jail: the app's own (bizbuilder/bizchat_browser.py), with Chromium's
sandbox on. In the jail the app starts Chromium without it, because the jail is around it. Here nothing is.

Codex starts this as a program of its own and talks to it over stdin and stdout, so nothing else may print there."""
from __future__ import annotations

import sys


def _sandboxed(launch):
    def launch_chromium(self):
        from playwright.sync_api import BrowserType

        from . import browser_setup
        plain = BrowserType.launch
        BrowserType.launch = lambda kind, **kw: browser_setup.launch(lambda **more: plain(kind, **{**kw, **more}), kw)
        try:
            return launch(self)
        finally:
            BrowserType.launch = plain
    return launch_chromium


def main() -> None:
    out, sys.stdout = sys.stdout.buffer, sys.stderr
    from bizbuilder import bizchat_browser
    bizchat_browser.Browser._launch_chromium = _sandboxed(bizchat_browser.Browser._launch_chromium)
    bizchat_browser.serve(stdout=out)
