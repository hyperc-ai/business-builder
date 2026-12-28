from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from . import config

ENGINES = ("shell", "chrome", "chromium", "cdp")
OWNED = ("chrome", "chromium")
AUTO_ORDER = ("chrome", "chromium", "shell")
DRIVERS = ("playwright", "patchright")
SWITCH_ENV = "HCB_BROWSER_ENGINES"
SWITCH_DEFAULT = "shell,chrome"
PROBE_ENV = "HCB_BROWSER_ENGINES_FILE"
PROBE_FILE = Path("/opt/hyperc-business/browser-engines.json")
XVFB_ENV = "HCB_XVFB"
CHROME_ENV = "HCB_CHROME"
CHROME_PATHS = ("/opt/google/chrome/chrome",)
CHROME_NAMES = ("google-chrome-stable", "google-chrome")
CDP_VAULT = "__bot_cdp_url"
PLAN_MIN_MB = 2900
SIZES = {"desktop": (1280, 900), "phone": (500, 900)}
XVFB_START_S = 10.0
STOP_WAIT_S = 3.0
FAIL_COOL_S = 600
PROBE_ALIVE_S = 6.0
CACHE_S = 30.0
PROFILE_FILES = ("engine.json", "Xauthority", "xvfb.log")
SINGLETONS = ("SingletonLock", "SingletonSocket", "SingletonCookie")
DROP_DEFAULT_ARGS = ("--enable-automation", "--no-sandbox", "--disable-popup-blocking", "--disable-component-update",
                     "--disable-default-apps", "--disable-extensions", "--disable-field-trial-config",
                     "--disable-background-networking", "--enable-unsafe-swiftshader")
CHROME_ARGS = ("--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check",
               "--password-store=basic", "--window-position=0,0")
PREFS = {
    "profile.exit_type": "Normal",
    "profile.exited_cleanly": True,
    "signin.allowed": False,
    "credentials_enable_service": False,
    "credentials_enable_autosignin": False,
    "profile.password_manager_enabled": False,
    "profile.default_content_setting_values.notifications": 2,
    "translate.enabled": False,
    "browser.has_seen_welcome_page": True,
}
SANDBOX_RE = re.compile(r"sandbox|zygote|setuid|user namespace|namespaces", re.I)
GATE_RE = re.compile(r"/signin/rejected(?:/|$)", re.I)
GATE_HOSTS = ("accounts.google.com",)


class EngineError(RuntimeError):
    """An engine that could not start (its words: never a CDP address, never the X cookie)."""


@dataclass
class Engine:
    """One started (or, for cdp, reached) engine of a browser id."""
    name: str
    bid: str
    profile: Path | None = None
    size: tuple[int, int] = SIZES["desktop"]
    owned: bool = True
    executable: str = ""
    channel: str = ""
    no_sandbox: bool = False
    display: str = ""
    xauth: str = ""
    xvfb: Any = None
    started: float = field(default_factory=time.time)
    ws_url: str = field(default="", repr=False)
    headers: dict = field(default_factory=dict, repr=False)


@dataclass
class Pick:
    name: str
    driver: str = "playwright"
    size: tuple[int, int] = SIZES["desktop"]
    code: str = ""
    note: str = ""
    wanted: str = "auto"


_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}
_failed: dict[str, tuple[float, str]] = {}
_live: dict[str, Engine] = {}



def _cached(key: str, fn, ttl: float = CACHE_S) -> Any:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    v = fn()
    with _lock:
        _cache[key] = (now, v)
    return v


def forget_cache() -> None:
    """Every cached look (binaries, the switch, the probe record) is taken again (tests; after an install)."""
    with _lock:
        _cache.clear()


def xvfb_binary() -> str:
    def find() -> str:
        env = os.environ.get(XVFB_ENV)
        if env:
            return env if os.access(env, os.X_OK) else ""
        return shutil.which("Xvfb") or ""
    return _cached("xvfb", find)


def chrome_binary() -> tuple[str, str]:
    def find() -> tuple[str, str]:
        env = os.environ.get(CHROME_ENV)
        if env:
            return (env, "") if os.access(env, os.X_OK) else ("", "")
        for p in CHROME_PATHS:
            if os.access(p, os.X_OK):
                return p, "chrome"
        for n in CHROME_NAMES:
            w = shutil.which(n)
            if w:
                return os.path.realpath(w), ""
        return "", ""
    return _cached("chrome", find)


def browsers_path() -> Path:
    """Where Playwright keeps its browsers (PLAYWRIGHT_BROWSERS_PATH, the unit sets it), else its default cache."""
    p = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if p and p != "0":
        return Path(p)
    return Path.home() / ".cache" / "ms-playwright"


def chromium_binary() -> str:
    def find() -> str:
        root = browsers_path()
        try:
            revs = sorted((d for d in root.iterdir() if re.fullmatch(r"chromium-\d+", d.name) and d.is_dir()),
                          key=lambda d: int(d.name.split("-")[1]), reverse=True)
        except OSError:
            return ""
        for d in revs:
            for sub in ("chrome-linux64", "chrome-linux"):
                exe = d / sub / "chrome"
                if os.access(exe, os.X_OK):
                    return str(exe)
        return ""
    return _cached("chromium", find)


def switch() -> set[str] | None:
    """The engines the install's switch offers (shell always), or None when no switch is set (every engine whose binary is here)."""
    raw = os.environ.get(SWITCH_ENV)
    if raw is None or not raw.strip():
        return None
    names = {s.strip().lower() for s in raw.split(",") if s.strip()}
    return {n for n in names if n in ENGINES} | {"shell"}


def probe_file() -> Path:
    return Path(os.environ.get(PROBE_ENV) or PROBE_FILE)


def probe_record() -> dict | None:
    """The install probe's record ({version, at, switch, engines: {name: {ok, sandbox, why, version}}}), or None."""
    def read() -> dict | None:
        try:
            d = json.loads(probe_file().read_text())
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return d if isinstance(d, dict) and isinstance(d.get("engines"), dict) else None
    return _cached("probe", read, 60.0)


def _probed(name: str) -> dict | None:
    rec = probe_record()
    e = (rec or {}).get("engines", {}).get(name)
    return e if isinstance(e, dict) else None


def executable(name: str) -> tuple[str, str]:
    """(path, channel) of an owned engine's browser."""
    if name == "chrome":
        return chrome_binary()
    if name == "chromium":
        return chromium_binary(), ""
    return "", ""


def available(name: str) -> tuple[str, str]:
    if name == "shell":
        return "", ""
    if name not in ENGINES:
        return "absent", f"no browser engine {name!r}"
    sw = switch()
    if sw is not None and name not in sw and name != "cdp":
        return "off", f"the {name} engine is switched off on this install ({SWITCH_ENV})"
    if name == "cdp":
        if not _cdp_url():
            return "cdp", "no external browser address is set (vault entry __bot_cdp_url)"
        with _lock:
            f = _failed.get(name)
        return ("failed", f[1]) if f and time.time() - f[0] < FAIL_COOL_S else ("", "")
    exe, _ch = executable(name)
    if not exe:
        return "absent", ("Google Chrome is not installed" if name == "chrome" else
                          "Playwright's full Chromium is not installed")
    if not xvfb_binary():
        return "absent", "Xvfb is not installed"
    p = _probed(name)
    if p is not None and not p.get("ok"):
        return "probe", f"the install's check found {name} cannot start here: {str(p.get('why') or '')[:200]}"
    with _lock:
        f = _failed.get(name)
    if f and time.time() - f[0] < FAIL_COOL_S:
        return "failed", f[1]
    return "", ""


def failed(name: str, why: str) -> None:
    """A launch of `name` failed: auto leaves it out for FAIL_COOL_S (the next try after that)."""
    with _lock:
        _failed[name] = (time.time(), str(why or "")[:300])


def plan_mb() -> int | None:
    """The plan's memory in MiB: the container's guarantee (host_info's memory.json baseline_mb), else this machine's RAM (MemTotal) — None when neither can be read."""
    try:
        from . import host_info
        hl = host_info.live()
        if hl and hl.get("baseline_mb"):
            return int(hl["baseline_mb"])
    except Exception:
        pass
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def memory_refusal(hold: str = "") -> tuple[str, str]:
    if hold:
        return "hold", hold
    mb = plan_mb()
    if mb is not None and mb < PLAN_MIN_MB:
        return "memory", f"the plan's memory ({mb} MB) is under the 3 GB the real Chrome needs"
    return "", ""



def _setting(key: str, default: str) -> str:
    try:
        from .bot import store
        v = store.setting(key)
    except Exception:
        v = None
    s = str(v if v is not None else default).strip().lower()
    return s or default


def wanted() -> str:
    """The member's choice, bot.browser_engine (anything unknown: auto)."""
    v = _setting("bot.browser_engine", "auto")
    return v if v in ENGINES or v == "auto" else "auto"


def driver() -> tuple[str, str]:
    v = _setting("bot.browser_driver", "playwright")
    if v != "patchright":
        return "playwright", ""
    import importlib.util
    if importlib.util.find_spec("patchright") is None:
        return "playwright", "patchright is not installed"
    return "playwright", ("patchright cannot share the browser worker's thread with Playwright (measured: two sync "
                          "APIs in one thread fail) — it needs the bot's own browser worker")


def size_for(mobile: bool) -> tuple[int, int]:
    return SIZES["phone" if mobile else "desktop"]


def pick(*, mobile: bool = False, hold: str = "", want: str | None = None, lang: str | None = None) -> Pick:
    """The engine the bot's next browser runs on."""
    w = want if want in ENGINES or want == "auto" else wanted()
    drv, _why = driver()
    size = size_for(mobile)
    chain = AUTO_ORDER if w == "auto" else (w, "shell")
    first: tuple[str, str] | None = None
    for name in chain:
        if name == "shell":
            break
        code, _words = available(name)
        if not code and name in OWNED:
            code, _words = memory_refusal(hold)
        if not code:
            return Pick(name, drv, size, wanted=w)
        if first is None and (w != "auto" or code in ("memory", "hold", "probe", "failed")):
            first = (name, code)
    if first is None:
        return Pick("shell", drv, size, wanted=w)
    name, code = first
    return Pick("shell", drv, size, code=code, wanted=w,
                note=note_words("shell_instead", lang, engine=label(name, lang), why=note_words(f"why_{code}", lang)))


def label(name: str, lang: str | None = None) -> str:
    return note_words(f"engine_{name}", lang) if name in ENGINES else name


def note_words(key: str, lang: str | None = None, **kw: Any) -> str:
    try:
        from .bot import words
        return words.t(words.ENGINE_WORDS, key, lang, **kw)
    except Exception:
        return key



def profile_dir(bid: str, name: str) -> Path:
    """HOME/browser/<bid>/<engine>: under the bid (attribution, forget, trim), apart from the shell's own profile."""
    return config.HOME / "browser" / str(bid) / name


def _set_path(d: dict, dotted: str, value: Any) -> None:
    cur = d
    parts = dotted.split(".")
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def seed_profile(profile: Path) -> dict:
    profile.mkdir(parents=True, exist_ok=True)
    os.chmod(profile, 0o700)
    (profile / "Default").mkdir(exist_ok=True)
    (profile / "home").mkdir(exist_ok=True)
    p = profile / "Default" / "Preferences"
    try:
        prefs = json.loads(p.read_text()) if p.exists() and not p.is_symlink() else {}
    except (OSError, ValueError, UnicodeDecodeError):
        prefs = {}
    if not isinstance(prefs, dict):
        prefs = {}
    for k, v in PREFS.items():
        _set_path(prefs, k, v)
    _write_private(p, json.dumps(prefs, separators=(",", ":")).encode())
    return prefs


def xauth_entry(cookie: bytes) -> bytes:
    """One Xauthority entry for MIT-MAGIC-COOKIE-1 with the FamilyWild address and no display number: it matches whichever display -displayfd picks, for the server (-auth) and the client (XAUTHORITY) alike."""
    def field_(b: bytes) -> bytes:
        return len(b).to_bytes(2, "big") + b
    return (0xFFFF).to_bytes(2, "big") + field_(b"") + field_(b"") + field_(b"MIT-MAGIC-COOKIE-1") + field_(cookie)


def write_xauth(path: Path) -> bytes:
    cookie = secrets.token_bytes(16)
    _write_private(path, xauth_entry(cookie))
    return cookie


def xvfb_argv(binary: str, fd: int, size: tuple[int, int], auth: str) -> list[str]:
    w, h = size
    return [binary, "-displayfd", str(int(fd)), "-screen", "0", f"{int(w)}x{int(h)}x24",
            "-nolisten", "tcp", "-nolisten", "local", "-auth", auth, "-noreset"]


def _proc_env() -> dict[str, str]:
    """What an X server or a probe gets of this process's environment: a PATH and a language, nothing else (the unit loads the gateway's api.env)."""
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": os.environ.get("LANG") or "C.UTF-8"}


def start_xvfb(size: tuple[int, int], auth: Path, log: Path | None = None,
               timeout: float = XVFB_START_S) -> tuple[subprocess.Popen, str]:
    """(Xvfb's process, ':N') once the server says it is ready (its display number on the -displayfd pipe), in a session of its own."""
    binary = xvfb_binary()
    if not binary:
        raise EngineError("Xvfb is not installed")
    r, w = os.pipe()
    logf = None
    try:
        if log is not None:
            fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            logf = os.fdopen(fd, "wb")
        proc = subprocess.Popen(xvfb_argv(binary, w, size, str(auth)), pass_fds=(w,), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=logf or subprocess.DEVNULL, start_new_session=True,
                                close_fds=True, env=_proc_env())
    except OSError as e:
        os.close(r)
        os.close(w)
        raise EngineError(f"Xvfb did not start: {e.strerror or e}") from None
    finally:
        if logf is not None:
            logf.close()
    os.close(w)
    buf = b""
    deadline = time.monotonic() + timeout
    try:
        while b"\n" not in buf:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select([r], [], [], min(left, 0.5))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(r, 64)
            if not chunk:
                break
            buf += chunk
    finally:
        os.close(r)
    num = buf.strip().decode("ascii", "replace")
    if not re.fullmatch(r"\d{1,5}", num):
        _end(proc)
        tail = ""
        if log is not None:
            try:
                tail = " ".join(log.read_text(errors="replace").split()[-30:])[:300]
            except OSError:
                pass
        raise EngineError(f"Xvfb did not start{': ' + tail if tail else ''}")
    return proc, f":{num}"


def _end(proc: Any, wait: float = STOP_WAIT_S) -> None:
    """A process (and its session) ended: SIGTERM, then SIGKILL after `wait`."""
    if proc is None or proc.poll() is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                proc.send_signal(sig)
            except (ProcessLookupError, OSError):
                return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue



def _cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def _line(pid: int) -> str:
    return " ".join(_cmdline(pid))


def _words_re(*words: str) -> re.Pattern:
    """Any of `words` as whole words of a _line: after its start or a space, before a space or its end — a --user-data-dir=<profile> is never <profile>-not-this-one's, nor <profile>/sub's."""
    return re.compile(r"(?:^|\s)(?:" + "|".join(re.escape(w) for w in words) + r")(?:\s|$)")


def _mine(pid: int) -> bool:
    try:
        return os.stat(f"/proc/{pid}").st_uid == os.getuid()
    except OSError:
        return False


def profile_pids(profile: Path) -> list[int]:
    on = _words_re(f"--user-data-dir={profile}", f"-auth {profile / 'Xauthority'}")
    out = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for n in names:
        if not n.isdigit() or int(n) == os.getpid():
            continue
        pid = int(n)
        if not _mine(pid):
            continue
        if on.search(_line(pid)):
            out.append(pid)
    return out


def _kill_pids(pids: list[int], wait: float = STOP_WAIT_S) -> int:
    alive = list(pids)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in alive:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        end = time.monotonic() + wait
        while alive and time.monotonic() < end:
            alive = [p for p in alive if Path(f"/proc/{p}").exists() and _state(p) != "Z"]
            if alive:
                time.sleep(0.05)
        if not alive:
            break
    return len(pids)


def _state(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return ""


def clear_stale_locks(profile: Path) -> list[str]:
    lock = profile / "SingletonLock"
    try:
        target = os.readlink(lock)
    except OSError:
        return []
    host, _, pid_s = target.rpartition("-")
    stale = host != socket.gethostname() or not pid_s.isdigit() or not Path(f"/proc/{pid_s}").exists() \
        or not _words_re(f"--user-data-dir={profile}").search(_line(int(pid_s)))
    if not stale:
        return []
    gone = []
    for n in SINGLETONS:
        try:
            os.unlink(profile / n)
            gone.append(n)
        except OSError:
            pass
    return gone


def sweep(bid: str = "bot") -> int:
    n = 0
    for name in OWNED:
        prof = profile_dir(bid, name)
        if not prof.is_dir() or prof.is_symlink():
            continue
        try:
            with _lock:
                mine = prof.as_posix() in _live
            if mine:
                continue
            n += _kill_pids(profile_pids(prof))
            clear_stale_locks(prof)
            for f in ("engine.json", "Xauthority"):
                try:
                    (prof / f).unlink()
                except OSError:
                    pass
        except Exception as e:
            print(f"[browser] {name} profile not swept: {type(e).__name__}", flush=True)
    return n



def _cdp_url() -> str:
    try:
        from . import vault
        return (vault.secret(CDP_VAULT) or "").strip()
    except Exception:
        return ""


CDP_PRIVATE = "the external browser's address is on this machine or a private network — refused"


def _cdp_pinned(url: str) -> tuple[str, dict]:
    from . import cloud_browser
    try:
        if cloud_browser.private_host(re.sub(r"^ws", "http", url, flags=re.I)):
            raise EngineError(CDP_PRIVATE)
        u = urlsplit(url)
        host, port = (u.hostname or "").strip("."), u.port or (443 if u.scheme.lower() == "wss" else 80)
    except EngineError:
        raise
    except Exception:
        raise EngineError("the external browser's address could not be checked — refused") from None
    if not host:
        raise EngineError("the external browser's address has no host")
    allow = (os.environ.get("HCB_CLOUD_BROWSER_PRIVATE") or "").lower() == "allow"
    try:
        ipaddress.ip_address(host)
        return url, {}
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        raise EngineError("the external browser's address does not resolve here — refused") from None
    ips: list[str] = []
    for info in infos:
        ip = str(info[4][0]).split("%")[0]
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            raise EngineError(CDP_PRIVATE) from None
        if not allow and (not a.is_global or a.is_multicast):
            raise EngineError(CDP_PRIVATE)
        ips.append(ip)
    if not ips:
        raise EngineError("the external browser's address does not resolve here — refused")
    if u.scheme.lower() != "ws":
        return url, {}
    user, _, hostport = u.netloc.rpartition("@")
    ip = next((i for i in ips if ":" not in i), ips[0])
    pinned = (f"[{ip}]" if ":" in ip else ip) + (f":{u.port}" if u.port else "")
    return urlunsplit((u.scheme, (user + "@" if user else "") + pinned, u.path, u.query, u.fragment)), \
        {"Host": hostport}


def secret_values() -> list[str]:
    with _lock:
        vals = [e.ws_url for e in _live.values() if e.ws_url]
    u = _cdp_url()
    if u:
        vals.append(u)
    return sorted({v for v in vals if len(v) >= 8}, key=len, reverse=True)


def redact(text: Any) -> str:
    s = "" if text is None else str(text)
    for v in secret_values():
        s = s.replace(v, "[external browser]")
    return s


def start(name: str, bid: str = "bot", *, size: tuple[int, int] | None = None) -> Engine:
    if name == "cdp":
        url = _cdp_url()
        if not url:
            raise EngineError("no external browser address is set (vault entry __bot_cdp_url)")
        if re.match(r"^https?://", url, re.I):
            raise EngineError("the external browser's address must be its ws(s):// DevTools address, not http(s)://")
        if not re.match(r"^wss?://", url, re.I):
            raise EngineError("the external browser's address is not a ws(s):// address")
        ws_url, headers = _cdp_pinned(url)
        e = Engine("cdp", bid, owned=False, ws_url=ws_url, headers=headers)
        with _lock:
            _live[f"cdp:{bid}"] = e
        return e
    if name not in OWNED:
        raise EngineError(f"no browser engine {name!r}")
    exe, channel = executable(name)
    if not exe:
        raise EngineError(available(name)[1] or f"{name} is not installed")
    prof = profile_dir(bid, name)
    with _lock:
        old = _live.pop(prof.as_posix(), None)
    if old is not None:
        stop(old, "replaced")
    prof.mkdir(parents=True, exist_ok=True)
    _kill_pids(profile_pids(prof))
    clear_stale_locks(prof)
    seed_profile(prof)
    auth = prof / "Xauthority"
    write_xauth(auth)
    probed = _probed(name) or {}
    no_sandbox = probed.get("ok") is True and probed.get("sandbox") is False
    if no_sandbox:
        print(f"[browser] {name}: the install's check found Chrome's sandbox cannot start here — running it with "
              "--no-sandbox", flush=True)
    sz = size or SIZES["desktop"]
    proc, display = start_xvfb(sz, auth, prof / "xvfb.log")
    e = Engine(name, bid, prof, sz, True, exe, channel, no_sandbox, display, str(auth), proc)
    try:
        _write_private(prof / "engine.json", json.dumps({
            "engine": name, "xvfb_pid": proc.pid, "display": display, "started": e.started,
            "host": socket.gethostname(), "app_pid": os.getpid()}).encode())
    except OSError as ex:
        print(f"[browser] {name}: engine.json not written: {ex.strerror}", flush=True)
    with _lock:
        _live[prof.as_posix()] = e
    return e


def engine_env(e: Engine) -> dict[str, str]:
    home = (e.profile or Path("/nonexistent")) / "home"
    env = {"DISPLAY": e.display, "XAUTHORITY": e.xauth, "HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin",
           "LANG": os.environ.get("LANG") or "C.UTF-8", "XDG_CONFIG_HOME": str(home / ".config"),
           "XDG_CACHE_HOME": str(home / ".cache"), "XDG_DATA_HOME": str(home / ".local" / "share")}
    if os.environ.get("TZ"):
        env["TZ"] = os.environ["TZ"]
    return env


def launch_kwargs(e: Engine) -> dict[str, Any]:
    w, h = e.size
    args = [*CHROME_ARGS, f"--window-size={int(w)},{int(h)}"]
    if e.no_sandbox:
        args.append("--no-sandbox")
    kw: dict[str, Any] = {"headless": False, "no_viewport": True, "chromium_sandbox": not e.no_sandbox,
                          "ignore_default_args": list(DROP_DEFAULT_ARGS), "args": args, "env": engine_env(e)}
    if e.channel:
        kw["channel"] = e.channel
    else:
        kw["executable_path"] = e.executable
    return kw


def stop(e: Engine | None, why: str = "closed") -> None:
    """The engine's processes ended — after the worker closed the browser (Chrome writes its profile on a graceful close; anything still running on the profile is ended here) — and its X cookie removed."""
    if e is None:
        return
    try:
        with _lock:
            if e.owned and e.profile is not None:
                if _live.get(e.profile.as_posix()) is e:
                    _live.pop(e.profile.as_posix(), None)
            else:
                _live.pop(f"cdp:{e.bid}", None)
        if not e.owned or e.profile is None:
            return
        left = [p for p in profile_pids(e.profile) if e.xvfb is None or p != e.xvfb.pid]
        if left:
            _kill_pids(left)
        _end(e.xvfb)
        for f in ("engine.json", "Xauthority"):
            try:
                (e.profile / f).unlink()
            except OSError:
                pass
    except Exception as ex:
        print(f"[browser] {e.name} not stopped cleanly ({why}): {type(ex).__name__}", flush=True)


def health(e: Engine | None) -> str:
    if e is None or not e.owned:
        return ""
    if e.xvfb is not None and e.xvfb.poll() is not None:
        return f"the browser's display (Xvfb) ended (exit {e.xvfb.returncode})"
    return ""


def kill_all(why: str = "shutdown") -> None:
    """Every engine this process started (the app stops and the worker did not answer)."""
    with _lock:
        live = list(_live.values())
    for e in live:
        stop(e, why)


def gate_refused(url: str | None) -> bool:
    if not url:
        return False
    try:
        u = urlsplit(str(url))
        host = (u.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if host not in GATE_HOSTS:
        return False
    if GATE_RE.search(u.path or ""):
        return True
    if "oauth" not in (u.path or "").lower():
        return False
    q = parse_qs(u.query)
    if any(v.strip().lower() == "disallowed_useragent" for v in q.get("error", [])):
        return True
    import base64
    for v in q.get("authError", []):
        try:
            if b"disallowed_useragent" in base64.urlsafe_b64decode(v + "=" * (-len(v) % 4)):
                return True
        except (ValueError, TypeError):
            continue
    return False


def record_gate(engine: str, url: str) -> dict:
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(str(url)).hostname or "")[:120]
    except ValueError:
        host = ""
    rec = {"engine": engine, "at": time.time(), "host": host}
    try:
        from . import db
        db.set_setting("bot.browser_gate", rec)
    except Exception as e:
        print(f"[browser] gate refusal not recorded: {type(e).__name__}", flush=True)
    return rec



def _try_browser(exe: str, display: str, auth: str, profile: Path, no_sandbox: bool,
                 alive_s: float = PROBE_ALIVE_S) -> tuple[bool, str]:
    e = Engine("probe", "probe", profile, SIZES["desktop"], True, exe, "", no_sandbox, display, auth)
    argv = [exe, f"--user-data-dir={profile}", *CHROME_ARGS, f"--window-size={SIZES['desktop'][0]},"
            f"{SIZES['desktop'][1]}", *(["--no-sandbox"] if no_sandbox else []), "about:blank"]
    log = profile / "probe.log"
    with open(log, "wb") as fh:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True,
                                env=engine_env(e))
    try:
        proc.wait(timeout=alive_s)
    except subprocess.TimeoutExpired:
        _end(proc)
        _kill_pids(profile_pids(profile))
        return True, ""
    tail = " ".join(log.read_text(errors="replace").split()[-40:])[-300:]
    return False, f"exit {proc.returncode}: {tail}" if tail else f"exit {proc.returncode}"


def _version(exe: str) -> str:
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20, env=_proc_env())
        return " ".join(r.stdout.split())[:80]
    except (OSError, subprocess.TimeoutExpired):
        return ""


def probe(engines: list[str] | None = None, alive_s: float = PROBE_ALIVE_S) -> dict:
    import tempfile
    asked = [n for n in (engines or list(OWNED)) if n in OWNED]
    out: dict[str, Any] = {"version": 1, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "switch": ",".join(engines or []), "engines": {"shell": {"ok": True}}}
    for name in asked:
        exe, _ch = executable(name)
        if not exe:
            out["engines"][name] = {"ok": False, "why": "not installed"}
            continue
        rec: dict[str, Any] = {"ok": False, "sandbox": None, "why": "", "version": _version(exe)}
        tmp = Path(tempfile.mkdtemp(prefix="hcb-engine-probe-"))
        proc = None
        try:
            os.chmod(tmp, 0o700)
            auth = tmp / "Xauthority"
            write_xauth(auth)
            proc, display = start_xvfb(SIZES["desktop"], auth, tmp / "xvfb.log")
            prof = tmp / "profile"
            seed_profile(prof)
            ok, why = _try_browser(exe, display, str(auth), prof, False, alive_s)
            if ok:
                rec.update(ok=True, sandbox=True)
            elif SANDBOX_RE.search(why):
                ok2, why2 = _try_browser(exe, display, str(auth), prof, True, alive_s)
                rec.update(ok=ok2, sandbox=False, why=why if ok2 else why2)
            else:
                rec["why"] = why
        except EngineError as e:
            rec["why"] = str(e)
        except Exception as e:
            rec["why"] = f"{type(e).__name__}: {e}"[:300]
        finally:
            _end(proc)
            shutil.rmtree(tmp, ignore_errors=True)
        out["engines"][name] = rec
    return out


def _main(argv: list[str]) -> int:
    """python -m bizbuilder.browser_engines probe [--engines shell,chrome] — the probe's record on stdout (JSON), one line per engine on stderr."""
    if not argv or argv[0] != "probe":
        print("usage: python -m bizbuilder.browser_engines probe [--engines shell,chrome,chromium]", file=sys.stderr)
        return 2
    names = None
    if "--engines" in argv:
        i = argv.index("--engines")
        if i + 1 >= len(argv) or not re.fullmatch(r"[a-z,]{1,64}", argv[i + 1]):
            print("--engines takes a list like shell,chrome", file=sys.stderr)
            return 2
        names = [n for n in argv[i + 1].split(",") if n]
    rec = probe(names)
    for name, r in rec["engines"].items():
        if name == "shell":
            continue
        if r.get("ok"):
            how = "its own sandbox" if r.get("sandbox") else "WITHOUT its sandbox (--no-sandbox)"
            print(f"browser engine {name}: starts ({how}) {r.get('version') or ''}".rstrip(), file=sys.stderr)
        else:
            print(f"browser engine {name}: does NOT start — {r.get('why') or '?'}", file=sys.stderr)
    print(json.dumps(rec))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
