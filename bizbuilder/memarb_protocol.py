from __future__ import annotations

import dataclasses
import json
import math
import re
from typing import Any, Dict, List, Optional, Tuple, Type, Union

PROTOCOL_VERSION = 1

SOCKET_NAME = "arbiter.sock"
CONTAINER_SOCKET = "/var/lib/p34-host/arbiter.sock"

MAX_LINE_BYTES = 4096
MAX_HOST_LINE_BYTES = 16384

CONNECT_TIMEOUT_S = 0.25
REPLY_TIMEOUT_S = 1.0
REPORT_REPLY_TIMEOUT_S = 0.25
RECONNECT_MIN_S = 1.0
RECONNECT_MAX_S = 30.0

PING_EVERY_S = 30.0
SILENT_DROP_S = 90.0
IDLE_CLOSE_S = 60.0
MAX_CONNECTIONS = 8
MAX_LEASES = 32
RATE_PER_S = 20
RATE_BURST = 40
OUTBUF_MAX_BYTES = 65536
LEASE_TTL_S = 60.0
RENEW_EVERY_S = 20.0

MODES = ("off", "report", "enforce")
CLASSES = ("base", "operator", "starter", "invite", "test")
GUARANTEE_KINDS = ("firm", "elastic")
KINDS = ("collector", "monitor", "robot", "p34", "profile", "pack", "session",
         "other", "p34_build")
OUTCOMES = ("ok", "failed", "stopped", "yielded", "unused")
DENY_REASONS = ("no_room", "class_reserve", "collision", "held_for_waiter",
                "too_big", "too_many_leases", "stale")
YIELD_REASONS = ("reclaim_for_guarantee", "host_pressure", "outgrown",
                 "overstay", "turn_over", "unleased_burst")
REASONS = DENY_REASONS + YIELD_REASONS
ERRORS = ("bad_request", "unknown_op", "unknown_lease", "busy", "version")
OPS = ("hello", "acquire", "renew", "release", "cancel", "status", "pong")
EVENTS = ("yield", "room", "mode", "ping")

ID_MAX_LEN = 32
NAME_MAX_LEN = 64
TEXT_MAX_LEN = 512
CLIENT_MAX_LEN = 128
INSTANCE_MAX_LEN = 64
MB_MAX = 1 << 20
DURATION_MAX_S = 7 * 86400.0
LIST_MAX = 32

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SURROGATE = re.compile("[\ud800-\udfff]")
NUM_MAX = 2.0 ** 53
_LEASE = re.compile(r"^[0-9a-f]{8,32}$")
WORKER_MAX_LEN = 256
_WORKER = re.compile(r"^(?:(?!\.\.?/)[A-Za-z0-9@_.-]{1,64}/){0,7}hcb-op-[A-Za-z0-9_-]{1,128}$")


class ProtocolError(ValueError):
    """A line that cannot be accepted."""

    def __init__(self, code: str, problems: List[str], id: Any = None):
        self.code = code
        self.problems = list(problems)
        self.id = id
        super().__init__(f"{code}: {'; '.join(self.problems) or code}")


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    """A finite number of sane magnitude (|v| <= NUM_MAX)."""
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return -NUM_MAX <= v <= NUM_MAX
    return isinstance(v, float) and math.isfinite(v) and abs(v) <= NUM_MAX


def _show(v: Any) -> str:
    if isinstance(v, int) and not isinstance(v, bool) and not -NUM_MAX <= v <= NUM_MAX:
        return "a number too large"
    try:
        text = repr(v)
    except ValueError:
        return "a number too large"
    return text if len(text) <= 40 else text[:37] + "..."


class _Check:
    def problems(self, v: Any, path: str, strict: bool = False) -> List[str]:
        raise NotImplementedError

    def canon(self, v: Any) -> Any:
        return v


class _Int(_Check):
    def __init__(self, lo: Optional[int] = None, hi: Optional[int] = None):
        self.lo, self.hi = lo, hi

    def problems(self, v, path, strict=False):
        if not _is_int(v):
            return [f"{path}: expected an integer, got {_show(v)}"]
        if self.lo is not None and v < self.lo:
            return [f"{path}: {_show(v)} is below {self.lo}"]
        if self.hi is not None and v > self.hi:
            return [f"{path}: {_show(v)} is above {self.hi}"]
        return []


class _Num(_Check):
    def __init__(self, lo: Optional[float] = None, hi: Optional[float] = None,
                 above: Optional[float] = None):
        self.lo, self.hi, self.above = lo, hi, above

    def problems(self, v, path, strict=False):
        if not _is_num(v):
            return [f"{path}: expected a finite number, got {_show(v)}"]
        if self.above is not None and not v > self.above:
            return [f"{path}: {_show(v)} must be above {self.above:g}"]
        if self.lo is not None and v < self.lo:
            return [f"{path}: {_show(v)} is below {self.lo:g}"]
        if self.hi is not None and v > self.hi:
            return [f"{path}: {_show(v)} is above {self.hi:g}"]
        return []


class _Bool(_Check):
    def problems(self, v, path, strict=False):
        return [] if isinstance(v, bool) else [f"{path}: expected true or false, got {_show(v)}"]


class _Const(_Check):
    def __init__(self, value: Any):
        self.value = value

    def problems(self, v, path, strict=False):
        ok = v is self.value if isinstance(self.value, bool) else v == self.value
        return [] if ok else [f"{path}: must be {json.dumps(self.value)}, got {_show(v)}"]


class _Str(_Check):
    def __init__(self, max_len: int, pattern: Optional["re.Pattern[str]"] = None):
        self.max_len, self.pattern = max_len, pattern

    def problems(self, v, path, strict=False):
        if not isinstance(v, str):
            return [f"{path}: expected a string, got {_show(v)}"]
        if not 1 <= len(v) <= self.max_len:
            return [f"{path}: length {len(v)} outside 1..{self.max_len}"]
        if _CONTROL.search(v):
            return [f"{path}: contains a control character"]
        if _SURROGATE.search(v):
            return [f"{path}: contains a lone surrogate (not text)"]
        if self.pattern is not None and not self.pattern.match(v):
            return [f"{path}: {_show(v)} is not of the form {self.pattern.pattern}"]
        return []


class _Enum(_Check):
    def __init__(self, values: Tuple[str, ...]):
        self.values = values

    def problems(self, v, path, strict=False):
        if isinstance(v, str) and v in self.values:
            return []
        return [f"{path}: {_show(v)} is not one of {', '.join(self.values)}"]


class _Id(_Check):
    def problems(self, v, path, strict=False):
        if _is_int(v):
            return [] if 0 <= v <= 2 ** 53 else [f"{path}: integer id outside 0..2^53"]
        if isinstance(v, str):
            return _Str(ID_MAX_LEN).problems(v, path)
        return [f"{path}: expected an integer or a string of at most "
                f"{ID_MAX_LEN} characters, got {_show(v)}"]


REQ, OPT, NULL = "required", "optional", "nullable"


class _Field:
    __slots__ = ("key", "attr", "check", "presence")

    def __init__(self, key: str, check: _Check, presence: str = REQ):
        self.key = key
        self.attr = key + "_" if key in ("class", "yield") else key
        self.check = check
        self.presence = presence


class _Obj(_Check):
    def __init__(self, *fields: _Field):
        self.fields = fields

    def problems(self, v, path, strict=False):
        if not isinstance(v, dict):
            return [f"{path}: expected an object, got {_show(v)}"]
        return _check_fields(self.fields, v, path, strict)

    def canon(self, v):
        return _canon_fields(self.fields, v) if isinstance(v, dict) else v


class _List(_Check):
    def __init__(self, item: _Check, max_items: int):
        self.item, self.max_items = item, max_items

    def problems(self, v, path, strict=False):
        if not isinstance(v, list):
            return [f"{path}: expected a list, got {_show(v)}"]
        if len(v) > self.max_items:
            return [f"{path}: {len(v)} items, at most {self.max_items}"]
        out: List[str] = []
        for i, item in enumerate(v):
            out += self.item.problems(item, f"{path}[{i}]", strict)
        return out

    def canon(self, v):
        return [self.item.canon(x) for x in v] if isinstance(v, list) else v


def _check_fields(fields, obj: dict, path: str, strict: bool) -> List[str]:
    out: List[str] = []
    for f in fields:
        where = f"{path}.{f.key}" if path else f.key
        if f.key not in obj:
            if f.presence in (REQ, NULL):
                out.append(f"{where}: missing")
            continue
        value = obj[f.key]
        if value is None:
            if f.presence != NULL:
                out.append(f"{where}: must not be null")
            continue
        out += f.check.problems(value, where, strict)
    if strict:
        known = {f.key for f in fields}
        for key in obj:
            if key not in known:
                out.append(f"{path + '.' if path else ''}{key}: unknown key")
    return out


def _canon_fields(fields, obj: dict) -> dict:
    out = {}
    for f in fields:
        if f.key not in obj:
            continue
        value = obj[f.key]
        if value is None:
            if f.presence == NULL:
                out[f.key] = None
            continue
        out[f.key] = f.check.canon(value)
    return out


def _f(key: str, check: _Check, presence: str = REQ) -> _Field:
    return _Field(key, check, presence)


_MB = _Int(0, MB_MAX)
_MB_POS = _Int(1, MB_MAX)
_SECONDS = _Num(lo=0)
_TEXT = _Str(TEXT_MAX_LEN)
_LEASE_ID = _Str(32, _LEASE)
_WORKER_PATH = _Str(WORKER_MAX_LEN, _WORKER)
_NAME = _Str(NAME_MAX_LEN)
_KIND = _Enum(KINDS)
_ID = _Id()



class Msg:
    """Base of every message."""
    FIELDS: Tuple[_Field, ...] = ()
    TAG: Tuple[Optional[str], Optional[str]] = (None, None)

    def to_obj(self) -> dict:
        """The wire object (canonical key order, None dropped unless the field is NULL)."""
        raw = {f.key: getattr(self, f.attr) for f in self.FIELDS}
        obj: Dict[str, Any] = {}
        if self.TAG[0] is not None:
            obj[self.TAG[0]] = self.TAG[1]
        obj.update(_canon_fields(self.FIELDS, raw))
        return obj

    def dump(self) -> str:
        return dump(self)

    @classmethod
    def from_obj(cls, obj: dict) -> "Msg":
        """Build from a VALIDATED object; unknown keys are dropped (nested ones too: what a message holds is always canonical)."""
        kw = {}
        for f in cls.FIELDS:
            value = obj.get(f.key)
            kw[f.attr] = None if value is None else f.check.canon(value)
        return cls(**kw)


class Request(Msg):
    pass


class Reply(Msg):
    pass


class Event(Msg):
    pass



@dataclasses.dataclass
class Hello(Request):
    """First message on a connection."""
    id: Any = None
    v: Optional[int] = PROTOCOL_VERSION
    client: Optional[str] = None
    instance: Optional[str] = None
    subscribe: Optional[bool] = None
    TAG = ("op", "hello")
    FIELDS = (_f("id", _ID), _f("v", _Int(1, 1000)), _f("client", _Str(CLIENT_MAX_LEN)),
              _f("instance", _Str(INSTANCE_MAX_LEN)), _f("subscribe", _Bool(), OPT))


@dataclasses.dataclass
class Acquire(Request):
    id: Any = None
    mb: Optional[int] = None
    min_mb: Optional[int] = None
    duration_s: Optional[float] = None
    kind: Optional[str] = None
    name: Optional[str] = None
    started_at: Optional[float] = None
    attempt: Optional[int] = None
    yieldable: Optional[bool] = None
    scope: Optional[str] = None
    heavy: Optional[bool] = None
    worker: Optional[str] = None
    lane: Optional[str] = None
    TAG = ("op", "acquire")
    FIELDS = (_f("id", _ID), _f("mb", _MB_POS), _f("min_mb", _MB_POS, OPT),
              _f("duration_s", _Num(above=0, hi=DURATION_MAX_S)), _f("kind", _KIND),
              _f("name", _NAME), _f("started_at", _SECONDS, OPT),
              _f("attempt", _Int(0, 10000), OPT), _f("yieldable", _Bool(), OPT),
              _f("scope", _Enum(("burst", "operation")), OPT), _f("heavy", _Bool(), OPT),
              _f("worker", _WORKER_PATH, OPT), _f("lane", _Enum(("interactive",)), OPT))


@dataclasses.dataclass
class Renew(Request):
    """Every RENEW_EVERY_S while the lease lives, with what the operation uses now (MiB) and, once known, its `worker` cgroup."""
    id: Any = None
    lease: Optional[str] = None
    using_mb: Optional[int] = None
    worker: Optional[str] = None
    TAG = ("op", "renew")
    FIELDS = (_f("id", _ID), _f("lease", _LEASE_ID), _f("using_mb", _MB, OPT),
              _f("worker", _WORKER_PATH, OPT))


@dataclasses.dataclass
class Release(Request):
    """Always, whatever the outcome: the room returns at once."""
    id: Any = None
    lease: Optional[str] = None
    peak_mb: Optional[int] = None
    outcome: Optional[str] = None
    TAG = ("op", "release")
    FIELDS = (_f("id", _ID), _f("lease", _LEASE_ID), _f("peak_mb", _MB, OPT),
              _f("outcome", _Enum(OUTCOMES)))


@dataclasses.dataclass
class Cancel(Request):
    """A waiter gave up (statistics; the host's record of it expires)."""
    id: Any = None
    kind: Optional[str] = None
    name: Optional[str] = None
    TAG = ("op", "cancel")
    FIELDS = (_f("id", _ID), _f("kind", _KIND), _f("name", _NAME))


@dataclasses.dataclass
class Status(Request):
    """This container's own view: mode, class, room, its leases and waiters."""
    id: Any = None
    TAG = ("op", "status")
    FIELDS = (_f("id", _ID),)


@dataclasses.dataclass
class Pong(Request):
    """The answer to ev ping: no id, no reply."""
    TAG = ("op", "pong")
    FIELDS = ()



_POLICY = _Obj(_f("backoff_base_s", _SECONDS), _f("backoff_cap_s", _SECONDS),
               _f("tries", _Int(0, 1000)), _f("renew_every_s", _Num(above=0)),
               _f("ttl_s", _Num(above=0)), _f("yield_grace_s", _SECONDS))
_GUARANTEE = _Obj(_f("kind", _Enum(GUARANTEE_KINDS)), _f("protected_mb", _MB))
_OOM = _Obj(_f("baseline_adj", _Int(-1000, 1000)), _f("burst_adj", _Int(-1000, 1000)))
_WOULD = _Obj(_f("granted", _Bool()), _f("reason", _Enum(DENY_REASONS), OPT),
              _f("retry_after_s", _SECONDS, OPT), _f("why", _TEXT, OPT))
_YIELD = _Obj(_f("mb", _MB), _f("deadline_s", _SECONDS),
              _f("reason", _Enum(YIELD_REASONS)), _f("why", _TEXT),
              _f("final", _Bool(), OPT), _f("kill_in_s", _SECONDS, OPT))
_LEASE_ROW = _Obj(_f("lease", _LEASE_ID), _f("mb", _MB), _f("kind", _KIND),
                  _f("name", _NAME), _f("age_s", _SECONDS), _f("ttl_s", _SECONDS))
_WAIT_ROW = _Obj(_f("kind", _KIND), _f("name", _NAME), _f("mb", _MB),
                 _f("since_s", _SECONDS), _f("attempt", _Int(0, 10000)))
_PRESSURE = _Obj(_f("collision", _Bool()), _f("since", _SECONDS, NULL))
_ROOM = _Int(-MB_MAX, MB_MAX)
_OK = _Const(True)


@dataclasses.dataclass
class HelloReply(Reply):
    """mode/enforced: the host's mode and whether THIS container's class is enforced (report otherwise)."""
    id: Any = None
    ok: Optional[bool] = True
    v: Optional[int] = PROTOCOL_VERSION
    mode: Optional[str] = None
    enforced: Optional[bool] = None
    class_: Optional[str] = None
    baseline_mb: Optional[int] = None
    ceiling_mb: Optional[int] = None
    max_lease_mb: Optional[int] = None
    policy: Optional[dict] = None
    guarantee: Optional[dict] = None
    oom: Optional[dict] = None
    room_mb: Optional[int] = None
    epoch: Optional[int] = None
    operation_admission: Optional[bool] = None
    operation_max_mb: Optional[int] = None
    heavy_slots: Optional[int] = None
    interactive_max_mb: Optional[int] = None
    interactive_slots: Optional[int] = None
    FIELDS = (_f("id", _ID), _f("ok", _OK), _f("v", _Int(1, 1000)),
              _f("mode", _Enum(MODES)), _f("enforced", _Bool()),
              _f("class", _Enum(CLASSES)), _f("baseline_mb", _MB),
              _f("ceiling_mb", _MB), _f("max_lease_mb", _MB), _f("policy", _POLICY),
              _f("guarantee", _GUARANTEE), _f("oom", _OOM), _f("room_mb", _ROOM),
              _f("epoch", _Int(0)), _f("operation_admission", _Bool(), OPT),
              _f("operation_max_mb", _MB, OPT), _f("heavy_slots", _Int(1, 1024), OPT),
              _f("interactive_max_mb", _MB, OPT), _f("interactive_slots", _Int(0, 1024), OPT))


@dataclasses.dataclass
class AcquireReply(Reply):
    """granted: lease, mb (the full ask, or as much of it as is idle — never below min_mb), ttl_s, epoch; in report mode always granted, `would` saying what enforce would have answered."""
    id: Any = None
    ok: Optional[bool] = True
    granted: Optional[bool] = None
    lease: Optional[str] = None
    mb: Optional[int] = None
    ttl_s: Optional[float] = None
    epoch: Optional[int] = None
    would: Optional[dict] = None
    reason: Optional[str] = None
    why: Optional[str] = None
    retry_after_s: Optional[float] = None
    attempt: Optional[int] = None
    tries_left: Optional[int] = None
    waiting_ahead: Optional[int] = None
    room_mb: Optional[int] = None
    wait_reason: Optional[str] = None
    FIELDS = (_f("id", _ID), _f("ok", _OK), _f("granted", _Bool()),
              _f("lease", _LEASE_ID, OPT), _f("mb", _MB_POS, OPT),
              _f("ttl_s", _Num(above=0), OPT), _f("epoch", _Int(0), OPT),
              _f("would", _WOULD, OPT), _f("reason", _Enum(DENY_REASONS), OPT),
              _f("why", _TEXT, OPT), _f("retry_after_s", _SECONDS, OPT),
              _f("attempt", _Int(0, 10000), OPT), _f("tries_left", _Int(0, 10000), OPT),
              _f("waiting_ahead", _Int(0), OPT), _f("room_mb", _ROOM, OPT),
              _f("wait_reason", _Enum(("interactive_slot", "heavy_slot", "memory", "priority",
                                      "measurement", "pressure")), OPT))


@dataclasses.dataclass
class RenewReply(Reply):
    id: Any = None
    ok: Optional[bool] = True
    ttl_s: Optional[float] = None
    yield_: Optional[dict] = None
    FIELDS = (_f("id", _ID), _f("ok", _OK), _f("ttl_s", _SECONDS),
              _f("yield", _YIELD, NULL))


@dataclasses.dataclass
class Ack(Reply):
    """The reply to release and cancel."""
    id: Any = None
    ok: Optional[bool] = True
    FIELDS = (_f("id", _ID), _f("ok", _OK))


@dataclasses.dataclass
class StatusReply(Reply):
    id: Any = None
    ok: Optional[bool] = True
    mode: Optional[str] = None
    enforced: Optional[bool] = None
    class_: Optional[str] = None
    room_mb: Optional[int] = None
    leases: Optional[list] = None
    waiting: Optional[list] = None
    pressure: Optional[dict] = None
    FIELDS = (_f("id", _ID), _f("ok", _OK), _f("mode", _Enum(MODES)),
              _f("enforced", _Bool()), _f("class", _Enum(CLASSES)),
              _f("room_mb", _ROOM), _f("leases", _List(_LEASE_ROW, MAX_LEASES)),
              _f("waiting", _List(_WAIT_ROW, LIST_MAX)), _f("pressure", _PRESSURE))


@dataclasses.dataclass
class ErrorReply(Reply):
    id: Any = None
    ok: Optional[bool] = False
    error: Optional[str] = None
    message: Optional[str] = None
    retry_after_s: Optional[float] = None
    FIELDS = (_f("id", _ID, OPT), _f("ok", _Const(False)), _f("error", _Enum(ERRORS)),
              _f("message", _TEXT, OPT), _f("retry_after_s", _SECONDS, OPT))



@dataclasses.dataclass
class YieldEvent(Event):
    """Give `mb` back within `deadline_s`."""
    lease: Optional[str] = None
    mb: Optional[int] = None
    deadline_s: Optional[float] = None
    reason: Optional[str] = None
    why: Optional[str] = None
    final: Optional[bool] = None
    kill_in_s: Optional[float] = None
    TAG = ("ev", "yield")
    FIELDS = (_f("lease", _LEASE_ID, NULL), _f("mb", _MB), _f("deadline_s", _SECONDS),
              _f("reason", _Enum(YIELD_REASONS)), _f("why", _TEXT),
              _f("final", _Bool(), OPT), _f("kill_in_s", _SECONDS, OPT))


@dataclasses.dataclass
class RoomEvent(Event):
    room_mb: Optional[int] = None
    epoch: Optional[int] = None
    TAG = ("ev", "room")
    FIELDS = (_f("room_mb", _ROOM), _f("epoch", _Int(0)))


@dataclasses.dataclass
class ModeEvent(Event):
    """The host's mode changed, or this container's class entered or left enforcement."""
    mode: Optional[str] = None
    enforced: Optional[bool] = None
    TAG = ("ev", "mode")
    FIELDS = (_f("mode", _Enum(MODES)), _f("enforced", _Bool()))


@dataclasses.dataclass
class PingEvent(Event):
    """Every PING_EVERY_S; answer with Pong."""
    TAG = ("ev", "ping")
    FIELDS = ()


REQUESTS: Dict[str, Type[Request]] = {
    "hello": Hello, "acquire": Acquire, "renew": Renew, "release": Release,
    "cancel": Cancel, "status": Status, "pong": Pong}
EVENT_TYPES: Dict[str, Type[Event]] = {
    "yield": YieldEvent, "room": RoomEvent, "mode": ModeEvent, "ping": PingEvent}
REPLY_TO: Dict[str, Type[Reply]] = {
    "hello": HelloReply, "acquire": AcquireReply, "renew": RenewReply,
    "release": Ack, "cancel": Ack, "status": StatusReply}

for _cls in list(REQUESTS.values()) + list(EVENT_TYPES.values()) + [
        HelloReply, AcquireReply, RenewReply, Ack, StatusReply, ErrorReply]:
    assert tuple(f.attr for f in _cls.FIELDS) == tuple(
        f.name for f in dataclasses.fields(_cls)), _cls


def _rules(cls: type, obj: dict) -> List[str]:
    out: List[str] = []
    if cls is Acquire:
        if _is_int(obj.get("mb")) and _is_int(obj.get("min_mb")) \
                and obj["min_mb"] > obj["mb"]:
            out.append("min_mb: above mb")
    elif cls is AcquireReply and isinstance(obj.get("granted"), bool):
        def has(key):
            return obj.get(key) is not None
        if obj["granted"]:
            out += [f"{k}: missing (granted)" for k in ("lease", "mb", "ttl_s", "epoch")
                    if not has(k)]
            out += [f"{k}: only on a denial" for k in (
                "reason", "why", "retry_after_s", "attempt", "tries_left",
                "waiting_ahead", "room_mb") if has(k)]
        else:
            out += [f"{k}: missing (denied)" for k in (
                "reason", "why", "attempt", "tries_left", "waiting_ahead", "room_mb")
                if not has(k)]
            out += [f"{k}: only on a grant" for k in ("lease", "mb", "ttl_s", "would")
                    if has(k)]
            final = obj.get("reason") == "too_big"
            if final and has("retry_after_s"):
                out.append("retry_after_s: too_big is final, nothing to retry")
            elif not final and not has("retry_after_s"):
                out.append("retry_after_s: missing (denied)")
    return out


def _infer_reply(obj: dict) -> Type[Reply]:
    if obj.get("ok") is False:
        return ErrorReply
    for key, cls in (("v", HelloReply), ("granted", AcquireReply),
                     ("yield", RenewReply), ("leases", StatusReply)):
        if key in obj:
            return cls
    return Ack


def message_class(obj: Any, reply_to: Optional[str] = None) -> Type[Msg]:
    """Which message `obj` is (ProtocolError when it is none: not an object, an op or ev this version does not know, a reply with no id/ok)."""
    if not isinstance(obj, dict):
        raise ProtocolError("bad_request", ["not a JSON object"])
    oid = obj.get("id") if not _ID.problems(obj.get("id"), "id") else None
    if "op" in obj:
        op = obj["op"]
        if not isinstance(op, str):
            raise ProtocolError("bad_request", [f"op: {_show(op)} is not a string"], oid)
        if op not in REQUESTS:
            raise ProtocolError("unknown_op", [f"op: {_show(op)} is not one of "
                                               f"{', '.join(OPS)}"], oid)
        return REQUESTS[op]
    if "ev" in obj:
        ev = obj["ev"]
        if not isinstance(ev, str) or ev not in EVENT_TYPES:
            raise ProtocolError("unknown_ev", [f"ev: {_show(ev)} is not one of "
                                               f"{', '.join(EVENTS)}"])
        return EVENT_TYPES[ev]
    if "ok" in obj:
        if obj.get("ok") is False:
            return ErrorReply
        if reply_to is not None:
            if reply_to not in REPLY_TO:
                raise ValueError(f"reply_to {reply_to!r}: no reply to that op")
            return REPLY_TO[reply_to]
        return _infer_reply(obj)
    raise ProtocolError("bad_request", ["neither op, ev nor ok"], oid)


def _validate_as(cls: Type[Msg], obj: dict, strict: bool) -> List[str]:
    tag_key = cls.TAG[0]
    fields = cls.FIELDS
    body = obj
    if tag_key is not None:
        body = {k: v for k, v in obj.items() if k != tag_key}
    out = _check_fields(fields, body, "", strict)
    return out + _rules(cls, obj)


def validate(obj: Any, reply_to: Optional[str] = None, *, strict: bool = False) -> List[str]:
    """Everything wrong with one decoded object, as messages; [] = valid."""
    try:
        cls = message_class(obj, reply_to)
    except ProtocolError as e:
        return [f"{e.code}: {p}" for p in e.problems]
    return _validate_as(cls, obj, strict)


def parse_obj(obj: Any, reply_to: Optional[str] = None) -> Msg:
    """A decoded object -> its message (ProtocolError when invalid)."""
    cls = message_class(obj, reply_to)
    problems = _validate_as(cls, obj, False)
    if problems:
        oid = obj.get("id") if not _ID.problems(obj.get("id"), "id") else None
        raise ProtocolError("bad_request", problems, oid)
    return cls.from_obj(obj)


def parse(line: Union[str, bytes], reply_to: Optional[str] = None) -> Msg:
    if isinstance(line, (bytes, bytearray)):
        raw = bytes(line).rstrip(b"\r\n")
        if len(raw) > MAX_HOST_LINE_BYTES:
            raise ProtocolError("too_long", [f"{len(raw)} bytes"])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ProtocolError("bad_request", ["not UTF-8"]) from None
    elif isinstance(line, str):
        text = line.rstrip("\r\n")
        raw = text.encode("utf-8", "surrogatepass")
        if len(raw) > MAX_HOST_LINE_BYTES:
            raise ProtocolError("too_long", [f"{len(raw)} bytes"])
    else:
        raise TypeError("parse() takes str or bytes")
    if "\n" in text:
        raise ProtocolError("bad_request", ["more than one line"])
    try:
        obj = json.loads(text, parse_constant=_no_constant)
    except ValueError as e:
        raise ProtocolError("bad_request", [f"not JSON: {e}"]) from None
    except RecursionError:
        raise ProtocolError("bad_request", ["not JSON: nested too deeply"]) from None
    if isinstance(obj, dict) and "op" in obj and len(raw) > MAX_LINE_BYTES:
        raise ProtocolError("too_long", [f"{len(raw)} bytes > {MAX_LINE_BYTES}"])
    return parse_obj(obj, reply_to)


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def dump(msg: Msg) -> str:
    """The canonical line for `msg`, WITHOUT the newline."""
    if not isinstance(msg, Msg):
        raise TypeError("dump() takes a message")
    obj = msg.to_obj()
    problems = _validate_as(type(msg), obj, True)
    if problems:
        raise ValueError(f"{type(msg).__name__}: " + "; ".join(problems))
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    limit = MAX_LINE_BYTES if isinstance(msg, Request) else MAX_HOST_LINE_BYTES
    if len(text.encode("utf-8")) > limit:
        raise ValueError(f"{type(msg).__name__}: {len(text.encode('utf-8'))} bytes > {limit}")
    return text


def encode(msg: Msg) -> bytes:
    return (dump(msg) + "\n").encode("utf-8")
