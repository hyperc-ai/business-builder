from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import struct
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

DHLEN = 32
HASHLEN = 32
TAGLEN = 16
MAX_MESSAGE = 65535
MAX_NONCE = 2 ** 64 - 1

KK = "Noise_KK_25519_AESGCM_SHA256"
K = "Noise_K_25519_AESGCM_SHA256"
_PATTERNS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[tuple[str, ...], ...]]] = {
    KK: (("s",), ("s",), (("e", "es", "ss"), ("e", "ee", "se"))),
    K: (("s",), ("s",), (("e", "es", "ss"),)),
}


class NoiseError(ValueError):
    """A message that does not decrypt or does not fit the handshake: the peer does not hold the pinned key, or the bytes were changed on the way."""



def keypair(private: bytes | None = None) -> tuple[bytes, bytes]:
    k = X25519PrivateKey.from_private_bytes(private) if private is not None else X25519PrivateKey.generate()
    priv = k.private_bytes_raw()
    return priv, k.public_key().public_bytes_raw()


def public_key(private: bytes) -> bytes:
    return keypair(private)[1]


def dh(private: bytes, public: bytes) -> bytes:
    try:
        return X25519PrivateKey.from_private_bytes(private).exchange(X25519PublicKey.from_public_bytes(public))
    except ValueError as e:
        raise NoiseError(f"bad public key ({e})") from None


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def hkdf(chaining_key: bytes, ikm: bytes, outputs: int) -> tuple[bytes, ...]:
    """Noise's HKDF: two or three HASHLEN outputs."""
    temp = _hmac(chaining_key, ikm)
    out, prev = [], b""
    for i in range(1, outputs + 1):
        prev = _hmac(temp, prev + bytes([i]))
        out.append(prev)
    return tuple(out)


def _nonce(n: int) -> bytes:
    return b"\x00\x00\x00\x00" + struct.pack(">Q", n)


class CipherState:
    """One direction of sealed messages: a key and the counter that is its nonce."""

    def __init__(self, key: bytes | None = None):
        self.k = key
        self.n = 0

    def has_key(self) -> bool:
        return self.k is not None

    def _next(self) -> bytes:
        if self.n >= MAX_NONCE:
            raise NoiseError("this cipher state is spent (nonce exhausted)")
        nonce = _nonce(self.n)
        self.n += 1
        return nonce

    def encrypt(self, ad: bytes, plaintext: bytes) -> bytes:
        if self.k is None:
            return plaintext
        return AESGCM(self.k).encrypt(self._next(), plaintext, ad)

    def decrypt(self, ad: bytes, ciphertext: bytes) -> bytes:
        if self.k is None:
            return ciphertext
        if self.n >= MAX_NONCE:
            raise NoiseError("this cipher state is spent (nonce exhausted)")
        try:
            out = AESGCM(self.k).decrypt(_nonce(self.n), ciphertext, ad)
        except InvalidTag:
            raise NoiseError("a message did not decrypt") from None
        self.n += 1
        return out


class SymmetricState:
    def __init__(self, protocol_name: str):
        name = protocol_name.encode()
        self.h = name.ljust(HASHLEN, b"\x00") if len(name) <= HASHLEN else hashlib.sha256(name).digest()
        self.ck = self.h
        self.cs = CipherState()

    def mix_key(self, ikm: bytes) -> None:
        self.ck, temp_k = hkdf(self.ck, ikm, 2)
        self.cs = CipherState(temp_k)

    def mix_hash(self, data: bytes) -> None:
        self.h = hashlib.sha256(self.h + data).digest()

    def encrypt_and_hash(self, plaintext: bytes) -> bytes:
        c = self.cs.encrypt(self.h, plaintext)
        self.mix_hash(c)
        return c

    def decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        p = self.cs.decrypt(self.h, ciphertext)
        self.mix_hash(ciphertext)
        return p

    def split(self) -> tuple[CipherState, CipherState]:
        k1, k2 = hkdf(self.ck, b"", 2)
        return CipherState(k1), CipherState(k2)


class HandshakeState:
    """A KK or K handshake with both static keys known (the pre-messages)."""

    def __init__(self, protocol: str, initiator: bool, static_private: bytes, remote_static: bytes,
                 prologue: bytes = b"", ephemeral: bytes | None = None):
        if protocol not in _PATTERNS:
            raise ValueError(f"unknown handshake {protocol}")
        pre_i, pre_r, self._messages = _PATTERNS[protocol]
        self.protocol = protocol
        self.initiator = initiator
        self.ss = SymmetricState(protocol)
        self.ss.mix_hash(prologue)
        self.s = keypair(static_private)
        self.rs = bytes(remote_static)
        self.e: tuple[bytes, bytes] | None = None
        self.re: bytes | None = None
        self._ephemeral = ephemeral
        self._i = 0
        self.send: CipherState | None = None
        self.recv: CipherState | None = None
        i_pub = self.s[1] if initiator else self.rs
        r_pub = self.rs if initiator else self.s[1]
        for token in pre_i:
            if token == "s":
                self.ss.mix_hash(i_pub)
        for token in pre_r:
            if token == "s":
                self.ss.mix_hash(r_pub)

    @property
    def done(self) -> bool:
        return self._i >= len(self._messages)

    def handshake_hash(self) -> bytes:
        return self.ss.h

    def _my_turn(self) -> bool:
        return (self._i % 2 == 0) == self.initiator

    def _dh_for(self, token: str) -> bytes:
        """The DH of a token: the first letter is the initiator's key, the second the responder's."""
        mine, theirs = (token[0], token[1]) if self.initiator else (token[1], token[0])
        priv = self.s[0] if mine == "s" else (self.e[0] if self.e else None)
        pub = self.rs if theirs == "s" else self.re
        if priv is None or pub is None:
            raise NoiseError("a handshake token out of order")
        return dh(priv, pub)

    def write_message(self, payload: bytes = b"") -> bytes:
        if self.done or not self._my_turn():
            raise NoiseError("not this side's handshake message")
        out = bytearray()
        for token in self._messages[self._i]:
            if token == "e":
                self.e = keypair(self._ephemeral)
                out += self.e[1]
                self.ss.mix_hash(self.e[1])
            else:
                self.ss.mix_key(self._dh_for(token))
        out += self.ss.encrypt_and_hash(bytes(payload))
        if len(out) > MAX_MESSAGE:
            raise NoiseError("a handshake message is longer than 65535 bytes")
        self._advance()
        return bytes(out)

    def read_message(self, message: bytes) -> bytes:
        if self.done or self._my_turn():
            raise NoiseError("not the peer's handshake message")
        if len(message) > MAX_MESSAGE:
            raise NoiseError("a handshake message is longer than 65535 bytes")
        m = memoryview(bytes(message))
        for token in self._messages[self._i]:
            if token == "e":
                if len(m) < DHLEN:
                    raise NoiseError("a handshake message is too short")
                self.re = bytes(m[:DHLEN])
                m = m[DHLEN:]
                self.ss.mix_hash(self.re)
            else:
                self.ss.mix_key(self._dh_for(token))
        if len(m) < TAGLEN:
            raise NoiseError("a handshake message is too short")
        payload = self.ss.decrypt_and_hash(bytes(m))
        self._advance()
        return payload

    def _advance(self) -> None:
        self._i += 1
        if self.done:
            c1, c2 = self.ss.split()
            self.send, self.recv = (c1, c2) if self.initiator else (c2, c1)



def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(bytes(data)).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    s = str(text or "").strip()
    try:
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    except (binascii.Error, ValueError):
        raise ValueError("not base64url") from None


def lp(x: bytes | str) -> bytes:
    """A 4-byte big-endian length, then the bytes (a string as UTF-8)."""
    b = x.encode("utf-8") if isinstance(x, str) else bytes(x)
    return struct.pack(">I", len(b)) + b


def lps(*fields: bytes | str) -> bytes:
    return b"".join(lp(f) for f in fields)



SECRET_LEN = 16
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_PREFIX = "BL1-"
LINK_PREFIX = "hyperc-browser-link://pair#"
_DECODE = {c: i for i, c in enumerate(CROCKFORD)}
_DECODE.update({"O": 0, "I": 1, "L": 1})


def new_secret() -> bytes:
    return os.urandom(SECRET_LEN)


def pair_id(secret: bytes) -> str:
    return hashlib.sha256(lps("BL1 pair-id", secret)).hexdigest()[:32]


def app_mac(secret: bytes, pid: str, app_pub: bytes, install: str) -> bytes:
    """The app's proof of its key under S: the relay cannot swap app_pub without S."""
    return _hmac(secret, lps("BL1 app", pid, app_pub, install))


def device_mac(secret: bytes, pid: str, device_pub: bytes, name: str, os_name: str, arch: str,
               version: str) -> bytes:
    """The computer's proof of its key (and what it says it is) under S."""
    return _hmac(secret, lps("BL1 device", pid, device_pub, name, os_name, arch, version))


def mac_ok(expected: bytes, got: bytes | str) -> bool:
    try:
        g = unb64u(got) if isinstance(got, str) else bytes(got)
    except ValueError:
        return False
    return hmac.compare_digest(expected, g)


def _b32(data: bytes) -> str:
    bits = int.from_bytes(data, "big")
    nbits = len(data) * 8
    n = -(-nbits // 5)
    bits <<= n * 5 - nbits
    return "".join(CROCKFORD[(bits >> (5 * (n - 1 - i))) & 31] for i in range(n))


def _unb32(text: str, nbytes: int) -> bytes:
    n = -(-nbytes * 8 // 5)
    if len(text) != n:
        raise ValueError("the code has the wrong length")
    v = 0
    for c in text:
        if c not in _DECODE:
            raise ValueError("the code has a letter that is not in it")
        v = (v << 5) | _DECODE[c]
    pad = n * 5 - nbytes * 8
    if v & ((1 << pad) - 1):
        raise ValueError("the code does not end as a code does")
    return (v >> pad).to_bytes(nbytes, "big")


def code(secret: bytes) -> str:
    s = _b32(secret)
    return CODE_PREFIX + "-".join(s[i:i + 4] for i in range(0, len(s), 4))


def link(secret: bytes, relay_base: str) -> str:
    return f"{LINK_PREFIX}v=1&s={code(secret)}&r={quote(relay_base, safe='')}"


def parse_code(text: str) -> tuple[bytes, str]:
    """(S, relay base or '') from a pasted code or a whole link — ValueError when it is neither."""
    t = str(text or "").strip()
    relay = ""
    if t.lower().startswith(LINK_PREFIX):
        q = parse_qs(t[len(LINK_PREFIX):], keep_blank_values=True)
        if (q.get("v") or [""])[0] != "1":
            raise ValueError("the link is not a Browser Link pairing of version 1")
        t = (q.get("s") or [""])[0]
        relay = (q.get("r") or [""])[0]
    t = "".join(c for c in t.upper() if c not in " \t-")
    symbols = -(-SECRET_LEN * 8 // 5)
    if len(t) == len(CODE_PREFIX) - 1 + symbols and t.startswith(CODE_PREFIX[:-1]):
        t = t[len(CODE_PREFIX) - 1:]
    return _unb32(t, SECRET_LEN), relay



REC_CDP_PART = 0x01
REC_CDP_LAST = 0x02
REC_CONTROL = 0x10
RECORD_BODY = 65000


def stream_prologue(session_id: str, business: str, install: str, device_id: str) -> bytes:
    return lps("BL1 stream", session_id, business, install, device_id)


def stream_initiator(install_private: bytes, device_pub: bytes, session_id: str, business: str, install: str,
                     device_id: str, ephemeral: bytes | None = None) -> HandshakeState:
    return HandshakeState(KK, True, install_private, device_pub,
                          stream_prologue(session_id, business, install, device_id), ephemeral)


def stream_responder(device_private: bytes, app_pub: bytes, session_id: str, business: str, install: str,
                     device_id: str, ephemeral: bytes | None = None) -> HandshakeState:
    return HandshakeState(KK, False, device_private, app_pub,
                          stream_prologue(session_id, business, install, device_id), ephemeral)


def pack_cdp(message: bytes | str) -> list[bytes]:
    b = message.encode("utf-8") if isinstance(message, str) else bytes(message)
    parts = [b[i:i + RECORD_BODY] for i in range(0, len(b), RECORD_BODY)] or [b""]
    return [bytes([REC_CDP_PART if i < len(parts) - 1 else REC_CDP_LAST]) + p for i, p in enumerate(parts)]


def pack_control(obj: dict) -> bytes:
    body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    if len(body) > RECORD_BODY:
        raise ValueError("a control record is too long")
    return bytes([REC_CONTROL]) + body


class Joiner:
    """The records of one direction → whole CDP messages and control objects."""

    def __init__(self, max_message: int = 256 * 1024 * 1024):
        self._parts: list[bytes] = []
        self._size = 0
        self.max_message = max_message

    def feed(self, plaintext: bytes) -> tuple[str, Any] | None:
        if not plaintext:
            raise ValueError("an empty record")
        kind, body = plaintext[0], plaintext[1:]
        if kind == REC_CONTROL:
            if self._parts:
                raise ValueError("a control record inside a split CDP message")
            try:
                obj = json.loads(body)
            except ValueError:
                raise ValueError("a control record that is not JSON") from None
            if not isinstance(obj, dict):
                raise ValueError("a control record that is not an object")
            return "control", obj
        if kind not in (REC_CDP_PART, REC_CDP_LAST):
            raise ValueError(f"a record of unknown kind {kind}")
        if len(body) > RECORD_BODY:
            raise ValueError("a CDP part longer than 65,000 bytes")
        self._size += len(body)
        if self._size > self.max_message:
            raise ValueError("a CDP message too long")
        self._parts.append(body)
        if kind == REC_CDP_PART:
            return None
        msg = b"".join(self._parts)
        self._parts, self._size = [], 0
        return "cdp", msg



NOTE_WINDOW_S = 300
NONCE_KEEP_S = 600
APP_TO_DEVICE = "app>device"
DEVICE_TO_APP = "device>app"


class NoteRefused(ValueError):
    """A note this side does not take: `why` is bad_note (not sealed for us by the pinned key, or not JSON), stale (its time is outside the window) or replay (its nonce was seen)."""

    def __init__(self, why: str, msg: str = ""):
        super().__init__(msg or why)
        self.why = why


def note_prologue(direction: str, install: str, device_id: str) -> bytes:
    return lps("BL1 note", direction, install, device_id)


def seal_note(sender_priv: bytes, recv_pub: bytes, direction: str, install: str, device_id: str,
              payload: dict, *, now: float | None = None, ephemeral: bytes | None = None) -> str:
    if direction not in (APP_TO_DEVICE, DEVICE_TO_APP):
        raise ValueError("direction is app>device or device>app")
    body = dict(payload)
    body.setdefault("ts", time.time() if now is None else now)
    body.setdefault("nonce", b64u(os.urandom(16)))
    hs = HandshakeState(K, True, sender_priv, recv_pub, note_prologue(direction, install, device_id), ephemeral)
    return b64u(hs.write_message(json.dumps(body, separators=(",", ":")).encode("utf-8")))


class NonceCache:
    """The nonces of the notes taken in the last `keep_s` seconds (safe to share between threads)."""

    def __init__(self, keep_s: float = NONCE_KEEP_S):
        self.keep_s = keep_s
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def check_and_add(self, nonce: str, now: float) -> bool:
        """False when `nonce` was seen within keep_s (a replay); otherwise remembers it."""
        with self._lock:
            for k in [k for k, at in self._seen.items() if now - at > self.keep_s]:
                del self._seen[k]
            if nonce in self._seen:
                return False
            self._seen[nonce] = now
            return True

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


def open_note(recv_priv: bytes, sender_pub: bytes, direction: str, install: str, device_id: str, note: str, *,
              nonces: NonceCache, now: float | None = None, window_s: float = NOTE_WINDOW_S) -> dict:
    """The payload of a note sealed by the pinned `sender_pub` for this side — NoteRefused otherwise."""
    now = time.time() if now is None else now
    try:
        raw = unb64u(note)
        hs = HandshakeState(K, False, recv_priv, sender_pub, note_prologue(direction, install, device_id))
        body = json.loads(hs.read_message(raw))
    except (ValueError, NoiseError) as e:
        raise NoteRefused("bad_note", f"the note is not sealed by the paired key ({e})") from None
    if not isinstance(body, dict) or not isinstance(body.get("t"), str):
        raise NoteRefused("bad_note", "the note has no type")
    ts, nonce = body.get("ts"), body.get("nonce")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or abs(now - float(ts)) > window_s:
        raise NoteRefused("stale", "the note's time is too far from this clock")
    if not isinstance(nonce, str) or not nonce or not nonces.check_and_add(nonce, now):
        raise NoteRefused("replay", "the note was seen before")
    return body


def handshake_json(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def json_payload(raw: bytes, expect: str) -> dict:
    """A handshake payload: a JSON object whose `t` is `expect` — NoiseError otherwise."""
    try:
        obj = json.loads(raw)
    except ValueError:
        raise NoiseError("a handshake payload that is not JSON") from None
    if not isinstance(obj, dict) or obj.get("t") != expect:
        raise NoiseError(f"a handshake payload that is not {expect!r}")
    return obj

