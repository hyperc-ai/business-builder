"""One process: the environment, the seams, the gateway, then the app's own `serve` (DESIGN.md section 3).

The desktop app starts this and hears from it twice at most, on stdout: `HCB_READY {...}` once the app answers, or
`HCB_FAILED {...}` and exit code 3. Everything else goes to stderr and to <home>/logs/community.log."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import pathlib
import secrets
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request

from . import VERSION, env, shared

STOP_S = 15.0                                         # a stop that takes longer is ended (the clean-up comes on top: the
                                                      # desktop waits 25 s)
LOG_MAX = 5 << 20
FAILED = 3
WORDS = {
    "already_running": "Business Builder is already running with this folder ({home}). Use the window that is open, or "
                       "stop it first.",
    "port": "Port {port} on this computer is in use by another program. Close that program, or start Business Builder "
            "with another port.",
    "home": "Business Builder cannot write to its folder {home}: {why}. Check the folder's permissions and the free "
            "disk space, then start again.",
    "database": "Business Builder cannot open its database in {home}: {why}. The file may be damaged. Keep a copy of "
                "the folder and ask for help.",
    "internal": "Business Builder could not start: {why}. The log {log} says more.",
}


class Failed(Exception):
    """The start cannot go on. `code`: one of the contract's."""

    def __init__(self, code: str, words: str):
        super().__init__(words)
        self.code = code


class Stopped(BaseException):
    """A stop signal that arrived outside the server: the main thread leaves whatever it was doing."""


# ---------------------------------------------------------------------------------------------------------------------
# what is said, and where
# ---------------------------------------------------------------------------------------------------------------------

class Log:
    """stderr and the log file as one stream. Never raises: a desktop app that is gone, or a full disk, must not turn
    a print into an error in the middle of the app's work."""

    encoding, errors, closed = "utf-8", "replace", False

    def __init__(self, stream, path: pathlib.Path | None):
        self.stream, self.path, self.file, self.size = stream, path, None, 0
        self.lock = threading.RLock()
        self._open()

    def _open(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > LOG_MAX:
                os.replace(self.path, self.path.with_suffix(".log.1"))
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            self.file, self.size = os.fdopen(fd, "a", encoding="utf-8", errors="replace"), self.path.stat().st_size
        except OSError:
            self.file = None

    def write(self, text: str) -> int:
        with self.lock:
            for f in (self.stream, self.file):
                try:
                    if f is not None:
                        f.write(text)
                        f.flush()
                except (OSError, ValueError):
                    pass
            self.size += len(text)
            if self.file is not None and self.size > LOG_MAX:
                try:
                    self.file.close()
                except OSError:
                    pass
                self._open()
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        return 2

    def writable(self) -> bool:
        return True


class Channel:
    """The desktop's channel: the stdout this process was started with, taken away from everybody else. What the app
    or a child of it prints to stdout goes to stderr from here on."""

    def __init__(self) -> None:
        self.fd = os.dup(1)
        os.set_inheritable(self.fd, False)
        os.dup2(2, 1)
        self.said = False
        self.lock = threading.Lock()

    def say(self, word: str, doc: dict) -> None:
        with self.lock:
            if self.said:
                return
            self.said = True
            try:
                os.write(self.fd, f"{word} {json.dumps(doc, ensure_ascii=False)}\n".encode())
            except OSError:
                pass


def note(text: str) -> None:
    print(f"[community] {text}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------------------------------------------------
# before the app: the folder, the lock, the ports
# ---------------------------------------------------------------------------------------------------------------------

def _why(e: OSError) -> str:
    return e.strerror or type(e).__name__


def open_files(least: int = 8192) -> None:
    """A Mac gives a program 256 open files at once. The engine and the app's databases need more: without them a fit ends with
    "unable to open database file". What the app starts gets the same limit."""
    if sys.platform != "darwin":
        return
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = least if hard == resource.RLIM_INFINITY else min(least, hard)
    if soft == resource.RLIM_INFINITY or soft >= want:
        return
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
    except (ValueError, OSError) as e:
        note(f"the limit of {soft} open files stays: {e}")


def check_home(home: pathlib.Path, work: pathlib.Path) -> None:
    """Both folders are there and can be written (the app itself goes on without them and fails later, elsewhere)."""
    for p in (home, work):
        try:
            p.mkdir(mode=0o700 if p == home else 0o755, parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=p) as f:
                f.write(b"x")
        except OSError as e:
            raise Failed("home", WORDS["home"].format(home=p, why=_why(e))) from None


def lock_home(home: pathlib.Path):
    """One Business Builder per folder. Our own lock is held from here to the end; the app's is only tried (the app
    takes it itself): it is held by an app that was started another way."""
    import fcntl
    words = WORDS["already_running"].format(home=home)
    try:
        mine = open(shared.base() / "host.lock", "a+")  # noqa: SIM115 - open as long as the process lives
        theirs = open(home / "app.lock", "a+")  # noqa: SIM115
    except OSError as e:
        raise Failed("home", WORDS["home"].format(home=home, why=_why(e))) from None
    try:
        fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(theirs, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise Failed("already_running", words) from None
    finally:
        theirs.close()
    return mine


def _free(port: int) -> int | None:
    """The port when it can be taken (0: any), else None."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return s.getsockname()[1]
    except (OSError, OverflowError):
        return None
    finally:
        s.close()


def choose_ports(asked: int) -> tuple[int, socket.socket]:
    """(the app's port, the gateway's listener). An open window, a bookmark and a running robot's settings all name the
    ports of the last start, so these are taken again while they are free."""
    from . import gateway
    try:
        last = shared.read_json("ports.json", {})
    except OSError:
        last = {}
    last = last if isinstance(last, dict) else {}

    def had(name: str) -> int:
        v = last.get(name)
        return v if isinstance(v, int) and 1024 <= v <= 65535 else 0
    if asked:
        port = _free(asked)
        if port is None:
            raise Failed("port", WORDS["port"].format(port=asked))
    else:
        port = _free(had("app")) or _free(0)
        if port is None:
            raise Failed("port", WORDS["port"].format(port="?"))
    listener = None
    for p in dict.fromkeys((had("gateway"), 0)):
        if p == port:
            continue
        try:
            listener = gateway.bind(p)
            break
        except OSError:
            continue
    if listener is None or listener.getsockname()[1] == port:
        raise Failed("port", WORDS["port"].format(port="?"))
    _keep_ports(port, listener)
    return port, listener


def _keep_ports(port: int, listener: socket.socket) -> None:
    now = {"app": port, "gateway": listener.getsockname()[1]}
    try:
        if shared.read_json("ports.json", {}) != now:
            shared.write_json("ports.json", now)
    except OSError as e:                              # (the next start then takes other ports: no reason to stop)
        note(f"the ports could not be kept: {_why(e)}")


# ---------------------------------------------------------------------------------------------------------------------
# stopping
# ---------------------------------------------------------------------------------------------------------------------

class Stop:
    """Every way to stop ends in one SIGTERM to this process, which the app and uvicorn already know how to take."""

    def __init__(self) -> None:
        self.asked = threading.Event()

    def install(self) -> None:
        """Our handlers count until uvicorn puts its own in place, and again after it is done (it then repeats the
        signal it took: here that is the sign of a clean end)."""
        def leave(_sig, _frame):
            self.asked.set()
            raise Stopped
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, leave)

    def request(self) -> None:
        self.asked.set()
        os.kill(os.getpid(), signal.SIGTERM)

    def watch_stdin(self) -> None:
        """The desktop holds the other end of our stdin. When it closes (also because it was killed) we stop."""
        fd = os.dup(0)
        os.set_inheritable(fd, False)
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)                              # (no child of ours may hold it, or read from it)
        os.close(null)

        def wait():
            try:
                while os.read(fd, 4096):
                    pass
            except OSError:
                pass
            note("the desktop app closed the connection: stopping")
            self.request()
        threading.Thread(target=wait, daemon=True, name="stdin-eof").start()

    def watch_time(self, end) -> None:
        """A stop that hangs is ended: `end()` after STOP_S."""
        def wait():
            from bizbuilder import codex_runner
            while not self.asked.is_set() and not codex_runner.SHUTTING_DOWN.is_set():
                time.sleep(0.2)
            self.asked.set()
            time.sleep(STOP_S)
            note("the stop took too long: ending now")
            end()
        threading.Thread(target=wait, daemon=True, name="stop-time").start()


def close_down() -> None:
    """After the app has stopped: nothing it started for a robot goes on (what a robot moved to a session of its own
    included), and the gateway ends last, because robots may still have written to it."""
    from . import browser_setup, gateway, isolation, share
    from .p34_local import service
    if threading.current_thread() is threading.main_thread():
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, signal.SIG_IGN)          # (a second one must not cut this short)
    browser_setup.stop()
    share.stop()
    service.stop()
    n = isolation.sweep(str(shared.home()))
    if n:
        note(f"ended {n} process(es) that robots had left running")
    gateway.stop()


# ---------------------------------------------------------------------------------------------------------------------
# asking the app over HTTP
# ---------------------------------------------------------------------------------------------------------------------

def _get(url: str, timeout: float = 5.0) -> tuple[int, str]:
    """A plain GET on this computer (never through a proxy)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def _wait_until_up(where: dict, nonce: str, stop: threading.Event) -> str | None:
    """The app's address once /health answers there, and it is this process that answers. `where`: {port}, which can
    still change (`_run_app`)."""
    while not stop.is_set():
        base = f"http://127.0.0.1:{where['port']}"
        try:
            if _get(f"{base}/health")[0] == 200 and json.loads(_get(f"{base}/community/alive")[1])["alive"] == nonce:
                return base
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.1)
    return None


def _smoke(base: str) -> dict:
    """What --smoke looks at, each on its own: {ok, checks: {name: true | why not}}."""
    look = {"/health": lambda t: json.loads(t)["ok"] is True,
            "/": lambda t: "community/web/community.js" in t,
            "/api/bootstrap": lambda t: json.loads(t)["capabilities"]["edition"] == "community",
            "/api/community/state": lambda t: json.loads(t)["version"] == VERSION,
            # (a source checkout may be without the page's additions, a bundle never)
            **({"/community/web/community.js": bool, "/community/web/community.css": bool} if env.runtime_root() else {})}
    checks: dict = {}
    for path, check in look.items():
        try:
            status, text = _get(base + path, timeout=30)
            checks[path] = f"status {status}" if status != 200 else check(text) or "not the answer expected"
        except Exception as e:  # noqa: BLE001 - the answer of this check
            checks[path] = f"{type(e).__name__}: {e}"[:300]
    from .p34_local import service
    checks["the model on this computer"] = service.check() or True
    return {"v": 1, "ok": all(v is True for v in checks.values()), "version": VERSION, "checks": checks}


# ---------------------------------------------------------------------------------------------------------------------
# the start
# ---------------------------------------------------------------------------------------------------------------------

# What a page's files are. Python asks the system, and on Windows any program can have written "text/plain" for .js there:
# then no browser runs the page's scripts, and it stays at "Loading".
TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
         ".json": "application/json", ".woff2": "font/woff2", ".wasm": "application/wasm"}


def _load(home: pathlib.Path, listener: socket.socket, nonce: str, smoke: bool = False) -> None:
    """The app is imported, changed at the seams, and given our routes. Nothing of the app runs yet."""
    from bizbuilder import heap
    for ext, kind in TYPES.items():
        mimetypes.add_type(kind, ext)
    heap.tune()                                       # (serve does this first: before threads, and before pyarrow)
    from . import isolation, seams, seeds
    try:
        seams.apply()
    except seams.SeamError as e:
        raise Failed("seam", str(e)) from None
    from bizbuilder import db
    try:
        db.init()
        if seeds.first_start():
            note("a new home: nothing is sent to HyperC until the member allows it")
    except Exception as e:  # noqa: BLE001 - a damaged or locked database, a full disk
        raise Failed("home", WORDS["database"].format(home=home, why=f"{type(e).__name__}: {e}")) from None
    n = isolation.sweep(str(home))
    if n:
        note(f"ended {n} process(es) that an earlier start had left running")
    got = isolation.probe()
    if got["bwrap"]:
        os.environ["HCB_UGS_BWRAP"] = got["bwrap"]    # the app's own jails take the one that works
    note(f"robots: {got['mode']}" + (f" ({got['detail']})" if got["detail"] else ""))
    from bizbuilder.app import app

    from . import datagw, gateway, routes, share, signin
    from .p34_local import service
    datagw.state()                                    # (both are asked in the background, for the first page)
    signin.offer()
    routes.install(app, nonce)
    gateway.start(listener)
    isolation.start_guard()
    if not smoke:
        service.start()
        share.start()


TAKEN = "cannot listen"                               # how the app's own refusal of a port begins


def _run_app(where: dict, more: list[str], choose: bool) -> None:
    """The app's own `serve`. It looks at its port before it starts anything. Another program can have taken it since we
    looked (loading the app takes seconds): with `choose`, when nobody asked for this very one, the next free one is
    taken."""
    from bizbuilder.__main__ import main as app_main
    for again in (choose, choose, False):
        sys.argv = ["bizbuilder", "serve", "--port", str(where["port"]), *more]
        try:
            return app_main()
        except SystemExit as e:
            port = _free(0) if again and str(e.code).startswith(TAKEN) else None
            if port is None:
                raise
        note(f"port {where['port']} was taken meanwhile: using {port}")
        where["port"] = port


def _app_failed(e: SystemExit, port: int, home: pathlib.Path) -> Failed | None:
    """What the app's own `serve` says when it gives up, in the contract's codes."""
    if e.code in (None, 0):
        return None
    said = str(e.code)
    if said.startswith("another Business Builder"):
        return Failed("already_running", WORDS["already_running"].format(home=home))
    if said.startswith(TAKEN) or _free(port) is None:                 # (taken between our look and the server's)
        return Failed("port", WORDS["port"].format(port=port))
    if isinstance(e.code, int):
        said = f"the server did not start (code {e.code})"
    return Failed("internal", WORDS["internal"].format(why=said, log=home / "logs" / "community.log"))


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="hcb_community", description="Business Builder, community edition")
    p.add_argument("--port", type=int, default=0, help="the app's port (default: the last one, else any free one)")
    p.add_argument("--home", help="the app's own folder (default ~/.hyperc-business)")
    p.add_argument("--work", help="the businesses' folder (default ~/hyperc-business/markets)")
    p.add_argument("--smoke", action="store_true", help="start on an empty folder, look whether it works, stop")
    p.add_argument("--version", action="version", version=VERSION)
    return p.parse_args(argv)


def serve(a: argparse.Namespace, channel: Channel, stop: Stop) -> dict:
    """Run until the stop. The answer of --smoke ({} otherwise)."""
    home, work = env.folders(a.home, a.work)
    check_home(home, work)
    shared.set_home(home)
    lock = lock_home(home)
    sys.stdout = sys.stderr = Log(sys.__stderr__, home / "logs" / "community.log")
    note(f"version {VERSION}, home {home}")
    port, listener = choose_ports(a.port)
    env.prepare(home, work, port=port, gateway_port=listener.getsockname()[1],
                secret=shared.gateway_secrets()["path"])
    nonce, where = secrets.token_urlsafe(16), {"port": port}
    _load(home, listener, nonce, a.smoke)

    def end():
        try:
            close_down()
        finally:
            os._exit(0)
    stop.watch_time(end)
    down, smoke = threading.Event(), {}

    def tell():
        base = _wait_until_up(where, nonce, down)
        if base is None:
            return
        if where["port"] != port:
            _keep_ports(where["port"], listener)
        if a.smoke:
            smoke.update(_smoke(base))
            channel.say("HCB_SMOKE", smoke)
            stop.request()
        else:
            channel.say("HCB_READY", {"v": 1, "port": where["port"], "url": f"{base}/", "pid": os.getpid(), "version": VERSION,
                                      "home": str(home)})
    threading.Thread(target=tell, daemon=True, name="ready").start()
    try:
        _run_app(where, ["--no-orchestrator"] if a.smoke else [], choose=not a.port)
        if not stop.asked.is_set():                   # (uvicorn returned without a signal: it could not start)
            raise Failed("internal", WORDS["internal"].format(why="the server ended by itself",
                                                              log=home / "logs" / "community.log"))
    except SystemExit as e:
        failed = _app_failed(e, where["port"], home)
        if failed:
            raise failed from None
    except Stopped:
        pass
    finally:
        down.set()
        close_down()
        lock.close()
    return smoke


def main(argv: list[str] | None = None) -> None:
    a = _arguments(argv)
    open_files()
    if a.smoke and not a.home:
        scratch = tempfile.mkdtemp(prefix="hcb-smoke-")
        a.home, a.work = os.path.join(scratch, "home"), a.work or os.path.join(scratch, "work")
    else:
        scratch = None
    channel, stop = Channel(), Stop()
    code, smoke = 0, {}
    try:
        stop.install()
        if os.environ.get("HCB_STOP_ON_STDIN_EOF") == "1":
            stop.watch_stdin()
        smoke = serve(a, channel, stop)
        note("stopped")
    except Stopped:
        note("stopped before it was up")
    except Failed as e:
        note(f"{e.code}: {e}")
        channel.say("HCB_FAILED", {"v": 1, "code": e.code, "message": str(e)})
        code = FAILED
    except BaseException as e:  # noqa: BLE001 - the desktop hears why, the log has the rest
        traceback.print_exc()
        said, up = f"{type(e).__name__}: {e}", channel.said      # (after READY it is a crash, not a failed start)
        log = (shared.home() if shared._home else pathlib.Path("?")) / "logs" / "community.log"
        channel.say("HCB_FAILED", {"v": 1, "code": "internal", "message": WORDS["internal"].format(why=said, log=log)})
        code = 1 if up else FAILED
    if a.smoke:
        code = 0 if smoke.get("ok") else 1
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    # (threads of the app that never end must not keep a stopped app alive)
    os._exit(code)
