from __future__ import annotations

import ipaddress
import json
import pathlib
import re
import threading
import urllib.parse

_DATA = pathlib.Path(__file__).resolve().parent / "data" / "public_suffix_list.json"
MIN_RULES = 1000
_rules: frozenset[str] | None = None
_error = ""
_lock = threading.Lock()


def _load() -> frozenset[str]:
    """The list's rules."""
    global _rules, _error
    if _rules is None:
        with _lock:
            if _rules is None:
                try:
                    rules = frozenset(json.loads(_DATA.read_text(encoding="utf-8")).get("rules") or ())
                    if len(rules) < MIN_RULES:
                        raise ValueError(f"{len(rules)} rules")
                except (OSError, ValueError, AttributeError, TypeError) as e:
                    _error = f"{_DATA.name}: {type(e).__name__}: {e}"[:200]
                    print(f"[psl] the public suffix list did not load ({_error}) — every host is only its own site "
                          "until the app is repaired; Browser Link names no site", flush=True)
                    rules = frozenset()
                _rules = rules
    return _rules


def error() -> str:
    """Why the public suffix list did not load ('' when it did): sites are then only their own hosts, and Browser Link, which must name a site as the program does, opens none."""
    _load()
    return _error


def version() -> str:
    try:
        return str(json.loads(_DATA.read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError):
        return ""


def public_suffix(domain: str) -> str:
    rules = _load()
    labels = domain.split(".")
    n = len(labels)
    best = 1
    for k in range(1, n + 1):
        cand = ".".join(labels[n - k:])
        if "!" + cand in rules:
            return ".".join(labels[n - k + 1:])
        if cand in rules or (k >= 2 and "*." + ".".join(labels[n - k + 1:]) in rules):
            best = k
    return ".".join(labels[n - best:])


def is_public_suffix(host: str) -> bool:
    """A host name that is itself a public suffix (gouv.fr, service.gov.uk, gitlab.io, com): no one's site."""
    h = (host or "").strip().lower().rstrip(".")
    if not h or ":" in h:
        return False
    try:
        ipaddress.ip_address(h)
        return False
    except ValueError:
        pass
    if not _load():
        return "." not in h
    return public_suffix(h) == h


def v6_site(v: str) -> str:
    try:
        a = ipaddress.IPv6Address(v)
    except ValueError:
        return ""
    if a.scope_id:
        return ""
    return f"::ffff:{a.ipv4_mapped}" if a.ipv4_mapped is not None else str(a)


def etld1(host: str) -> str:
    h = (host or "").strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        ip = ipaddress.ip_address(h)
        return (v6_site(h) or h) if ip.version == 6 else h
    except ValueError:
        pass
    h = h[:-1] if h.endswith(".") else h
    if not h or h.startswith(".") or h.endswith(".") or ".." in h:
        return h
    if not _load():
        return h
    suffix = public_suffix(h)
    if len(h) <= len(suffix) or h[len(h) - len(suffix) - 1] != ".":
        return h
    head = h[:len(h) - len(suffix) - 1]
    return head.rsplit(".", 1)[-1] + "." + suffix



_FORBIDDEN = set("#%/:<>?@[\\]^|") | {chr(c) for c in range(0x21)} | {"\x7f"}
_DIGITS = {10: "0123456789", 8: "01234567", 16: "0123456789abcdefABCDEF"}


def _ipv4_number(p: str) -> int | None:
    if p == "":
        return None
    base = 10
    if len(p) >= 2 and p[:2] in ("0x", "0X"):
        base, p = 16, p[2:]
    elif len(p) >= 2 and p[0] == "0":
        base, p = 8, p[1:]
    if p == "":
        return 0
    if len(p) > 20 or not all(c in _DIGITS[base] for c in p):
        return None
    return int(p, base)


def _ends_in_number(host: str) -> bool:
    parts = host.split(".")
    if parts[-1] == "":
        if len(parts) == 1:
            return False
        parts = parts[:-1]
    last = parts[-1]
    if last and last.isascii() and last.isdigit():
        return True
    return len(last) >= 2 and last[:2] in ("0x", "0X") and all(c in "0123456789abcdefABCDEF" for c in last[2:])


def _ipv4(host: str) -> str | None:
    parts = host.split(".")
    if parts[-1] == "" and len(parts) > 1:
        parts = parts[:-1]
    if len(parts) > 4:
        return None
    nums = [_ipv4_number(p) for p in parts]
    if any(n is None for n in nums) or any(n > 255 for n in nums[:-1]):
        return None
    last = nums[-1]
    if last >= 1 << (8 * (5 - len(nums))):
        return None
    v = last + sum(n << (8 * (3 - i)) for i, n in enumerate(nums[:-1]))
    return str(ipaddress.IPv4Address(v))


def _to_ascii(h: str) -> str | None:
    try:
        import idna
    except ImportError:
        idna = None
    if idna is not None:
        try:
            return idna.encode(h, uts46=True, transitional=False, std3_rules=False).decode("ascii")
        except (idna.IDNAError, UnicodeError, ValueError):
            try:
                h = idna.uts46_remap(h, std3_rules=False, transitional=False)
            except (idna.IDNAError, UnicodeError, ValueError):
                pass
    for a, b in (("。", "."), ("．", "."), ("｡", ".")):
        h = h.replace(a, b)
    out = []
    for label in h.lower().split("."):
        if label.isascii():
            out.append(label)
            continue
        try:
            out.append("xn--" + label.encode("punycode").decode("ascii"))
        except UnicodeError:
            return None
    return ".".join(out)


def canon_host(host: str | None) -> str:
    h = (host or "").strip()
    if not h:
        return ""
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if ":" in h:
        return v6_site(h) if "%" not in h else ""
    if "%" in h:
        try:
            h = urllib.parse.unquote_to_bytes(h).decode("utf-8")
        except UnicodeDecodeError:
            return ""
    if not h.isascii():
        h = _to_ascii(h) or ""
    h = h.lower()
    if not h or any(c in _FORBIDDEN or ord(c) > 0x7e for c in h):
        return ""
    if _ends_in_number(h):
        return _ipv4(h) or ""
    return h



SPECIAL = ("http", "https", "ws", "wss", "ftp")
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")
_C0_SPACE = "".join(chr(c) for c in range(0x21))


def clean_url(url: str | None) -> str:
    """A URL as the URL Standard starts reading it: leading and trailing C0 controls and spaces stripped, every tab, CR and LF removed."""
    s = str(url or "").strip(_C0_SPACE)
    return s.replace("\t", "").replace("\n", "").replace("\r", "") if any(c in s for c in "\t\n\r") else s


def _host_port(s: str) -> tuple[str, str | None]:
    """An authority's host and port (cdp.splitHostPort): a bracketed IPv6 literal kept whole; None for a port that is junk after the bracket."""
    if s.startswith("["):
        end = s.find("]")
        if end < 0:
            return s, ""
        host, rest = s[:end + 1], s[end + 1:]
        if rest.startswith(":"):
            return host, rest[1:]
        return host, (None if rest else "")
    i = s.find(":")
    return (s[:i], s[i + 1:]) if i >= 0 else (s, "")


def _port_ok(p: str | None) -> bool:
    return p is not None and (p == "" or (p.isascii() and p.isdigit() and int(p) <= 65535))


def split_url(url: str | None, default_scheme: str = "") -> tuple[str, str, bool]:
    s = clean_url(url)
    m = _SCHEME_RE.match(s)
    scheme, rest = (m.group(0)[:-1].lower(), s[m.end():]) if m else ("", s)
    if scheme == "blob":
        inner, host, ok = split_url(rest)
        return (inner, host, ok) if inner in ("http", "https") else ("blob", "", False)
    if scheme in SPECIAL:
        rest = rest.lstrip("/\\")
        cut = re.search(r"[/\\?#]", rest)
    elif scheme and rest.startswith("//"):
        rest = rest[2:]
        cut = re.search(r"[/?#]", rest)
    elif default_scheme:
        return split_url(f"{default_scheme}://{s}")
    else:
        return scheme, "", False
    auth = rest[:cut.start()] if cut else rest
    host, port = _host_port(auth.rpartition("@")[2])
    return scheme, host, bool(host) and _port_ok(port)


def url_scheme(url: str | None) -> str:
    """The scheme of an absolute URL as the URL Standard reads it (lowercase; a blob: URL's inner http(s) scheme), '' for none."""
    return split_url(url)[0]


def url_host(url: str | None, default_scheme: str = "https") -> str:
    """The host of a URL as Chrome reads it (split_url, then canon_host): '' for none, or a URL Chrome refuses."""
    _scheme, host, ok = split_url(url, default_scheme)
    return canon_host(host) if ok else ""
