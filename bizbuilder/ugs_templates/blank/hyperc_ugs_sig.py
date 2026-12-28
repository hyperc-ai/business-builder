"""HyperC UGS request signatures — the reference implementation (stdlib only)."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Mapping

VERSION = "v1"
WINDOW_S = 300
SECRET_PREFIX = "ugss_"
SIGNED = ("x-hyperc-timestamp", "x-hyperc-request-id", "x-hyperc-service", "x-hyperc-account", "x-hyperc-user",
          "x-hyperc-email", "x-hyperc-email-verified", "x-hyperc-via", "x-hyperc-workspace", "x-hyperc-groups",
          "x-hyperc-max-charge-units", "x-hyperc-key-gen")


def signing_secret(master: bytes, upstream_key: str, gen: int = 1) -> str:
    mac = hmac.new(master, f"ugs-sign:{VERSION}:{upstream_key}:{int(gen)}".encode(), hashlib.sha256)
    return SECRET_PREFIX + mac.hexdigest()


def body_sha256(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def canonical_request(method: str, raw_path_qs: str, headers: Mapping[str, str], content_type: str,
                      body: bytes) -> bytes:
    """`raw_path_qs`: the RAW request target the service sees (percent-encoding untouched), e.g. `/sell/inventory/v1/offer?x=1` — after the gateway's `/svc/<id>` or the ingress's `/_ugs/<local>` prefix."""
    low = {k.lower(): v for k, v in headers.items()}
    fields = [low.get(h, "") for h in SIGNED]
    fields += [method.upper(), raw_path_qs, content_type or "", body_sha256(body)]
    return (VERSION + "\n" + json.dumps(fields, separators=(",", ":"), ensure_ascii=True)).encode()


def sign_request(secret: str, method: str, raw_path_qs: str, headers: Mapping[str, str], content_type: str,
                 body: bytes) -> str:
    mac = hmac.new(secret.encode("ascii"), canonical_request(method, raw_path_qs, headers, content_type, body),
                   hashlib.sha256)
    return f"{VERSION}={mac.hexdigest()}"


def verify_request(secret: str, method: str, raw_path_qs: str, headers: Mapping[str, str], content_type: str,
                   body: bytes, *, now: float | None = None) -> str | None:
    """None when valid, else a reason code: `missing`, `stale`, `bad_signature`."""
    low = {k.lower(): v for k, v in headers.items()}
    sig, ts = low.get("x-hyperc-signature", ""), low.get("x-hyperc-timestamp", "")
    if not sig or not ts:
        return "missing"
    try:
        if abs((time.time() if now is None else now) - int(ts)) > WINDOW_S:
            return "stale"
    except ValueError:
        return "stale"
    want = sign_request(secret, method, raw_path_qs, low, content_type, body)
    return None if hmac.compare_digest(want, sig) else "bad_signature"


def canonical_usage(timestamp: str, service_id: str, key_gen: str, body: bytes) -> bytes:
    return (VERSION + "\nusage\n" + json.dumps([timestamp, service_id, key_gen, body_sha256(body)],
                                                separators=(",", ":"), ensure_ascii=True)).encode()


def sign_usage(secret: str, timestamp: str, service_id: str, key_gen: str, body: bytes) -> str:
    mac = hmac.new(secret.encode("ascii"), canonical_usage(timestamp, service_id, key_gen, body), hashlib.sha256)
    return f"{VERSION}={mac.hexdigest()}"


def verify_usage(secret: str, timestamp: str, service_id: str, key_gen: str, body: bytes, sig: str, *,
                 now: float | None = None) -> str | None:
    try:
        if abs((time.time() if now is None else now) - int(timestamp)) > WINDOW_S:
            return "stale"
    except ValueError:
        return "stale"
    return None if hmac.compare_digest(sign_usage(secret, timestamp, service_id, key_gen, body), sig or "") \
        else "bad_signature"


_H = {"X-HyperC-Timestamp": "1761500000", "X-HyperC-Request-Id": "ugr_0123456789abcdef01234567",
      "X-HyperC-Service": "alice-ebay", "X-HyperC-Account": "42", "X-HyperC-User": "alice",
      "X-HyperC-Email": "alice@example.com", "X-HyperC-Email-Verified": "1", "X-HyperC-Via": "container",
      "X-HyperC-Workspace": "7", "X-HyperC-Groups": "grp_0123456789ab", "X-HyperC-Max-Charge-Units": "8000",
      "X-HyperC-Key-Gen": "1"}
VECTORS = {
    "master": b"0123456789abcdef" * 4,
    "upstream_key": "bb:42:shared-ebay",
    "headers": _H,
    "method": "POST", "raw_path_qs": "/sell/inventory/v1/offer?x=1", "content_type": "application/json",
    "body": b'{"sku":"A1"}',
    "usage_body": b'{"service_id":"alice-ebay","events":[]}',
}


EXPECTED = {
    "secret": "ugss_8fb3f2ec713da2f891d232bf512a551f8d6bfc10b7a76e0bf61341bdb920b864",
    "request_signature": "v1=bd7c140fb247f27df793f64cce078e954f050b95a8cc321c98e99603706a0872",
    "usage_signature": "v1=1c6c98db64145e2d08ad3b105e1f095233622cae22411342d1fa7da6a3bce748",
}


def _selftest() -> dict:
    v = VECTORS
    secret = signing_secret(v["master"], v["upstream_key"], 1)
    sig = sign_request(secret, v["method"], v["raw_path_qs"], v["headers"], v["content_type"], v["body"])
    usig = sign_usage(secret, "1761500000", "alice-ebay", "1", v["usage_body"])
    return {"secret": secret, "request_signature": sig, "usage_signature": usig}


def check_vectors() -> None:
    """Raise AssertionError unless this copy reproduces EXPECTED (every copy's test suite calls it)."""
    got = _selftest()
    assert got == EXPECTED, got
    v = VECTORS
    hdrs = dict(v["headers"], **{"X-HyperC-Signature": EXPECTED["request_signature"]})
    assert verify_request(EXPECTED["secret"], v["method"], v["raw_path_qs"], hdrs, v["content_type"], v["body"],
                          now=1761500000) is None
    assert verify_request(EXPECTED["secret"], v["method"], v["raw_path_qs"] + "&y=2", hdrs, v["content_type"],
                          v["body"], now=1761500000) == "bad_signature"
    assert verify_request(EXPECTED["secret"], v["method"], v["raw_path_qs"], hdrs, v["content_type"], v["body"],
                          now=1761500000 + WINDOW_S + 1) == "stale"


if __name__ == "__main__":
    check_vectors()
    print(json.dumps(_selftest(), indent=1))
