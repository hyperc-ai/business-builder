"""The app is written for Linux and macOS. On Windows this package gives Python what it misses: files, processes,
signals, /proc and the terminal as the app expects them, and bash for its shell commands. The app itself is not changed.

`hcb_winposix.pth` in the bundled Python's site-packages calls `install()` in every interpreter: the app, its children
(`python -I -c ...`), `hcb` and the robots' own scripts. So a start must stay cheap: `install()` replaces names only, and
what is behind them is imported at the first use. On other systems it does nothing.

`HCB_WINPOSIX=off` leaves Python as it is (to look for a fault). See README.md for what is covered and what is not."""
import os
import sys

# "/" as the separator works because of how pathlib and ntpath of 3.12 are written (files.posix_paths). Other versions
# read other names, so they would run half changed. Prove a new one with tests/ on a Windows machine, then add it here.
PYTHON = (3, 12)
_done = False


def install() -> bool:
    """Put the layer in place, once per process. True when it is on."""
    global _done
    if _done:
        return True
    if sys.platform != "win32" or os.environ.get("HCB_WINPOSIX") == "off":
        return False
    if sys.version_info[:2] != PYTHON:
        # os._exit: an exception inside a .pth file is printed and then ignored, and Python would go on without the layer
        sys.stderr.write(f"This copy of Business Builder needs Python {PYTHON[0]}.{PYTHON[1]} on Windows and was started "
                         f"with {sys.version.split()[0]}. Install the app again to get the right one.\n")
        sys.stderr.flush()
        os._exit(3)
    _done = True
    from . import files, hooks
    files.install()
    hooks.install()
    return True


class Lazy:
    """A module of ours, imported when one of its names is first asked for."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        import importlib
        value = getattr(importlib.import_module("winposix." + self._name), attr)
        setattr(self, attr, value)              # the next look finds it at once
        return value


class Over:
    """A module with some names of ours in front."""

    def __init__(self, real, **names):
        self.__dict__.update(names)
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)
