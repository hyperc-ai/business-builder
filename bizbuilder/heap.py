"""The app process's own heap: memory it freed goes back to the system."""
from __future__ import annotations

import ctypes
import gc
import linecache
import os
import sys
import sysconfig
import threading
import time

MMAP_THRESHOLD = 1024 * 1024
TRIM_THRESHOLD = 2 * MMAP_THRESHOLD
ARENAS = 4
TRIM_EVERY_S = 60.0
CHECK_EVERY_S = 3.0
GROWN = 64 * 1024 * 1024
COLLECT_EVERY_S = 300.0
COLLECT_GROWN_S = 60.0
COLLECT_SHARE = 200
RESTARTED = "HCB_HEAP_RESTARTED"
_M_TRIM_THRESHOLD, _M_MMAP_THRESHOLD, _M_ARENA_MAX = -1, -3, -8

_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_libc = None
_lock = threading.Lock()
_thread: threading.Thread | None = None
_at_trim: list = []
stats = {"tuned": False, "objects": "python", "trims": 0, "last_trim_ms": None, "collections": 0,
         "last_collect_ms": None}


def enabled() -> bool:
    return os.environ.get("HCB_HEAP", "on").strip().lower() not in ("0", "off", "false", "no")


def _glibc():
    global _libc
    if _libc is None:
        try:
            lib = ctypes.CDLL(None)
            lib.malloc_trim.argtypes = [ctypes.c_size_t]
            lib.mallopt.argtypes = [ctypes.c_int, ctypes.c_int]
            _libc = lib
        except (OSError, AttributeError):
            _libc = False
    return _libc or None


def objects_on_malloc() -> bool:
    """The very first thing in `serve`: Python's small objects on malloc."""
    if os.environ.pop(RESTARTED, None):
        os.environ.pop("PYTHONMALLOC", None)
        stats["objects"] = "malloc"
        return True
    if not enabled() or _glibc() is None or os.environ.get("PYTHONMALLOC") or not sys.executable or \
            sysconfig.get_config_var("Py_GIL_DISABLED"):
        return False
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        os.execve(sys.executable, sys.orig_argv, {**os.environ, "PYTHONMALLOC": "malloc", RESTARTED: "1"})
    except (OSError, ValueError):
        pass
    return False


def tune() -> bool:
    """Once, before any thread starts (serve): Arrow's pool, the thresholds, the arenas."""
    lib = _glibc() if enabled() else None
    if lib is None:
        return False
    ok = all(lib.mallopt(opt, value) == 1 for opt, value in (
        (_M_MMAP_THRESHOLD, MMAP_THRESHOLD), (_M_TRIM_THRESHOLD, TRIM_THRESHOLD), (_M_ARENA_MAX, ARENAS)))
    if ok:
        for name, value in (("MALLOC_ARENA_MAX", ARENAS), ("ARROW_DEFAULT_MEMORY_POOL", "system")):
            os.environ.setdefault(name, str(value))
    stats["tuned"] = ok
    return ok


def trim() -> bool:
    """Every arena's free pages back to the system now."""
    lib = _glibc() if enabled() else None
    if lib is None:
        return False
    t0 = time.monotonic()
    lib.malloc_trim(0)
    stats["trims"] += 1
    stats["last_trim_ms"] = round((time.monotonic() - t0) * 1000, 1)
    return True


def at_trim(fn) -> None:
    """Have the heap-trim thread call `fn` before each of its trims (about once a minute): something small to let go of, safe from any thread at any time."""
    if fn not in _at_trim:
        _at_trim.append(fn)


def _let_go() -> None:
    if sys.version_info >= (3, 13):
        linecache.clearcache()
    for fn in list(_at_trim):
        try:
            fn()
        except Exception:
            pass


def settle() -> None:
    """Once, when the start has loaded everything (serve): what is there now stays for the life of the process, so no later collection walks it."""
    if enabled():
        gc.collect()
        gc.freeze()


def collect() -> float:
    """A full garbage collection now; the seconds it took (the interpreter stands still meanwhile)."""
    t0 = time.monotonic()
    gc.collect()
    took = time.monotonic() - t0
    stats["collections"] += 1
    stats["last_collect_ms"] = round(took * 1000, 1)
    return took


def start() -> None:
    """The heap-trim thread (serve, once)."""
    global _thread
    if not enabled() or _glibc() is None:
        return
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_loop, daemon=True, name="heap-trim")
            _thread.start()


def _held() -> int:
    """The bytes of its own this process holds in RAM (resident − file pages); 0 where /proc does not say."""
    try:
        with open("/proc/self/statm") as f:
            _size, resident, shared = f.read().split()[:3]
        return (int(resident) - int(shared)) * _PAGE
    except (OSError, ValueError):
        return 0


def _loop() -> None:
    floor, step, wait, last = _held(), GROWN, TRIM_EVERY_S, time.monotonic()
    collected, took = last, 0.0
    while True:
        time.sleep(CHECK_EVERY_S)
        try:
            held, now = _held(), time.monotonic()
            floor = min(floor, held)
            grown = held - floor >= step
            if now - collected >= max(COLLECT_GROWN_S if grown else COLLECT_EVERY_S, took * COLLECT_SHARE):
                took = collect()
                collected = now
            elif not grown and now - last < wait:
                continue
            _let_go()
            trim()
            left, last = _held(), time.monotonic()
            if held - left >= ((held - floor) // 4 if grown else GROWN // 4):
                step, wait = GROWN, TRIM_EVERY_S
            elif grown:
                step, wait = min(step * 2, 16 * GROWN), CHECK_EVERY_S
            else:
                wait = min(wait * 2, TRIM_EVERY_S)
                step = GROWN if wait == TRIM_EVERY_S else step
            floor = left
        except Exception:
            pass
