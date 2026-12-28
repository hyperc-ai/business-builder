"""The app's terminal (bizbuilder/terminal.py) on a Windows pseudo console. That module speaks to a PTY through os, select,
fcntl, pty and subprocess: `patch` gives it, and nobody else, versions of these that know a pseudo console's number.

A console's program is in a job of its own like every other session (procs.py), so closing the terminal ends all of it."""
from __future__ import annotations

import collections
import ctypes
import os
import select
import struct
import subprocess
import threading
import time

from . import Over, procs, sigs, win
from . import shell as sh

FIRST = 1_000_000                        # our numbers begin far above any descriptor of the C runtime
DRAIN_S = 0.25                           # what a program wrote last comes out of the console a moment after its end


class _STARTUP(ctypes.Structure):
    _fields_ = [("cb", win.D), ("r1", win.P), ("desktop", win.P), ("title", win.P), ("place", win.D * 7), ("flags", win.D),
                ("show", ctypes.c_uint16), ("cb2", ctypes.c_uint16), ("r2", win.P), ("stdin", win.H), ("stdout", win.H),
                ("stderr", win.H), ("attributes", win.P)]


class _PROCESS(ctypes.Structure):
    _fields_ = [("process", win.H), ("thread", win.H), ("pid", win.D), ("tid", win.D)]


class _COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


_PH = ctypes.POINTER(win.H)
CreatePipe = win.fn("CreatePipe", win.B, _PH, _PH, win.P, win.D)
WriteFile = win.fn("WriteFile", win.B, win.H, win.P, win.D, ctypes.POINTER(win.D), win.P)
CreatePseudoConsole = win.fn("CreatePseudoConsole", ctypes.c_long, _COORD, win.H, win.H, win.D, _PH)
ResizePseudoConsole = win.fn("ResizePseudoConsole", ctypes.c_long, win.H, _COORD)
ClosePseudoConsole = win.fn("ClosePseudoConsole", None, win.H)
InitializeProcThreadAttributeList = win.fn("InitializeProcThreadAttributeList", win.B, win.P, win.D, win.D,
                                           ctypes.POINTER(ctypes.c_size_t))
UpdateProcThreadAttribute = win.fn("UpdateProcThreadAttribute", win.B, win.P, win.D, ctypes.c_size_t, win.P,
                                   ctypes.c_size_t, win.P, win.P)
CreateProcessW = win.fn("CreateProcessW", win.B, ctypes.c_wchar_p, win.P, win.P, win.P, win.B, win.D, win.P,
                        ctypes.c_wchar_p, win.P, ctypes.POINTER(_PROCESS))


class Console:
    """One pseudo console: its two pipes, the program in it, and what it printed and nobody read yet."""

    def __init__(self):
        self.cols, self.rows, self.hpc = 100, 30, None
        self.buffer, self.ended, self.ready = collections.deque(), False, threading.Event()
        self.lock = threading.Lock()

    def start(self, argv: list[str], cwd: str, env: dict[str, str]):
        ends = [win.H() for _ in range(4)]
        in_read, self.write_end, self.read_end, out_write = ends
        if not CreatePipe(ctypes.byref(in_read), ctypes.byref(self.write_end), None, 0) or \
                not CreatePipe(ctypes.byref(self.read_end), ctypes.byref(out_write), None, 0):
            raise win.error()
        hpc = win.H()
        failed = CreatePseudoConsole(_COORD(self.cols, self.rows), in_read, out_write, 0, ctypes.byref(hpc))
        win.CloseHandle(in_read)
        win.CloseHandle(out_write)
        if failed:
            raise OSError(f"Windows could not open a terminal (0x{failed & 0xFFFFFFFF:08X})")
        self.hpc = hpc
        size = ctypes.c_size_t()
        InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        startup = _STARTUP(cb=ctypes.sizeof(_STARTUP), flags=0x100)        # empty standard handles: the console's own are
        startup.attributes = ctypes.addressof(attributes)                  # taken, never this process's pipes
        if not InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)) or \
                not UpdateProcThreadAttribute(attributes, 0, 0x20016, hpc, ctypes.sizeof(win.H), None, None):
            self.close()
            raise win.error()
        exe, line = sh.command_line(argv, env)
        line = ctypes.create_unicode_buffer(line)
        block = ctypes.create_unicode_buffer("".join(f"{k}={env[k]}\0" for k in sorted(env, key=str.upper)) + "\0")
        got = _PROCESS()
        # A program started in a group of its own passes "Ctrl+C does nothing" on to its children. Not to these
        win.k32.SetConsoleCtrlHandler(None, False)

        def make():
            # unicode environment, with attributes, suspended until it is in its job
            if not CreateProcessW(exe, line, None, None, False, 0x400 | 0x80000 | 0x4, block, cwd, ctypes.byref(startup),
                                  ctypes.byref(got)):
                e = win.error(exe)
                self.close()
                raise e
            return got.process, got.thread, got.pid
        (self.process, thread, self.pid), job = procs.in_own_job(make)
        if job is not None:
            with procs._lock:
                procs._forget()
                procs._jobs[self.pid] = job
        win.CloseHandle(thread)
        threading.Thread(target=self._read, daemon=True, name="winposix-console").start()
        threading.Thread(target=self._wait, daemon=True, name="winposix-console-end").start()

    def _read(self):
        buf, got = ctypes.create_string_buffer(65536), win.D()
        while win.ReadFile(self.read_end, buf, len(buf), ctypes.byref(got), None):
            if got.value:
                self.last = time.monotonic()
                self.buffer.append(buf.raw[:got.value])
                self.ready.set()
        self.ended = True
        self.ready.set()
        win.CloseHandle(self.read_end)

    def _wait(self):
        """The console stays when its program has ended, and its pipe with it: closed here, once it has been quiet."""
        win.WaitForSingleObject(self.process, win.FOREVER)
        self.last = max(getattr(self, "last", 0.0), time.monotonic())
        until = time.monotonic() + 5
        while time.monotonic() < min(until, self.last + DRAIN_S):
            time.sleep(0.05)
        self.close()

    def write(self, data: bytes) -> int:
        n = win.D()
        with self.lock:
            if self.hpc is None or not WriteFile(self.write_end, bytes(data), len(data), ctypes.byref(n), None):
                raise OSError(5, "Input/output error")
        return n.value

    def resize(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        with self.lock:
            if self.hpc is not None:
                ResizePseudoConsole(self.hpc, _COORD(cols, rows))

    def close(self):
        with self.lock:
            hpc, self.hpc = self.hpc, None
            if hpc is not None:
                win.CloseHandle(self.write_end)
        if hpc is not None:
            ClosePseudoConsole(hpc)                        # ends what is still attached to it


class Program:
    """What terminal.Session uses of Popen."""

    def __init__(self, console: Console):
        self.console, self.pid, self.returncode = console, console.pid, None

    def poll(self):
        if self.returncode is None and win.WaitForSingleObject(self.console.process, 0) == 0:
            code = win.D()
            win.GetExitCodeProcess(self.console.process, ctypes.byref(code))
            self.returncode = sigs.folded(code.value)
        return self.returncode

    def wait(self, timeout=None):
        ms = win.FOREVER if timeout is None else int(timeout * 1000)
        if win.WaitForSingleObject(self.console.process, ms) == win.STILL_WAITING:
            raise subprocess.TimeoutExpired("terminal", timeout)
        return self.poll()

    def send_signal(self, sig):
        if self.poll() is None:
            procs.killpg(self.pid, sig)


# ---- the module's own os, select, pty, fcntl and subprocess

_open: dict[int, Console] = {}
_numbers = [FIRST]


def _openpty():
    c, m = Console(), _numbers[0]
    _numbers[0] += 2
    _open[m] = _open[m + 1] = c
    return m, m + 1


def _popen(args, stdin=None, cwd=None, env=None, **k):
    c = _open.get(stdin)
    if c is None:
        return subprocess.Popen(args, stdin=stdin, cwd=cwd, env=env, **k)
    args = list(args)
    if args[1:3] == ["-I", "-c"]:                          # [python, -I, -c, terminal._SHIM, program...]: the shim makes a
        args = args[4:]                                    # POSIX session around the program, which the console is already
    env = procs.child_env(env)
    if "/" not in args[0] and "\\" not in args[0]:
        import shutil
        args[0] = shutil.which(args[0], path=next(v for k_, v in env.items() if k_.upper() == "PATH")) or args[0]
    c.start(sh.argv(args, False), os.path.abspath(cwd or "."), env)
    return Program(c)


def _select(r, w, x, timeout=None):
    if r and r[0] in _open:
        c = _open[r[0]]
        if not c.buffer and not c.ended:
            c.ready.wait(timeout)
        c.ready.clear()
        return (list(r) if c.buffer or c.ended else []), [], []
    if w and w[0] in _open:
        return [], list(w), []
    return select.select(r, w, x, timeout)


def _read(fd, n):
    c = _open.get(fd)
    if c is None:
        return os.read(fd, n)
    if c.buffer:
        return c.buffer.popleft()
    if c.ended:
        return b""
    raise BlockingIOError(11, "Resource temporarily unavailable")


def _write(fd, data):
    c = _open.get(fd)
    return os.write(fd, data) if c is None else c.write(data)


def _close(fd):
    if fd not in _open:
        return os.close(fd)
    c = _open.pop(fd)
    if (fd - FIRST) % 2 == 0:                              # the app's end; the program's end is closed right after the start
        c.close()


def _ioctl(fd, request, arg=0, *a):
    c = _open.get(fd)
    if c is not None:
        rows, cols = struct.unpack("HHHH", arg)[:2]
        c.resize(cols, rows)
    return 0


def patch(terminal) -> None:
    terminal.pty = Over(terminal.pty, openpty=_openpty)
    terminal.select = Over(select, select=_select)
    terminal.fcntl = Over(terminal.fcntl, ioctl=_ioctl)
    terminal.subprocess = Over(subprocess, Popen=_popen)
    terminal.os = Over(os, read=_read, write=_write, close=_close,
                        set_blocking=lambda fd, on: None if fd in _open else os.set_blocking(fd, on))
