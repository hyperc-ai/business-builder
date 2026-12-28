"""Signals between the app's processes. A Python process that sets a handler for SIGTERM, SIGHUP or SIGUSR1 listens on a
named event of its own (Local\\hcb-sig-<pid>-<number>), and os.kill sets that event. A process that does not listen ends,
as an unhandled signal would end it on Linux. The exit code then says which signal it was, and Popen shows it as -15."""
from __future__ import annotations

import _thread
import ctypes
import os
import signal
import sys
import threading

from . import win
from .hooks import SIGNALS, real

_C = (2, 4, 6, 8, 11, 15, 21, 22)         # the numbers the C runtime of Windows has
_IGNORED = (17, 18, 28)                   # nothing happens without a handler
_CARRIER = 8                              # SIGFPE: known to the C runtime and never raised here. It carries SIGALRM
ENDED_BY = 0xC0DE0000                     # + n: the exit code of a process that ended by signal n
SOON_S = 0.75                             # the main thread has this long to notice a signal

_real_signal, _real_getsignal, _real_raise = real["signal"], real["getsignal"], real["raise_signal"]
_own: dict[int, object] = {}              # handlers of the numbers Windows does not have
_events: dict[int, int] = {}
_wake, _lock, _listening = win.CreateEventW(None, False, False, None), threading.Lock(), [False]


def event_name(pid: int, n: int) -> str:
    return f"Local\\hcb-sig-{pid}-{n}"


def _listen(n: int) -> None:
    with _lock:
        if n not in _events:
            _events[n] = win.CreateEventW(None, False, False, event_name(os.getpid(), n))
        if not _listening[0]:
            _listening[0] = True
            threading.Thread(target=_loop, daemon=True, name="winposix-signals").start()
    win.SetEvent(_wake)


def _loop() -> None:
    while True:
        with _lock:
            items = list(_events.items())
        handles = (win.H * (len(items) + 1))(_wake, *[h for _, h in items])
        got = win.WaitForMultipleObjects(len(items) + 1, handles, False, win.FOREVER)
        if 0 < got <= len(items):
            n = items[got - 1][0]
            if n in _C:
                threading.Thread(target=_deliver, args=(n,), daemon=True, name="winposix-signal").start()
            elif callable(_own.get(n)):
                try:
                    _own[n](n, None)
                except Exception:  # noqa: BLE001 - a handler's fault never stops the listening
                    sys.excepthook(*sys.exc_info())


_due: dict[int, object] = {}              # number -> the delivery the main thread has not taken yet
_taken: set[int] = set()                  # numbers whose handler ran in a thread instead


def _deliver(n: int) -> None:
    """The handler runs in the main thread, where Python wants it. But a main thread that waits for an Event or a process
    does not notice a signal on Windows until the wait ends. After SOON_S the handler runs here instead: what it does is
    mostly to set that Event. One that raises (SystemExit) is left to the main thread after all."""
    import time
    ticket = _due[n] = object()
    _interrupt(n)
    until = time.monotonic() + SOON_S
    while time.monotonic() < until:
        time.sleep(0.02)
        if _due.get(n) is not ticket:
            return
    f = _plain(_real_getsignal(n))
    if not callable(f):
        return
    _taken.add(n)
    if _due.pop(n, None) is not ticket:
        _taken.discard(n)
        return
    try:
        f(n, None)
    except BaseException:  # noqa: BLE001 - see above
        _taken.discard(n)
        _interrupt(n)


def _interrupt(n: int) -> None:
    _thread.interrupt_main(n)
    try:
        win.SetEvent(_sigint_event())     # wakes time.sleep(), which then looks at what is pending
    except Exception:  # noqa: BLE001 - only a faster answer
        pass


def _sigint_event():
    f = ctypes.pythonapi._PyOS_SigintEvent
    f.restype = ctypes.c_void_p
    return f()


def _counted(n: int, handler):
    def run(num, frame):
        if _due.pop(n, None) is None and n in _taken:
            _taken.discard(n)             # late: it has run in a thread
            return None
        return handler(num, frame)
    run.__wrapped__ = handler
    return run


def _plain(handler):
    return getattr(handler, "__wrapped__", handler) if getattr(handler, "__qualname__", "") == "_counted.<locals>.run" \
        else handler


def set_handler(n, handler):
    n = int(n)
    if n == 14:
        old = _own.get(14, signal.SIG_DFL)
        _own[14] = handler
        _real_signal(_CARRIER, (lambda _n, frame: handler(14, frame)) if callable(handler) else signal.SIG_DFL)
        return old
    if n == 15 and callable(handler):
        old = _plain(_real_signal(15, _counted(15, _plain(handler))))
        _listen(15)
        return old
    if n in _C:
        return _plain(_real_signal(n, handler))
    if n not in SIGNALS.values() or n == 9:
        raise ValueError("signal number out of range")
    if threading.current_thread() is not threading.main_thread():
        raise ValueError("signal only works in main thread of the main interpreter")
    old = _own.get(n, signal.SIG_DFL)
    _own[n] = handler
    if callable(handler):
        _listen(n)
    return old


def get_handler(n):
    n = int(n)
    return _plain(_real_getsignal(n)) if n in _C else _own.get(n, signal.SIG_DFL)


# ---- SIGALRM

_timer = [None]


def setitimer(which, seconds, interval=0.0):
    """The handler runs in the main thread. A long call into C (pyarrow, a lock) sees it when the call returns."""
    old, _timer[0] = _timer[0], None
    if old is not None:
        old.cancel()
    if seconds and seconds > 0:
        def fire():
            if _timer[0] is not t:
                return
            if callable(_own.get(14)):
                _interrupt(_CARRIER)
                if interval:
                    setitimer(which, interval, interval)
            elif _own.get(14, signal.SIG_DFL) == signal.SIG_DFL:
                _end_self(14)
        t = threading.Timer(seconds, fire)
        t.daemon = True
        _timer[0] = t
        t.start()
    return (0.0, 0.0)


def alarm(seconds):
    setitimer(0, float(seconds))
    return 0


# ---- sending

def _end_self(n: int) -> None:
    for f in (sys.stdout, sys.stderr):
        try:
            f.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(ctypes.c_int32(ENDED_BY + n).value)


def raise_signal(n):
    """Without a handler the process ends as that signal's, not with the C runtime's exit code 3."""
    n = int(n)
    if get_handler(n) == signal.SIG_DFL and n in (1, 9, 10, 12, 14, 15):
        _end_self(n)
    elif n in _C:
        _real_raise(n)
    elif callable(_own.get(n)):
        _own[n](n, None)


def kill(pid, sig):
    pid, sig = int(pid), int(sig)
    if pid <= 0:
        from . import procs
        return procs.killpg(-pid if pid < -1 else procs.getpgid(0), sig)
    if not win.alive(pid):
        raise ProcessLookupError(3, "No such process")
    if sig == 0:
        return
    me = pid == os.getpid()
    if me and sig != 9 and get_handler(sig) != signal.SIG_DFL:
        h = get_handler(sig)
        if callable(h):
            win.SetEvent(_events[sig]) if sig in _events else raise_signal(sig)
        return
    if me and sig not in _IGNORED:
        _end_self(sig)
    if sig != 9:
        e = win.OpenEventW(0x2, False, event_name(pid, sig))
        if e:
            win.SetEvent(e)
            win.CloseHandle(e)
            return
        if sig in _IGNORED:
            return
    end(pid, sig)


def end(pid: int, sig: int) -> None:
    h = win.OpenProcess(0x1, False, pid)
    if not h:
        if not win.alive(pid):
            raise ProcessLookupError(3, "No such process")
        raise PermissionError(1, "Operation not permitted")
    try:
        if not win.TerminateProcess(h, ENDED_BY + sig) and win.alive(pid):
            raise PermissionError(1, "Operation not permitted")
    finally:
        win.CloseHandle(h)


# Windows' own words for: Ctrl+C or a closed console, a wrong address, no stack left, abort()
_CRASHES = {0xC000013A: -2, 0xC0000005: -11, 0xC00000FD: -11, 0xC0000409: -6}


def folded(code):
    """An exit code as Popen shows it on Linux: -15 for a process that ended by SIGTERM."""
    if code is not None and code & 0xFFFF0000 == ENDED_BY:
        return -(code & 0xFFFF)
    if code in _CRASHES:
        return _CRASHES[code]
    if code is not None and 0x100 <= code <= 0x1F00 and not code & 0xFF:
        return -(code >> 8)               # how an MSYS program ends by a signal of its own (`kill -9 $$`)
    return code
