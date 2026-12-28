from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import struct
import time
from urllib.parse import parse_qs, urlencode, urlsplit


def parse(value: str) -> dict:
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("Enter the authenticator's setup key or otpauth://totp setup link.")
    value = value.strip()
    algorithm, digits, period = "SHA1", 6, 30
    if ":" in value:
        try:
            uri = urlsplit(value)
            params = parse_qs(uri.query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            raise ValueError("Invalid authenticator setup link.") from None
        if uri.scheme != "otpauth" or uri.netloc != "totp" or not uri.path.strip("/") or uri.fragment:
            raise ValueError("Use a time-based otpauth://totp setup link; HOTP and transfer QR codes are unsupported.")
        if any(len(v) != 1 for v in params.values()) or set(params) - {"secret", "issuer", "algorithm", "digits", "period"}:
            raise ValueError("Unsupported or repeated authenticator setup parameters.")
        value = params.get("secret", [""])[0]
        algorithm = params.get("algorithm", ["SHA1"])[0].upper()
        try:
            digits = int(params.get("digits", ["6"])[0])
            period = int(params.get("period", ["30"])[0])
        except ValueError:
            raise ValueError("Authenticator digits and period must be whole numbers.") from None
    if algorithm not in ("SHA1", "SHA256", "SHA512") or digits not in (6, 8) or not 1 <= period <= 300:
        raise ValueError("Use SHA1, SHA256 or SHA512, 6 or 8 digits, and a period of 1–300 seconds.")
    seed = re.sub(r"[\s-]", "", value).upper().rstrip("=")
    if not re.fullmatch(r"[A-Z2-7]+", seed):
        raise ValueError("The authenticator setup key must be Base32 letters A–Z and digits 2–7.")
    try:
        key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    except (ValueError, binascii.Error):
        raise ValueError("Invalid Base32 authenticator setup key.") from None
    if not 10 <= len(key) <= 128 or base64.b32encode(key).decode().rstrip("=") != seed:
        raise ValueError("Invalid authenticator setup key: use a complete key of 10–128 bytes.")
    return {"seed": seed, "algorithm": algorithm, "digits": digits, "period": period}


def normalize(value: str) -> str:
    p = parse(value)
    return "otpauth://totp/Authenticator?" + urlencode({"secret": p["seed"], "algorithm": p["algorithm"],
                                                        "digits": p["digits"], "period": p["period"]})


def current(value: str, *, at: float | None = None) -> dict:
    p = parse(value)
    now = time.time() if at is None else at
    counter = int(now // p["period"])
    key = base64.b32decode(p["seed"] + "=" * (-len(p["seed"]) % 8))
    digest = hmac.new(key, struct.pack(">Q", counter), getattr(hashlib, p["algorithm"].lower())).digest()
    offset = digest[-1] & 15
    number = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff) % (10 ** p["digits"])
    expires = (counter + 1) * p["period"]
    return {"secret": str(number).zfill(p["digits"]), "expires_at": expires, "valid_for": expires - now,
            "period": p["period"], "digits": p["digits"], "algorithm": p["algorithm"]}
