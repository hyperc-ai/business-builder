from __future__ import annotations

import re
from typing import Any

KINDS = {
    "vault": "a value stored in the Vault or held by this app",
    "workspace_link": "the workspace link — it is a password",
    "url_login": "a web address with a login and password in it",
    "private_key": "a private key",
    "jwt": "a signed token (JWT)",
    "api_key": "an API key or token",
    "bearer": "a bearer token",
    "password": "a password, key or token",
}
_ORDER = ["workspace_link", *(k for k in KINDS if k != "workspace_link")]
HITS_MAX = 100

_NOT_KEY_BEFORE = r"(?<![A-Za-z0-9_-])"
_SHAPES = [
    (re.compile(_NOT_KEY_BEFORE + r"((?:test|profit|free)-)([A-Za-z0-9]{24,})(?![A-Za-z0-9_-])"), "api_key", True),
    (re.compile(_NOT_KEY_BEFORE + r"(sk-(?:ant-|proj-)?)([A-Za-z0-9_-]{16,})"), "api_key", True),
    (re.compile(_NOT_KEY_BEFORE + r"(xai-)([A-Za-z0-9_-]{16,})"), "api_key", True),
    (re.compile(r"(?<![A-Za-z0-9_])((?:sk|rk)_(?:live|test)_)([A-Za-z0-9]{16,})"), "api_key", True),
    (re.compile(r"(?<![A-Z0-9])(AKIA|ASIA)([0-9A-Z]{16})(?![0-9A-Z])"), "api_key", False),
    (re.compile(r"(?<![A-Za-z0-9_])((?:ghp|gho|ghu|ghs|ghr)_)([A-Za-z0-9]{30,})"), "api_key", False),
    (re.compile(r"(?<![A-Za-z0-9_])(github_pat_)([A-Za-z0-9_]{30,})"), "api_key", False),
    (re.compile(_NOT_KEY_BEFORE + r"(glpat-)([A-Za-z0-9_-]{20,})"), "api_key", False),
    (re.compile(_NOT_KEY_BEFORE + r"(AIza)([0-9A-Za-z_-]{35})(?![0-9A-Za-z_-])"), "api_key", False),
    (re.compile(_NOT_KEY_BEFORE + r"(xox[abprs]-)([A-Za-z0-9-]{10,})"), "api_key", True),
    (re.compile(r"(?<![A-Za-z0-9_])(shp(?:at|ss|ca|pa)_)([a-fA-F0-9]{32})"), "api_key", False),
    (re.compile(_NOT_KEY_BEFORE + r"(bu_)([A-Za-z0-9_-]{20,})"), "api_key", True),
    (re.compile(r"(-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----)()"), "private_key", False),
    (re.compile(_NOT_KEY_BEFORE + r"(eyJ)([A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,})"), "jwt", False),
]
_SHAPE_GATES = [("test-", "profit-", "free-"), ("sk-",), ("xai-",), ("sk_live_", "sk_test_", "rk_live_", "rk_test_"),
                ("AKIA", "ASIA"), ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"), ("github_pat_",), ("glpat-",), ("AIza",),
                ("xoxa-", "xoxb-", "xoxp-", "xoxr-", "xoxs-"), ("shpat_", "shpss_", "shpca_", "shppa_"), ("bu_",),
                ("PRIVATE KEY-----",), ("eyJ",)]
assert len(_SHAPE_GATES) == len(_SHAPES)
_BEARER = re.compile(r"(?i)(?<![A-Za-z0-9])(bearer)[ \t]+([A-Za-z0-9._~+/=-]{8,})")
_WS_APP = re.compile(_NOT_KEY_BEFORE + r"(/s/)[A-Za-z0-9_-]{16,128}/app(?![A-Za-z0-9_-])")
_URL_AT = re.compile(r"[^/\s:@\"'<>]{1,256}:([^/\s@\"'<>]{1,256})@")
_KEYWORD = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(pass(?:word|wort|wd|phrase|code)|kennwort|pwd|client[ _-]?secret|secret(?:[ _-]?key)?|"
    r"(?:api|access|auth)[ _-]?(?:key|token)|token|cookie|private[ _-]?key)(?![A-Za-z0-9_])"
    r"[\"']?[ \t]*(?:[:=]|(?<=[ \t])ist?(?=[ \t]))[ \t]*[\"']?([^\s\"'`,;<>]{1,256})")
_PLACEHOLDER = re.compile(
    r"^(?:<[^>]*>?|\[[^\]]*\]?|\{[^}]*\}?|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|(?i:your)[_-][\w-]*|[xX*•.…#-]{3,}"
    r"|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
    r"|(?i:null|none|nil|true|false|yes|no|n/?a|tbd|todo|redacted|placeholder|example|required|optional|changeme|"
    r"hidden|secret|password|token|value|string|empty))$")
_TRAILING = ".,;:!?)]}"
_TICKER = re.compile(r"^[A-Z]{2,12}(?:[-/][A-Z]{2,12})+$")


def _classes(v: str) -> int:
    return (any(c.islower() for c in v) + any(c.isupper() for c in v) + any(c.isdigit() for c in v)
            + any(not c.isalnum() for c in v))


def credential_like(v: str) -> bool:
    v = v.strip("\"'`").rstrip(_TRAILING)
    if not v or _PLACEHOLDER.match(v) or _TICKER.match(v):
        return False
    return len(v) >= 20 or (len(v) >= 8 and _classes(v) >= 2)


def own_names() -> frozenset[str]:
    try:
        from . import db
        rows = db.q("SELECT name n FROM vault WHERE name NOT LIKE '\\_\\_%' ESCAPE '\\' UNION "
                    "SELECT DISTINCT vault_name n FROM tasks WHERE vault_name!=''")
    except Exception:
        return frozenset()
    return frozenset(str(r["n"]).strip().lower() for r in rows if r["n"] and str(r["n"]).strip())


def _random(v: str) -> bool:
    """The rest of a prefixed key looks random: it has a digit, or both cases (natural words have neither)."""
    return any(c.isdigit() for c in v) or (any(c.islower() for c in v) and any(c.isupper() for c in v))


def own_values() -> list[str]:
    """The install's own secrets for the exact check (support._secret_values), longest first; [] when they cannot be read (no database or vault key yet — the shapes still apply)."""
    try:
        from . import support
        return support._secret_values(short_codes=False)
    except Exception:
        return []


def _host_link() -> re.Pattern:
    import urllib.parse
    from . import config
    host = urllib.parse.urlparse(config.PUBLIC_BASE_URL).netloc or "api.hyperc.com"
    return re.compile(re.escape(host) + r"(/s/)[A-Za-z0-9_-]{16,128}", re.I)


def find(text: Any, *, values: list[str] | None = None) -> list[dict]:
    """Every credential in `text`: [{kind, start, end, hint}], by position; where two overlap, the more specific kind is kept (KINDS' order)."""
    if not isinstance(text, str) or not text:
        return []
    from . import vault
    hits: list[dict] = []

    def add(kind: str, start: int, end: int, hint: str = "") -> None:
        hits.append({"kind": kind, "start": start, "end": end, "hint": hint})

    for s in (own_values() if values is None else values):
        if s and s in text:
            for m in vault._known_re(s).finditer(text):
                add("vault", m.start(), m.end())
    for rx in (_WS_APP, _host_link()):
        for m in rx.finditer(text):
            add("workspace_link", m.start(), m.end(), "/s/")
    i = text.find("://")
    while i >= 0:
        m = _URL_AT.match(text, i + 3)
        if m and not _PLACEHOLDER.match(m.group(1)):
            start = i
            while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "+.-"):
                start -= 1
            add("url_login", start, m.end())
        i = text.find("://", i + 3)
    for (rx, kind, random), gate in zip(_SHAPES, _SHAPE_GATES):
        if not any(g in text for g in gate):
            continue
        for m in rx.finditer(text):
            if not random or _random(m.group(2)):
                add(kind, m.start(), m.end(), m.group(1).strip() if kind != "private_key" else "-----BEGIN")
    for m in _BEARER.finditer(text):
        if credential_like(m.group(2)):
            add("bearer", m.start(), m.end(), m.group(1))
    names = None
    for m in _KEYWORD.finditer(text):
        if credential_like(m.group(2)):
            names = own_names() if names is None else names
            if m.group(2).strip("\"'`").rstrip(_TRAILING).lower() in names:
                continue
            add("password", m.start(), m.end(), " ".join(m.group(1).split()).lower())
    hits.sort(key=lambda h: (_ORDER.index(h["kind"]), h["start"]))
    kept: list[dict] = []
    for h in hits:
        if not any(h["start"] < k["end"] and k["start"] < h["end"] for k in kept):
            kept.append(h)
            if len(kept) >= HITS_MAX:
                break
    return sorted(kept, key=lambda h: h["start"])


MASK = "••••"
VAULT_FIX = ("never send a secret here: the member enters it in the Vault (main menu → Vault) and the robots read it "
             "from there — name the vault entry instead (e.g. “use the vault entry t5-api”)")
IDENTITY_FIX = ("never send this number here: it is kept under Passwords & Keys → Company details & documents, and the "
                "app types it into a website's form itself — say “the EIN”, not the number")


def _fix(text: str, hit: dict) -> str:
    if hit["kind"] == "vault":
        try:
            from . import identity
            if text[hit["start"]:hit["end"]] in identity.secret_values():
                return IDENTITY_FIX
        except Exception:
            pass
    return VAULT_FIX


def refusal(text: Any, field: str, *, values: list[str] | None = None) -> str | None:
    hits = find(text, values=values)
    if not hits:
        return None
    more = f" (and {len(hits) - 1} more there)" if len(hits) > 1 else ""
    return f"{words(hits[0], field)}{more} — {_fix(str(text), hits[0])}"


def mask(text: Any, *, values: list[str] | None = None) -> str:
    """`text` with every credential find() sees replaced by MASK — for words the app relays (the digest), on top of the console's own mask."""
    s = str(text or "")
    try:
        hits = find(s, values=values)
    except Exception:
        return s
    for h in sorted(hits, key=lambda x: x["start"], reverse=True):
        s = s[:h["start"]] + MASK + s[h["end"]:]
    return s


def words(hit: dict, path: str = "", *, kinds: dict[str, str] | None = None) -> str:
    what = (kinds or {}).get(hit.get("kind")) or KINDS.get(hit.get("kind"), "a secret")
    hint = hit.get("hint") or ""
    if hint and hit.get("kind") == "password":
        what += f" after “{hint}”"
    elif hint:
        what += f" (“{hint}…”)"
    return f"{path + ': ' if path else ''}holds {what} at character {int(hit.get('start', 0)) + 1:,}"
