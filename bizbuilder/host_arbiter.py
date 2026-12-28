from __future__ import annotations

import json
import os
import random
import socket
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import memarb_protocol as proto

SOCK = proto.CONTAINER_SOCKET
CONNECT_S = proto.CONNECT_TIMEOUT_S
REQUEST_S = proto.REPLY_TIMEOUT_S
REPORT_S = proto.REPORT_REPLY_TIMEOUT_S
RECONNECT_MIN_S, RECONNECT_MAX_S = proto.RECONNECT_MIN_S, proto.RECONNECT_MAX_S
RECONNECT_HELD_S = 5.0
LOG_EVERY_S = 3600.0
SILENT_S = proto.SILENT_DROP_S
TICK_S = 1.0
RENEW_EVERY_S = proto.RENEW_EVERY_S
STALLED_AFTER = 3
UNRELEASED_KEEP = 64
SEEN_EVERY_S = 10.0
ROOM_FRESH_S = 15.0
MIB = 1024 * 1024
MODES = proto.MODES
MAX_LINE = proto.MAX_HOST_LINE_BYTES
VERSION = proto.PROTOCOL_VERSION
KINDS = proto.KINDS
OUTCOMES = proto.OUTCOMES
STARTED_AT = time.time()
INSTANCE = f"{STARTED_AT:.2f}:{os.getpid()}"

HANDLERS: dict[str, Callable[..., Any]] = {}


def switch() -> str:
    """HCB_HOST_ARBITER: auto (default — follow the host's mode) | off (never ask the host: the tests, a rollback)."""
    v = os.environ.get("HCB_HOST_ARBITER", "auto").strip().lower()
    return "off" if v in ("off", "0", "false", "no") else "auto"


def sock_path() -> str:
    return os.environ.get("HCB_HOST_ARBITER_SOCK") or SOCK


@dataclass
class Grant:
    """The host lends `mb` MiB above the guarantee (`lease`, renewed every renew_every_s)."""
    lease: str
    mb: int
    ttl_s: float
    would: dict | None = None
    epoch: int | None = None


@dataclass
class Deny:
    """Not now (enforce): `why` in the host's words (it never names another member), ask again after `retry_after_s` (its binary exponential backoff with full jitter, tier-scaled) — or at a `room` event."""
    reason: str
    why: str
    retry_after_s: float
    attempt: int
    tries_left: int | None = None
    waiting_ahead: int | None = None
    room_mb: int | None = None
    wait_reason: str | None = None

    @property
    def final(self) -> bool:
        return self.reason == "too_big" or (self.tries_left is not None and self.tries_left <= 0)


def _num(v: Any, default: float | None = None) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _int(v: Any, default: int | None = None) -> int | None:
    f = _num(v)
    return int(f) if f is not None else default


class Client:

    def __init__(self, path: str | None = None, *, handlers: dict | None = None):
        self.path = path or sock_path()
        self.handlers = HANDLERS if handlers is None else handlers
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._pending: dict[int, list] = {}
        self._next = 0
        self.hello: dict | None = None
        self.mode = "off"
        self.enforced = False
        self.admission_required = False
        self.room_mb: int | None = None
        self.room_at: float | None = None
        self._room_asked = 0.0
        self._room_lock = threading.Lock()
        self.epoch: int | None = None
        self.leases: dict[str, dict] = {}
        self._unreleased: list[dict] = []
        self._down_until = 0.0
        self._backoff = RECONNECT_MIN_S
        self._misses = 0
        self._heard = 0.0
        self._renewed = 0.0
        self._stop = threading.Event()
        self._keeper: threading.Thread | None = None
        self._logged: dict[str, float] = {}
        self.refused: str | None = None
        self.last_problem: str | None = None
        self.connected_at: float | None = None
        self.down_since: float | None = time.time()
        self.retired = False

    @property
    def connected(self) -> bool:
        return self._sock is not None and self.hello is not None

    def active(self) -> bool:
        return self.connected and self.mode in ("report", "enforce")

    def enforcing(self) -> bool:
        return self.connected and self.mode == "enforce" and self.enforced

    def policy(self) -> dict:
        return dict((self.hello or {}).get("policy") or {})

    def interactive_limit(self) -> int:
        """The host's opt-in interactive allowance, MiB; absent/old hosts use the ordinary queue."""
        return max(0, _int((self.hello or {}).get("interactive_max_mb"), 0) or 0) if self.enforcing() else 0

    def renew_every(self) -> float:
        return max(2.0, _num(self.policy().get("renew_every_s"), RENEW_EVERY_S) or RENEW_EVERY_S)

    def oom(self) -> dict | None:
        o = (self.hello or {}).get("oom")
        return dict(o) if isinstance(o, dict) else None

    def snapshot(self) -> dict:
        """What the views say about the host (ram.host_view): never anything the host did not send this container."""
        h = self.hello or {}
        return {"connected": self.connected, "mode": self.mode if self.connected else "off",
                "enforced": self.enforcing(), "class": h.get("class"), "baseline_mb": _int(h.get("baseline_mb")),
                "ceiling_mb": _int(h.get("ceiling_mb")), "max_lease_mb": _int(h.get("max_lease_mb")),
                "interactive_max_mb": self.interactive_limit(), "interactive_slots": _int(h.get("interactive_slots"), 0),
                "guarantee": h.get("guarantee") if isinstance(h.get("guarantee"), dict) else None,
                "policy": self.policy(), "oom": self.oom(), "room_mb": self.room_mb, "epoch": self.epoch,
                "leases": len(self.leases), "leased_mb": sum(int(x.get("mb") or 0) for x in self.leases.values()),
                "refused": self.refused, "problem": self.last_problem, "down_since": self.down_since,
                "connected_at": self.connected_at}

    def start(self) -> None:
        with self._lock:
            if self._keeper is not None and self._keeper.is_alive():
                return
            self._stop.clear()
            self._keeper = threading.Thread(target=self._keep, daemon=True, name="host-arbiter")
            self._keeper.start()

    def _keep(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:
                self._log("keeper", f"the shared-host memory client failed: {type(e).__name__}: {e}")
            self._stop.wait(TICK_S)

    def tick(self, now: float | None = None) -> None:
        """One beat: connect when due, renew when due, drop a silent connection (the keeper; the tests call it)."""
        now = now or time.time()
        if not self.connected:
            if not os.path.exists(self.path):
                if self.holds(now):
                    return
                self.retired = True
                self._stop.set()
                return
            if not self.refused and now >= self._down_until:
                self.connect()
            return
        if now - self._heard > SILENT_S:
            self._drop(self._sock, "the shared host's memory arbiter went silent")
        elif now - self._renewed >= self.renew_every():
            self._renewed = now
            self.renew_all()

    def connect(self) -> bool:
        """Connect and say hello (subscribed)."""
        if self.refused or self._stop.is_set():
            return False
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(CONNECT_S)
        try:
            s.connect(self.path)
        except FileNotFoundError:
            s.close()
            self._down(None)
            return False
        except OSError as e:
            s.close()
            self.last_problem = f"cannot reach the shared host's memory arbiter: {e.strerror or type(e).__name__}"
            self._down(self.last_problem)
            return False
        s.settimeout(REQUEST_S)
        with self._lock:
            old, self._sock, self.hello = self._sock, s, None
            self._heard = time.time()
        if old is not None:
            _close(old)
        threading.Thread(target=self._read, args=(s,), daemon=True, name="host-arbiter-read").start()
        rep = self._request({"op": "hello", "v": VERSION, "client": _client_name(), "instance": INSTANCE,
                             "subscribe": True}, REQUEST_S, hello=True)
        if not rep or rep.get("ok") is not True:
            if rep and rep.get("error") == "version":
                self.refused = "version"
                self._log("version", "the shared host's memory arbiter speaks another protocol version: heavy work "
                                     "above the plan runs without asking it until the app is updated")
            why = ("the shared host's memory arbiter did not answer hello" if not rep else
                   f"the shared host's memory arbiter refused hello ({rep.get('error')})")
            self._drop(s, why)
            self.last_problem = why
            wait = _num((rep or {}).get("retry_after_s"))
            if wait:
                self._down_until = max(self._down_until, time.time() + min(wait, RECONNECT_MAX_S))
            return False
        with self._lock:
            if self._sock is not s:
                return False
            self.hello = rep
            self.mode = rep.get("mode") if rep.get("mode") in MODES else "off"
            self.enforced = rep.get("enforced") is True
            self.admission_required = self.mode == "enforce" and self.enforced
            self.epoch = _int(rep.get("epoch"))
            self._backoff, self._misses = RECONNECT_MIN_S, 0
            self.connected_at, self.down_since, self.last_problem = time.time(), None, None
            pending, self._unreleased = self._unreleased, []
            self._renewed = 0.0
        for r in pending:
            self._send({"op": "release", **r})
        self._fire("mode", self.mode, self.enforced)
        return True

    def close(self, *, release: bool = True) -> None:
        """Close the socket; only legacy leases can be released without proof that the worker is gone."""
        if release:
            for lease, info in list(self.leases.items()):
                if info.get("scope") != "operation":
                    self.release(lease, 0, "stopped")
        self._stop.set()
        s = self._sock
        with self._lock:
            self._sock, self.hello, self.mode = None, None, "off"
        if s is not None:
            _close(s)

    def _read(self, s: socket.socket) -> None:
        buf = b""
        why = "the shared host's memory arbiter closed the connection"
        too_long = "the shared host's memory arbiter sent a line over the protocol's limit"
        while not self._stop.is_set() and self._sock is s:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            lines = buf.split(b"\n")
            buf = lines.pop()
            if any(len(x) > MAX_LINE for x in lines) or len(buf) > MAX_LINE:
                why = too_long
                break
            for line in lines:
                self._heard = time.time()
                if line.strip():
                    self._dispatch(line)
        self._drop(s, why)

    def _dispatch(self, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if "ev" in msg:
            if not proto.validate(msg):
                self._event(msg)
            return
        rid = msg.get("id")
        if rid is None and msg.get("ok") is False:
            with self._lock:
                hellos = [x for x in self._pending.values() if x[2] == "hello"]
            for x in hellos:
                x[1] = msg if not proto.validate(msg) else None
                x[0].set()
            return
        with self._lock:
            slot = self._pending.get(rid) if isinstance(rid, (int, str)) and not isinstance(rid, bool) else None
        if slot is not None:
            valid = not proto.validate(msg, reply_to=slot[2])
            if valid:
                self._heard_room(_int(msg.get("room_mb")))
            slot[1] = msg if valid else None
            slot[0].set()

    def _event(self, msg: dict) -> None:
        ev = msg.get("ev")
        if ev == "ping":
            self._send({"op": "pong"}, with_id=False)
        elif ev == "mode":
            if msg.get("mode") in MODES:
                self.mode = msg["mode"]
                self.enforced = msg.get("enforced") is True
                self.admission_required = self.mode == "enforce" and self.enforced
                self._fire("mode", self.mode, self.enforced)
        elif ev == "room":
            self._heard_room(_int(msg.get("room_mb")))
            self.epoch = _int(msg.get("epoch"), self.epoch)
            self._fire("room", self.room_mb, self.epoch)
        elif ev == "yield":
            lease = msg.get("lease") if isinstance(msg.get("lease"), str) else None
            self._fire("yield", lease, _int(msg.get("mb"), 0), _num(msg.get("deadline_s"), 30.0),
                       str(msg.get("reason") or ""), str(msg.get("why") or ""), msg.get("final") is True,
                       _num(msg.get("kill_in_s")))

    def _fire(self, name: str, *args) -> None:
        """An event to ram.py — on its own short thread: the reader never waits for ram (which may take its lock)."""
        fn = self.handlers.get(name)
        if fn is None:
            return

        def go():
            try:
                fn(*args)
            except Exception as e:
                self._log(f"handler-{name}", f"handling the shared host's {name} event failed: {type(e).__name__}: {e}")
        threading.Thread(target=go, daemon=True, name=f"host-arbiter-{name}").start()

    def _line(self, obj: dict, rid: int | None) -> bytes | None:
        """The request as the pinned protocol writes it (memarb_protocol.encode: validated, canonical); None — and one line logged — when this app would send something invalid (a bug: never sent)."""
        op = obj["op"]
        fields = {k: v for k, v in obj.items() if k != "op"}
        try:
            msg = proto.REQUESTS[op](**fields) if op == "pong" else proto.REQUESTS[op](id=rid, **fields)
            return proto.encode(msg)
        except (ValueError, TypeError, KeyError) as e:
            self._log(f"invalid-{op}", f"the app built an invalid {op} for the shared host's arbiter (not sent): {e}")
            return None

    def _send(self, obj: dict, *, with_id: bool = True) -> int | None:
        s = self._sock
        if s is None:
            return None
        rid = None
        if with_id:
            with self._lock:
                self._next += 1
                rid = self._next
        data = self._line(obj, rid)
        if data is None:
            return None
        try:
            with self._send_lock:
                s.sendall(data)
        except OSError:
            self._drop(s, "the shared host's memory arbiter closed the connection")
            return None
        return rid if with_id else 0

    def _request(self, obj: dict, timeout: float, *, hello: bool = False, count_miss: bool = True) -> dict | None:
        """Send and wait for the reply (at most `timeout`); None — unavailable — on any problem."""
        if self._sock is None or (not hello and self.hello is None):
            return None
        slot = [threading.Event(), None, obj["op"]]
        with self._lock:
            self._next += 1
            rid = self._next
            self._pending[rid] = slot
        try:
            s = self._sock
            data = self._line(obj, rid) if s is not None else None
            if s is None or data is None:
                return None
            try:
                with self._send_lock:
                    s.sendall(data)
            except OSError:
                self._drop(s, "the shared host's memory arbiter closed the connection")
                return None
            if not slot[0].wait(timeout):
                if not count_miss:
                    return None
                self._misses += 1
                if self._misses >= STALLED_AFTER:
                    self._drop(s, f"the shared host's memory arbiter did not answer {self._misses} requests in time")
                return None
            self._misses = 0
            return slot[1] if isinstance(slot[1], dict) else None
        finally:
            with self._lock:
                self._pending.pop(rid, None)

    def _drop(self, s: socket.socket | None, why: str | None) -> None:
        with self._lock:
            if s is None or self._sock is not s:
                return
            self._sock, self.hello, self.mode, self.enforced = None, None, "off", False
            if why:
                self.last_problem = why
            for slot in self._pending.values():
                slot[0].set()
        _close(s)
        self._down(why)
        self._fire("mode", "off", False)

    def _down(self, why: str | None) -> None:
        now = time.time()
        self.down_since = self.down_since or now
        most = RECONNECT_HELD_S if self.holds(now) else RECONNECT_MAX_S
        self._down_until = max(self._down_until, now + random.uniform(0.5, 1.0) * min(most, self._backoff))
        self._backoff = min(RECONNECT_MAX_S, self._backoff * 2)
        if why:
            self._log("down", why + (" — new heavy work waits until it answers again" if self.admission_required else
                                     " — heavy work above the plan runs as before, without asking the host"))

    def _log(self, key: str, text: str) -> None:
        now = time.time()
        if now - self._logged.get(key, 0.0) < LOG_EVERY_S:
            return
        self._logged[key] = now
        try:
            from . import events
            events.emit("system", f"memory: {text}")
        except Exception:
            pass

    def acquire(self, *, mb: int, min_mb: int, duration_s: float, kind: str, name: str, started_at: float,
                attempt: int = 0, yieldable: bool = True, scope: str = "burst",
                heavy: bool = False, worker: str | None = None, lane: str | None = None) -> Grant | Deny | None:
        """Ask for burst excess or a whole-operation budget (`min_mb`: a smaller grant may fit — the host lends what is idle, up to `mb`)."""
        if not self.active():
            return None
        rep = self._request({"op": "acquire", "mb": max(1, int(mb)), "min_mb": max(1, min(int(min_mb), int(mb))),
                             "duration_s": round(min(max(1.0, float(duration_s)), proto.DURATION_MAX_S), 1),
                             "kind": kind if kind in KINDS else "other", "name": _name(name),
                             "started_at": round(max(0.0, float(started_at)), 2), "attempt": max(0, int(attempt)),
                             "yieldable": bool(yieldable),
                             **({"scope": "operation", "heavy": bool(heavy)} if scope == "operation" else {}),
                             **({"lane": "interactive"} if lane == "interactive" and self.interactive_limit() else {}),
                             **({"worker": worker} if _worker_ok(worker) else {})},
                            REQUEST_S if self.enforcing() else REPORT_S)
        return self._answer(rep)

    def _answer(self, rep: dict | None) -> Grant | Deny | None:
        if not rep or rep.get("ok") is not True:
            return None
        if _int(rep.get("epoch")) is not None:
            self.epoch = _int(rep.get("epoch"))
        if rep.get("granted") is True and isinstance(rep.get("lease"), str) and _int(rep.get("mb")) is not None:
            would = rep.get("would") if isinstance(rep.get("would"), dict) else None
            return Grant(lease=rep["lease"], mb=int(rep["mb"]), ttl_s=_num(rep.get("ttl_s"), 60.0) or 60.0,
                         would=would, epoch=_int(rep.get("epoch")))
        if rep.get("granted") is False:
            return Deny(reason=str(rep.get("reason") or "no_room"), why=str(rep.get("why") or ""),
                        retry_after_s=max(0.0, _num(rep.get("retry_after_s"), 10.0) or 0.0),
                        attempt=_int(rep.get("attempt"), 0) or 0, tries_left=_int(rep.get("tries_left")),
                        waiting_ahead=_int(rep.get("waiting_ahead")), room_mb=_int(rep.get("room_mb")),
                        wait_reason=rep.get("wait_reason"))
        return None

    def track(self, lease: str, op_id: str, *, kind: str, name: str, mb: int, min_mb: int, duration_s: float,
              started_at: float, yieldable: bool, scope: str = "burst", heavy: bool = False,
              ttl_s: float = 60.0, worker: str | None = None, lane: str | None = None) -> None:
        """A lease ram.py now holds for operation `op_id`: renewed until released (each renew names its worker)."""
        with self._lock:
            self.leases[lease] = {"op": op_id, "kind": kind, "name": name, "mb": int(mb), "min_mb": int(min_mb),
                                  "duration_s": duration_s, "started_at": started_at, "yieldable": yieldable,
                                  "scope": scope, "heavy": heavy, "lane": lane, "relet": 0, "at": time.time(),
                                  "valid_until": time.time() + max(0, ttl_s),
                                  "worker": worker if _worker_ok(worker) else None}

    def valid_until(self, lease: str) -> float:
        """Until when the host counts it (0: not held)."""
        with self._lock:
            x = self.leases.get(lease) or next((x for x in self.leases.values() if x.get("was") == lease), None) or {}
            return float(x.get("valid_until") or 0)

    def holds(self, now: float | None = None) -> bool:
        """It holds a lease the host still counts."""
        now = time.time() if now is None else now
        with self._lock:
            return any(float(x.get("valid_until") or 0) > now for x in self.leases.values())

    def release(self, lease: str, peak_mb: int, outcome: str) -> None:
        """Always, whatever the outcome: the room returns at once."""
        with self._lock:
            self.leases.pop(lease, None)
        body = {"lease": lease, "peak_mb": max(0, int(peak_mb)), "outcome": outcome if outcome in OUTCOMES else
                "stopped"}
        if self._send({"op": "release", **body}) is None:
            with self._lock:
                self._unreleased = (self._unreleased + [body])[-UNRELEASED_KEEP:]

    def cancel(self, kind: str, name: str) -> None:
        """A waiter gave up (statistics only, on the host)."""
        if self.connected:
            self._send({"op": "cancel", "kind": kind if kind in KINDS else "other", "name": _name(name)})

    def status(self, *, count_miss: bool = True) -> dict | None:
        """This container's own view on the host (mode, class, room, its leases and waiters); the room it says is kept (_dispatch)."""
        rep = self._request({"op": "status"}, REQUEST_S, count_miss=count_miss)
        return rep if rep and rep.get("ok") is True else None

    def _heard_room(self, room_mb: int | None) -> None:
        if room_mb is not None:
            self.room_mb = room_mb
            self.room_at = time.time()

    def fresh_room(self, max_age_s: float = ROOM_FRESH_S, now: float | None = None) -> int | None:
        now = time.time() if now is None else float(now)
        at = self.room_at
        if self.room_mb is not None and at is not None and abs(now - at) < max_age_s:
            return self.room_mb
        if not self.connected or not self._room_lock.acquire(blocking=False):
            return self.room_mb
        try:
            if abs(now - self._room_asked) >= max_age_s:
                self._room_asked = now
                self.status(count_miss=False)
        finally:
            self._room_lock.release()
        return self.room_mb

    def renew_all(self) -> None:
        """Renew with current usage without shrinking the authorized worker cap."""
        for lease, info in list(self.leases.items()):
            using = None
            fn = self.handlers.get("using")
            if fn is not None:
                try:
                    using = fn(info["op"])
                except Exception:
                    using = None
            if using is None and lease not in self.leases:
                continue
            rep = self._request({"op": "renew", "lease": lease, "using_mb": max(0, int(using or 0)),
                                 **({"worker": info["worker"]} if info.get("worker") else {})}, REQUEST_S)
            if rep is None:
                continue
            if rep.get("ok") is False and rep.get("error") == "unknown_lease":
                self._relet(lease, info)
            elif rep.get("ok") is True:
                with self._lock:
                    if lease in self.leases:
                        self.leases[lease]["valid_until"] = time.time() + max(0, _num(rep.get("ttl_s"), 0) or 0)
                if isinstance(rep.get("yield"), dict):
                    y = rep["yield"]
                    self._fire("yield", lease, _int(y.get("mb"), 0), _num(y.get("deadline_s"), 30.0),
                               str(y.get("reason") or ""), str(y.get("why") or ""), y.get("final") is True,
                               _num(y.get("kill_in_s")))

    def _relet(self, lease: str, info: dict) -> None:
        with self._lock:
            held = self.leases.get(lease)
            if held is None or held.get("asking"):
                return
            held["asking"] = True
        got = None
        if not info.get("relet"):
            got = self.acquire(mb=info["mb"],
                               min_mb=info["mb"] if info.get("scope") == "operation" else info["min_mb"],
                               duration_s=info["duration_s"],
                               kind=info["kind"], name=info["name"], started_at=info["started_at"], attempt=0,
                               yieldable=info["yieldable"], scope=info.get("scope", "burst"),
                               heavy=info.get("heavy", False), worker=info.get("worker"), lane=info.get("lane"))
        with self._lock:
            self.leases.pop(lease, None)
            if isinstance(got, Grant):
                self.leases[got.lease] = {**info, "mb": got.mb, "relet": int(info.get("relet") or 0) + 1,
                                          "valid_until": time.time() + got.ttl_s, "was": lease, "asking": False}
        if isinstance(got, Grant):
            self._fire("relet", info["op"], lease, got.lease, got.mb)
        else:
            self._fire("lost", info["op"], lease)


def _worker_ok(worker: Any) -> bool:
    """A worker path the protocol takes (the host refuses the whole line otherwise)."""
    return isinstance(worker, str) and len(worker) <= proto.WORKER_MAX_LEN and bool(proto._WORKER.match(worker))


def _name(name: Any) -> str:
    text = "".join(ch for ch in str(name or "") if ch.isprintable())[:proto.NAME_MAX_LEN]
    return text or "_"


def _close(s: socket.socket) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        s.close()
    except OSError:
        pass


def _client_name() -> str:
    try:
        from . import config
        return f"bizbuilder/{config.VERSION}"[:64]
    except Exception:
        return "bizbuilder"



_client: Client | None = None
_client_lock = threading.Lock()
_seen: dict[str, Any] = {"at": 0.0, "host": False}


def _on_host() -> bool:
    """The host's arbiter socket exists (one stat, at most every SEEN_EVERY_S)."""
    now = time.monotonic()
    if now - _seen["at"] >= SEEN_EVERY_S:
        _seen.update(at=now, host=os.path.exists(sock_path()))
    return bool(_seen["host"])


def client() -> Client | None:
    """The app's client, started (its keeper connects at once) at the first call once the host's socket exists; None with HCB_HOST_ARBITER=off, or while there is no socket."""
    global _client
    if switch() == "off":
        return None
    c = _client
    if c is not None and not c.retired:
        return c
    if not _on_host():
        return None
    with _client_lock:
        if _client is None or _client.retired:
            required = bool(_client is not None and _client.admission_required)
            _client = Client()
            _client.admission_required = required
            _client.start()
        return _client


def admission_required() -> bool:
    """Remember enforcement through socket retirement and replacement until an explicit host mode clears it."""
    return bool(switch() != "off" and _client is not None and _client.admission_required)


def current() -> Client | None:
    """The client when one was started and still runs (views, the OOM score: never starts one)."""
    c = _client
    return c if switch() != "off" and c is not None and not c.retired else None


def shutdown() -> None:
    """Stop the client; active operation reservations remain protected by the host until workers are gone."""
    global _client
    with _client_lock:
        c, _client = _client, None
    if c is not None:
        c.close(release=True)
