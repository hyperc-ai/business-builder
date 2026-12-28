from __future__ import annotations

import codecs
import dataclasses
import fcntl
import os
import pty
import re
import secrets
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from collections import deque
from typing import Any, Callable

MAX_TOTAL = 3
IDLE_S = 15 * 60
LIFETIME_S = 30 * 60
VIEWER_GONE_S = 180
KEEP_EXITED_S = 600
RING_CHARS = 400_000
MAX_LINKS = 8
MASK = "••••"

SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-ant-[A-Za-z0-9_\-]{8,}"
    r"|sk-[A-Za-z0-9_\-]{16,}"
    r"|xai-[A-Za-z0-9_\-]{16,}"
    r"|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    r"|(?:test|profit|free)-[A-Za-z0-9]{24,}"
    r"|(?<![_\-])bu_[A-Za-z0-9_\-]{20,}"
    r"|ugss_[0-9a-f]{32,}"
    r"|hcbs_[A-Za-z0-9_\-]{20,}"
    r")")
SECRET_PREFIXES = ("sk-", "xai-", "eyJ", "test-", "profit-", "free-", "bu_", "ugss_", "hcbs_")
ANSI_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[ -/]*[0-~]|[\x00-\x08\x0b-\x1f\x7f]")
TOKEN_RUN = re.compile(r"[A-Za-z0-9_\-]+")
EDGE = " \t│┃║|"
OSC8_RE = re.compile(r"\x1b\]8;[^;\x07\x1b]*;([^\x07\x1b]*)(?:\x07|\x1b\\)")
URL_RE = re.compile(r"https?://[^\s\"'<>\x1b\x07]+")
OAUTH_PREFIX = "sk-ant-oat01-"


def visible(s: str) -> str:
    return ANSI_RE.sub("", s)


def _segments(raw: str, text_fn, osc_fn=None) -> tuple[str, int]:
    out, pos, hits = [], 0, 0
    for m in ANSI_RE.finditer(raw):
        t, n = text_fn(raw[pos:m.start()])
        out.append(t)
        hits += n
        esc = m.group(0)
        if osc_fn and esc.startswith("\x1b]"):
            esc, n = osc_fn(esc)
            hits += n
        out.append(esc)
        pos = m.end()
    t, n = text_fn(raw[pos:])
    out.append(t)
    return "".join(out), hits + n


def _mask_secrets(raw: str) -> tuple[str, int]:
    sub = lambda s: SECRET_RE.subn(MASK, s)
    return _segments(raw, sub, sub)


def _mask_runs(raw: str) -> str:
    """Hide every token-character run of a line outside its escape sequences."""
    return _segments(raw, lambda s: TOKEN_RUN.subn(MASK, s), lambda s: SECRET_RE.subn(MASK, s))[0]


def scrub_text(s: str) -> str:
    """One-shot scrub of a short text (a version line, an error message)."""
    sc = Scrubber()
    return "\n".join(sc.line(line) for line in (s or "").split("\n"))


class Scrubber:

    def __init__(self) -> None:
        self.cont = False

    def line(self, raw: str) -> str:
        if self.cont:
            v = visible(raw).strip(EDGE)
            if v and TOKEN_RUN.fullmatch(v):
                return _mask_runs(raw)
            self.cont = False
        out, n = _mask_secrets(raw)
        if SECRET_RE.search(visible(out)):
            out, n = _mask_runs(raw), n + 1
        if n:
            self.cont = visible(out).rstrip(EDGE).endswith(MASK)
        return out


class TokenCapture:

    def __init__(self, prefix: str = OAUTH_PREFIX, min_len: int = 40) -> None:
        self.prefix, self.min_len = prefix, min_len
        self.buf: str | None = None
        self.found: str | None = None

    def line(self, vis: str) -> None:
        v = vis.strip(EDGE)
        if self.buf is not None:
            if v and TOKEN_RUN.fullmatch(v):
                self.buf += v
                return
            self._done()
        i = vis.rfind(self.prefix)
        if i < 0:
            return
        m = TOKEN_RUN.match(vis, i)
        tok = m.group(0) if m else ""
        self.buf = tok
        if vis[i + len(tok):].strip(EDGE):
            self._done()

    def _done(self) -> None:
        if self.buf and len(self.buf) >= self.min_len:
            self.found = self.buf
        self.buf = None

    def finish(self) -> None:
        self._done()


def _held_tail(s: str) -> str:
    m = re.search(r"[A-Za-z0-9_\-.]+$", s)
    run = m.group(0) if m else ""
    if run and len(run) < 400 and any(run.startswith(p) or p.startswith(run) for p in SECRET_PREFIXES):
        return run
    return ""


@dataclasses.dataclass
class Command:
    argv: list[str]
    env: dict[str, str]
    cwd: str
    runtime: str
    purpose: str
    title: str = ""
    help: str = ""
    lifetime_s: float = LIFETIME_S
    on_exit: Callable[["Session"], Any] | None = None
    on_secret: Callable[[str], Any] | None = None


class Busy(RuntimeError):
    pass


class Closed(RuntimeError):
    pass


_SHIM = ("import os, sys, fcntl, termios\n"
         "os.setsid()\n"
         "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
         "try:\n"
         "    os.execvp(sys.argv[1], sys.argv[1:])\n"
         "except OSError as e:\n"
         "    sys.stderr.write('cannot start %s: %s\\r\\n' % (sys.argv[1], e.strerror))\n"
         "    os._exit(127)\n")


def _winsize(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _clamp(cols: Any, rows: Any) -> tuple[int, int]:
    try:
        c, r = int(cols), int(rows)
    except (TypeError, ValueError):
        c, r = 100, 30
    return max(20, min(c, 400)), max(5, min(r, 200))


class Session:
    def __init__(self, cmd: Command, cols: int = 100, rows: int = 30) -> None:
        self.id = secrets.token_urlsafe(16)
        self.cmd = cmd
        self.runtime, self.purpose = cmd.runtime, cmd.purpose
        self.created = self.last_io = self.last_view = time.time()
        self.ended_at: float | None = None
        self.exit_code: int | None = None
        self.alive = True
        self.closed_reason = ""
        self.result: dict | None = None
        self.captured = False
        self.links: list[str] = []
        self._chunks: deque[tuple[int, str]] = deque()
        self._chars = 0
        self._seq = 0
        self._dropped = False
        self._tail: deque[str] = deque(maxlen=200)
        self._lock = threading.Lock()
        self._scrub = Scrubber()
        self._capture = TokenCapture() if cmd.on_secret else None
        self._stored: str | None = None
        cols, rows = _clamp(cols, rows)
        master, slave = pty.openpty()
        _winsize(slave, cols, rows)
        try:
            self.proc = subprocess.Popen([sys.executable, "-I", "-c", _SHIM, *cmd.argv], stdin=slave, stdout=slave,
                                         stderr=slave, cwd=cmd.cwd, env=cmd.env, close_fds=True)
        except OSError:
            os.close(master)
            os.close(slave)
            raise
        os.close(slave)
        self.master = master
        os.set_blocking(master, False)
        threading.Thread(target=self._reader, daemon=True, name=f"term-{self.id[:6]}").start()

    def _append(self, text: str) -> None:
        if not text:
            return
        self.last_io = time.time()
        with self._lock:
            self._seq += 1
            self._chunks.append((self._seq, text))
            self._chars += len(text)
            while self._chars > RING_CHARS and len(self._chunks) > 1:
                _, old = self._chunks.popleft()
                self._chars -= len(old)
                self._dropped = True

    def _add_link(self, url: str) -> None:
        url = url.rstrip(".,);:]}'\"")
        if not url.startswith(("https://", "http://")) or SECRET_RE.search(url) or len(url) > 2000:
            return
        for i, u in enumerate(self.links):
            if u == url or u.startswith(url):
                return
            if url.startswith(u):
                self.links[i] = url
                return
        if len(self.links) < MAX_LINKS:
            self.links.append(url)

    def _emit(self, text: str) -> None:
        parts = re.split(r"(\r?\n)", text)
        out = []
        for i in range(0, len(parts), 2):
            raw = parts[i]
            sep = parts[i + 1] if i + 1 < len(parts) else ""
            if not raw and not sep:
                continue
            vis = visible(raw)
            for u in OSC8_RE.findall(raw):
                self._add_link(u)
            for u in URL_RE.findall(vis):
                self._add_link(u)
            if self._capture is not None:
                self._capture.line(vis)
            if vis.strip():
                self._tail.append(scrub_text(vis))
            out.append(self._scrub.line(raw) + sep)
        self._append("".join(out))
        self._maybe_store()

    def _maybe_store(self) -> None:
        cap = self._capture
        if cap is None or not cap.found or cap.found == self._stored or not self.cmd.on_secret:
            return
        self._stored = cap.found
        try:
            self.cmd.on_secret(cap.found)
            self.captured = True
        except Exception as e:
            self._append(f"\r\n[could not store the token: {type(e).__name__}]\r\n")

    def _reader(self) -> None:
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        pending, last_data, exited_at = "", time.time(), None
        while True:
            try:
                r, _, _ = select.select([self.master], [], [], 0.1)
            except (OSError, ValueError):
                break
            if r:
                try:
                    b = os.read(self.master, 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    b = b""
                if not b:
                    break
                pending += dec.decode(b)
                last_data = time.time()
                cut = pending.rfind("\n") + 1
                if cut:
                    self._emit(pending[:cut])
                    pending = pending[cut:]
                if len(pending) > 8192:
                    self._emit(pending)
                    pending = ""
                continue
            now = time.time()
            if pending and now - last_data >= 0.12:
                keep = _held_tail(pending) if now - last_data < 1.0 else ""
                if len(keep) < len(pending):
                    self._emit(pending[:len(pending) - len(keep)])
                    pending = keep
            if self.proc.poll() is not None:
                exited_at = exited_at or now
                if now - max(exited_at, last_data) > 1.0:
                    break
        pending += dec.decode(b"", final=True)
        if pending:
            self._emit(pending)
        try:
            self.exit_code = self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._kill()
            self.exit_code = self.proc.poll()
        if self._capture is not None:
            self._capture.finish()
            self._maybe_store()
        try:
            os.close(self.master)
        except OSError:
            pass
        if self.closed_reason:
            self._append(f"\r\n\x1b[2m[{self.closed_reason}]\x1b[0m\r\n")
        if self.cmd.on_exit:
            try:
                self.cmd.on_exit(self)
            except Exception as e:
                self.result = self.result or {"ok": False, "message": f"after-exit check failed: {e}"}
        self.ended_at = time.time()
        self.alive = False

    def read(self, after: int = 0) -> dict:
        self.last_view = time.time()
        with self._lock:
            data = "".join(t for s, t in self._chunks if s > after)
            if after and self._dropped and self._chunks and after < self._chunks[0][0] - 1:
                data = "\r\n[… earlier output dropped …]\r\n" + data
            return {"id": self.id, "data": data, "next": self._seq, "alive": self.alive, "exit_code": self.exit_code,
                    "links": list(self.links), "result": self.result if not self.alive else None,
                    "captured": self.captured, "runtime": self.runtime, "purpose": self.purpose,
                    "title": self.cmd.title, "help": self.cmd.help}

    def write(self, data: str) -> None:
        if not self.alive or self.proc.poll() is not None:
            raise Closed("the program has ended")
        b = data.encode("utf-8")
        self.last_io = self.last_view = time.time()
        off, deadline = 0, time.time() + 3
        while off < len(b):
            try:
                off += os.write(self.master, b[off:])
            except BlockingIOError:
                if time.time() > deadline:
                    raise TimeoutError("the program is not reading its input")
                select.select([], [self.master], [], 0.1)
            except OSError as e:
                raise Closed(str(e))

    def resize(self, cols: Any, rows: Any) -> None:
        if self.alive:
            c, r = _clamp(cols, rows)
            try:
                _winsize(self.master, c, r)
            except OSError:
                pass

    def visible_tail(self, n: int = 40) -> str:
        return "\n".join(list(self._tail)[-n:])

    def _kill(self) -> None:
        for sig, wait in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
            if self.proc.poll() is not None:
                return
            try:
                os.killpg(self.proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                try:
                    self.proc.send_signal(sig)
                except ProcessLookupError:
                    return
            end = time.time() + wait
            while self.proc.poll() is None and time.time() < end:
                time.sleep(0.05)

    def close(self, reason: str = "") -> None:
        if self.alive and reason and not self.closed_reason:
            self.closed_reason = reason
        self._kill()


_sessions: dict[str, Session] = {}
_reg = threading.Lock()
_reaper: threading.Thread | None = None


def open_session(cmd: Command, cols: Any = 100, rows: Any = 30) -> Session:
    with _reg:
        _forget_old()
        for s in list(_sessions.values()):
            if s.alive and s.runtime == cmd.runtime:
                threading.Thread(target=s.close, args=("closed: another terminal for this agent was opened",),
                                 daemon=True).start()
        live = [s for s in _sessions.values() if s.alive and s.runtime != cmd.runtime]
        if len(live) >= MAX_TOTAL:
            raise Busy("three terminals are already open — close one first")
        s = Session(cmd, *_clamp(cols, rows))
        _sessions[s.id] = s
    _ensure_reaper()
    return s


def get(tid: str) -> Session | None:
    return _sessions.get(tid)


def sessions() -> list[Session]:
    return list(_sessions.values())


def open_for(runtime: str) -> Session | None:
    return next((s for s in _sessions.values() if s.alive and s.runtime == runtime), None)


def close(tid: str, reason: str = "closed") -> bool:
    s = _sessions.get(tid)
    if not s:
        return False
    s.close(reason)
    return True


def close_all(reason: str = "the app stopped") -> None:
    for s in list(_sessions.values()):
        if s.alive:
            s.close(reason)


def _forget_old() -> None:
    now = time.time()
    for tid, s in list(_sessions.items()):
        if not s.alive and s.ended_at and now - s.ended_at > KEEP_EXITED_S:
            _sessions.pop(tid, None)


def sweep(now: float | None = None) -> None:
    """Close sessions past their idle time, viewer timeout or lifetime (the reaper calls it)."""
    now = now or time.time()
    for s in list(_sessions.values()):
        if not s.alive:
            continue
        if now - s.created > s.cmd.lifetime_s:
            lim = s.cmd.lifetime_s
            s.close(f"closed: the {int(lim // 60)}-minute limit was reached" if lim >= 120 and lim % 60 == 0
                    else f"closed: the {int(lim)}-second limit was reached")
        elif now - s.last_io > IDLE_S:
            s.close("closed: idle for 15 minutes")
        elif now - s.last_view > VIEWER_GONE_S:
            s.close("closed: nobody was watching this terminal")
    with _reg:
        _forget_old()


def _reap_loop() -> None:
    while True:
        time.sleep(2)
        try:
            sweep()
        except Exception:
            pass


def _ensure_reaper() -> None:
    global _reaper
    if _reaper is None or not _reaper.is_alive():
        _reaper = threading.Thread(target=_reap_loop, daemon=True, name="term-reaper")
        _reaper.start()
