"""What the layer costs at every start of Python, and that it loads only what is used."""
import os
import subprocess
import sys
import time


def quickest(code, n=20):
    """The fastest start of Python without and with the layer, in ms: taken in turns, so other work on the machine hits both."""
    best = {"off": 1e9, "": 1e9}
    for _ in range(n):
        for on in best:
            t = time.perf_counter()
            subprocess.run([sys.executable, "-X", "utf8", "-c", code], env={**os.environ, "HCB_WINPOSIX": on}, check=True)
            best[on] = min(best[on], (time.perf_counter() - t) * 1000)
    return best["off"], best[""]


def test_a_start_loads_only_what_is_used(python):
    code, out = python("import sys; print(sorted(m for m in sys.modules if m.startswith('winposix') or m in "
                       "('ctypes', 'subprocess', 'threading', 'shutil', 'tempfile')))")
    assert code == 0 and out == "['winposix', 'winposix.files', 'winposix.hooks']"
    code, out = python("import json, pathlib, sys, subprocess, socket, sqlite3, shutil, tempfile, signal\n"
                       "p = pathlib.Path('.').resolve(); list(p.iterdir()); p.exists(); open(pathlib.__file__).read()\n"
                       "print([m for m in sys.modules if 'ctypes' in m or m.startswith('winposix.')])")
    assert out == "['winposix.files', 'winposix.hooks']"


def test_a_start_costs_little():
    """About 5 and 10 ms on a quiet machine; the limits leave room for a busy one."""
    for code, most in (("pass", 40), ("import subprocess", 60)):
        off, on = quickest(code)
        print(f"python -c '{code}': {off:.0f} ms, with the layer {on:.0f} ms")
        assert on - off < most


def test_it_can_be_switched_off(python):
    code, out = python("import os, sys; print(os.sep, 'fcntl' in sys.modules)", env={**os.environ, "HCB_WINPOSIX": "off"})
    assert out == "\\ False"


def test_isolated_python_has_it_too():
    out = subprocess.run([sys.executable, "-I", "-c", "import os, fcntl; print(os.sep, os.WNOHANG)"], capture_output=True, text=True)
    assert out.stdout == "/ 1\n", out.stderr


def test_every_module_of_the_app_can_be_imported(python):
    code, out = python("""
import importlib, pkgutil, bizbuilder, sys
bad = []
for m in pkgutil.walk_packages(bizbuilder.__path__, 'bizbuilder.'):
    if m.name.endswith('__main__') or '.templates.' in m.name: continue
    try: importlib.import_module(m.name)
    except BaseException as e: bad.append(f'{m.name}: {type(e).__name__}: {e}')
print(len([m for m in sys.modules if m.startswith('bizbuilder')]), bad)
""", timeout=300)
    n, _, bad = out.splitlines()[-1].partition(" ")
    assert code == 0 and int(n) > 100 and bad == "[]", out[-3000:]
