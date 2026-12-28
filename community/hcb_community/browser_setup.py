"""The robots' browser: Playwright's own Chromium, fetched once into the app's home, started with its sandbox on.

It is not part of the package (about 100 MB, and a new one with every Playwright). The first screen offers it. Only the
headless one is fetched: the app never opens another."""
from __future__ import annotations

import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading

NAME = "chromium-headless-shell"
WORDS = {
    "missing": "The robots' browser is not installed yet. Robots need it to open web pages. It is one download of "
               "about 120 MB.",
    "installing": "The robots' browser is being downloaded.",
    "ready": "The robots' browser is ready.",
    "open": "The robots' browser is ready. This Linux does not let it use its own protection (the sandbox), so web "
            "pages are less separated from your account.",
    "failed": "The robots' browser could not be installed: {why}. Check your internet connection and free disk space, "
              "then try again.",
    "libraries": "The robots' browser is downloaded, but this Linux lacks libraries it needs: {why}. Install them with "
                 "your system's software manager, then try again.",
    "robot": "The robots' browser is not installed on this computer yet. The member installs it in Business Builder's "
             "settings. Ask them to, and go on without it until then.",
}
_lock = threading.Lock()
_job: dict = {"running": False, "percent": 0, "error": None}
_installer: list[subprocess.Popen] = []               # the one that runs
_sandbox: dict = {"on": None}                         # None: no browser was started yet


def folder() -> pathlib.Path:
    from . import shared
    named = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    return pathlib.Path(named) if named else shared.home() / "browsers"


def _revisions() -> set[str]:
    """The builds the installed Playwright takes (some systems have one of their own)."""
    import playwright
    doc = json.loads((pathlib.Path(playwright.__file__).parent / "driver" / "package" / "browsers.json")
                     .read_text(encoding="utf-8"))
    for b in doc["browsers"]:
        if b["name"] == NAME:
            return {str(b["revision"]), *(str(r) for r in (b.get("revisionOverrides") or {}).values())}
    return set()


def installed() -> pathlib.Path | None:
    """The folder of the right build, once its download is complete."""
    try:
        want = _revisions()
        for d in folder().glob(NAME.replace("-", "_") + "*"):
            if d.name.rpartition("-")[2] in want and (d / "INSTALLATION_COMPLETE").exists():
                return d
    except (OSError, ValueError, KeyError, ImportError):
        pass
    return None


def _program(d: pathlib.Path) -> pathlib.Path | None:
    for p in d.glob("*/*"):
        if p.name in ("chrome-headless-shell", "headless_shell", "chrome-headless-shell.exe", "headless_shell.exe"):
            return p
    return None


def _lacks(d: pathlib.Path) -> str:
    """The shared libraries this Linux does not have for it ("" when it starts)."""
    p = _program(d)
    if p is None or not sys.platform.startswith("linux"):
        return ""
    try:
        r = subprocess.run([str(p), "--version"], capture_output=True, text=True, errors="replace", timeout=30,
                           stdin=subprocess.DEVNULL)
        if r.returncode == 0:
            return ""
        out = subprocess.run(["ldd", str(p)], capture_output=True, text=True, errors="replace", timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    names = sorted({ln.split()[0] for ln in out.splitlines() if "not found" in ln})
    return ", ".join(names) or (r.stderr or "it does not start").strip()[:200]


def state() -> dict:
    with _lock:
        job = dict(_job)
    if job["running"]:
        return {"state": "installing", "percent": job["percent"], "words": WORDS["installing"]}
    if job["error"]:
        return {"state": "failed", "percent": 0, "words": job["error"]}
    if installed() is None:
        return {"state": "missing", "percent": 0, "words": WORDS["missing"]}
    return {"state": "ready", "percent": 100, "words": WORDS["open" if _sandbox["on"] is False else "ready"]}


def install() -> None:
    """Start the download, unless it runs or is done. `state` follows it."""
    with _lock:
        if _job["running"]:
            return
        _job.update(running=True, percent=0, error=None)
    threading.Thread(target=_install, daemon=True, name="browser-install").start()


def _command() -> list[str]:
    return [sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"]


def _install() -> None:
    error = None
    try:
        d = installed()
        if d is None:
            error = _download()
            d = installed()
            if error is None and d is None:
                error = WORDS["failed"].format(why="the download ended without a browser")
        if error is None and d is not None:
            lacks = _lacks(d)
            error = WORDS["libraries"].format(why=lacks) if lacks else None
    except Exception as e:  # noqa: BLE001 - said on the page, never a crash of this thread
        error = WORDS["failed"].format(why=f"{type(e).__name__}: {e}")
    finally:
        with _lock:
            _job.update(running=False, error=error)


def _download() -> str | None:
    """Playwright's own installer (it checks what it fetched). None when it said it is done."""
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(folder())}
    folder().mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen(_command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=env, text=True, encoding="utf-8", errors="replace", start_new_session=True)
    _installer[:] = [p]
    last = said = ""
    for line in p.stdout or ():
        m = re.search(r"(\d+)% of ([\d.]+) MiB", line)
        if m and float(m.group(2)) > 20:              # (the small helpers beside it would send the bar back)
            with _lock:
                _job["percent"] = min(99, int(m.group(1)))
        elif line.strip() and not m:
            last = line.strip()
            if re.match(r"(?:\w+ )?Error: ", last):    # (its stack comes after the reason)
                said = said or last.partition("Error: ")[2]
    if p.wait() == 0:
        return None
    return WORDS["failed"].format(why=(said or last)[:300].rstrip(". ") or f"the installer ended with code {p.returncode}")


def stop() -> None:
    """The app stops: a download that runs ends with it. The next one starts anew."""
    for p in _installer:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)      # (Playwright's installer is two processes)
            except (OSError, AttributeError):         # (no process groups on Windows)
                p.kill()


def _no_sandbox_here(e: Exception) -> bool:
    text = str(e)
    return "No usable sandbox" in text or "sandboxing failed" in text or "setuid sandbox" in text.lower()


def launch(call, kw: dict):
    """Start a browser through `call(**more)` with Chromium's sandbox. Where the system refuses it, once, then without
    (the page says so); a caller that decided itself (the bot's own Chrome) is left alone."""
    if "chromium_sandbox" in kw or "--no-sandbox" in (kw.get("args") or ()):
        return call()
    try:
        if _sandbox["on"] is not False:
            try:
                got = call(chromium_sandbox=True)
                _sandbox["on"] = True
                return got
            except Exception as e:  # noqa: BLE001 - only the sandbox's own refusal is ours to answer
                if not _no_sandbox_here(e):
                    raise
                _sandbox["on"] = False
                print("[browser] this system does not allow Chromium's sandbox; it runs without", flush=True)
        return call(chromium_sandbox=False)
    except Exception as e:
        if "Executable doesn't exist" in str(e):
            raise type(e)(WORDS["robot"]) from None
        raise
