"""What is taken out of a text before it may leave this computer (share.py, DESIGN.md section 12): passwords, keys, e-mail
addresses, phone and card numbers, the names of the member's folders, accounts and computers, and data written into code.

It fails closed. `from_app` refuses when a secret of the member's cannot be read, and a text that does not come to rest is
refused as well: the caller then makes no item. It takes out too much rather than too little, so code that went through it
need not run any more. Names of people and companies, and a secret that looks like an ordinary word in an ordinary place,
stay: the page says so."""
from __future__ import annotations

import ast
import base64
import html
import ipaddress
import json
import re
import sys
import warnings
from typing import Any, Callable, Iterable
from urllib.parse import quote, quote_plus

SECRET, VALUE = "<secret>", "<value>"
LITERAL_MAX = 40                        # a list or table with more values than this is data, not code
STRING_MAX = 4000                       # a string in code longer than this too
LINE_MAX = 2000
BRACKET_MAX = 20_000
ROUNDS = 40
CODE = {".py": "python", ".js": "javascript", ".mjs": "javascript", ".ts": "javascript", ".sql": "sql", ".sh": "shell", ".bash": "shell"}


class CannotMask(RuntimeError):
    """A text cannot be made safe: nothing is made of it."""


# ---------------------------------------------------------------------------------------------------------------------
# what a name says about its value
# ---------------------------------------------------------------------------------------------------------------------

_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_STRONG_IN = ("password", "passwort", "passwd", "passphrase", "passcode", "kennwort", "contrase", "mnemonic", "secret", "credential")
_STRONG_IS = {"pass", "pwd", "pw", "pin", "otp", "cvv", "cvc", "psk", "senha"}
_WEAK_IN = ("token", "cookie", "session", "signature", "apikey", "authorization", "webhook")
_WEAK_IS = {"auth", "sid", "sig", "jwt", "bearer", "totp", "nonce", "csrf", "xsrf", "dsn"}
_KEYS = {"api", "access", "private", "license", "licence", "account", "auth", "app", "client", "consumer", "encryption", "signing",
         "master", "shared", "subscription", "service", "admin", "host", "ssh", "pgp", "gpg", "storage", "deploy", "x", "customer"}
_WHO_IN = ("username", "loginname", "benutzername")
_WHO_IS = {"login", "user", "userid"}
_PHRASES = ("api key", "access key", "private key", "secret key", "license key", "seed phrase", "recovery phrase", "recovery code",
            "backup code", "access token", "mot de passe", "user name", "login name")
_HINTS = re.compile(r"(?i)pass|pwd|pw\b|pin|otp|cvv|cvc|psk|senha|kennwort|contrase|mnemonic|secret|credential|token|cookie|session|"
                    r"signature|key|auth|webhook|sid|sig|jwt|bearer|nonce|csrf|xsrf|dsn|user|login|benutzer|phrase|recovery|backup code")


def kind_of(name: str) -> str:
    """"strong": any value of it is a secret; "weak": one that reads like a secret; "who": an account's name; "key": a bare
    key, which in a table is the name of a thing. Else ""."""
    low = name.lower()
    if any(p in low for p in ("seed phrase", "recovery", "backup code", "mot de passe")):
        return "strong"
    parts = [p.lower() for p in _PARTS.findall(name)]
    if not parts:
        return ""
    joined = "".join(parts)
    if any(x in joined for x in _STRONG_IN) or _STRONG_IS & set(parts):
        return "strong"
    if any(x in joined for x in _WHO_IN) or _WHO_IS & {parts[-1], joined}:
        return "who"
    if parts[-1] in ("tokens", "tokenizer", "tokenize"):
        return "key" if parts[-1] == "tokens" else ""
    if any(x in joined for x in _WEAK_IN) or _WEAK_IS & set(parts):
        return "weak"
    for i, p in enumerate(parts):
        if p in ("key", "keys") and i and parts[i - 1] in _KEYS:
            return "weak"
    return "key" if parts[-1] in ("key", "phrase") else ""


_EMPTY = re.compile(
    r"(?i)(?:|<[^<>]*>|\[[^\]]*\]|\{[^}]*\}|\$\{[^}]*\}|%[A-Z0-9_]+%|your[ _-][\w -]*|[x*•.…#_-]+|null|none|nil|undefined|true|false|yes|no|"
    r"n/?a|tbd|todo|redacted|placeholder|example|required|optional|changeme|hidden|secret|password|passwort|token|value|string|str|"
    r"bytes|int|empty|missing|unknown|invalid|bearer|basic|digest|user|username|login|key|auth|cookie|session)")
# words that go on with the sentence: "a secret is never sent"
_GOING_ON = set("a all already always an and any are as at be been before by can current each every for from has have here how if in it its like "
                "ask enter log made my never new no none not now of off on once one only or our out part per read refused save saved see sent set sign so still stored "
                "that the their them then there these they this to too under up used was what when where which who will with you your "
                "der die das ein eine nicht im in und".split())
_ENV_NAME = re.compile(r"\$?[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_ENV_READ = re.compile(r"(?:os\.environ|os\.getenv|getenv|process\.env|\$env:|\$\{?[A-Z_][A-Z0-9_]*\}?$|\$\()")
_EXPRESSION = re.compile(r"[A-Za-z_][\w.]*[(\[]|[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+[)\]:]*$|[A-Za-z_]\w*[)\]:]*$|[({\[]")


def _empty(v: str) -> bool:
    v = v.strip()
    if _EMPTY.fullmatch(v) or _EMPTY.fullmatch(v.rstrip(".,;:!?)")):
        return True
    # the name of an environment variable, not what is in it
    return bool(_ENV_NAME.fullmatch(v)) and (not re.search(r"\d", v) or bool(_HINTS.search(v)))


def _classes(v: str) -> int:
    return (any(c.islower() for c in v) + any(c.isupper() for c in v) + any(c.isdigit() for c in v)
            + any(not c.isalnum() for c in v))


def _secret_value(kind: str, name: str, v: str, quoted: bool, code: bool) -> bool:
    """Whether `v`, written after a name of this kind, is taken out."""
    if _empty(v) or _ENV_READ.match(v) or not quoted and v.rstrip(".,;:!?)").lower() in _GOING_ON:
        return False
    if not quoted and code:                            # an expression of the program, or a comment
        odd = kind == "strong" and re.fullmatch(r"(?=\w*\d)\w{5,}[.,)]*", v)       # (in a doc text: few variables look like this)
        return bool(odd) or len(v) >= 8 and _classes(v) >= 2 and not _EXPRESSION.match(v)
    if kind == "strong":
        return len(v) >= (1 if quoted else 3)
    if kind == "who":
        return len(v) >= 2 if quoted or "name" in name.lower() else len(v) >= 3 and bool(re.search(r"[\d._@-]", v.rstrip(".,;:!?)")))
    if kind == "key":
        return len(v) >= 16 and _classes(v) >= 3 and " " not in v or len(v) >= 24 and any(c.isdigit() for c in v) and " " not in v
    if quoted:
        return any(c.isdigit() for c in v) and len(v) >= 4 or len(v) >= 8 and not re.search(r"\s\S+\s", v)
    if re.match(r"[A-Za-z_][\w.]*\(", v):
        return False
    return len(v) >= 8 and _classes(v) >= 2 or len(v) >= 16


# ---------------------------------------------------------------------------------------------------------------------
# name and value in a text
# ---------------------------------------------------------------------------------------------------------------------

_NAME = re.compile(r"(?i)(?<![\w.$-])(?P<q>\\*[\"'`])?(?P<name>" + "|".join(p.replace(" ", "[ _-]") for p in _PHRASES)
                   + r"|[A-Za-z_$-][\w.$-]{0,99})(?![\w.$-])(?P<end>(?:\\*[\"'`]|\*\*|__)?\]?)")
_SEP = re.compile(r"[ \t]*(?:\?|!|\([^()\n]{1,40}\))?(?::[ \t]*(?:[A-Za-z_][\w.]*(?:\[[\w ,.|]*\])?(?:[ \t]*\|[ \t]*\w+)*)[ \t]*(?==))?"
                  r"(?::=|=>|->|={1,3}|!=|:|：|→|(?<=[ \t])\|(?=[ \t])|%3[AaDd]|&#(?:58|61);|(?<=[ \t])(?:-|–|(?:is|was|ist|war|est|es|will be|set to|to|of)(?: now)?)(?=[ \t]))"
                  r"(?:\*\*|__)?[ \t]*(?:\r?\n[ \t]*)?")
_COMMA = re.compile(r"\s*,\s*(?:default\s*=\s*)?(?=\\*[\"'`])")
_SPACE = re.compile(r"[ \t]+")
_QUOTED = re.compile(r"[rbfuRBFU]{0,2}(?:(?P<q>\"\"\"|'''|[\"'`])(?P<v>(?:\\.|(?!(?P=q))[^\\])*)(?P=q)"
                     r"|(?P<q2>\\+[\"'`])(?P<v2>(?:(?!(?P=q2)).)*)(?P=q2))", re.S)
_STRING = re.compile(r"(?P<q>\"\"\"|'''|[\"'`])(?P<v>(?:\\.|(?!(?P=q))[^\\])*)(?P=q)(?P<name>\s*:)?", re.S)
_BARE = re.compile(r"[\"'`]?(?P<v>[^\s\"'`,;<>]+)")
_BARE_ALL = re.compile(r"[\"'`]?(?P<v>[^\s\"'`<>]+)")
_REST = re.compile(r"[^\r\n\"'`]+")
_MIXED = re.compile(r"(?=\S*\d)(?=\S*[A-Za-z])[^\s\"'`<>]{5,}")
_CALLS = re.compile(r"(?i)(?:send_keys|keyboard\.type|press_sequentially|(?:basic|digest|ntlm|proxy)_?auth|\.login|\bauthenticate|set_?cookie|set_?password|identified\s+by|basic_auth)\s*(?=[(\"'])")
# a name in one place and its value in the next: a form's field and what is typed, {"name": …, "value": …}
_FIELD = re.compile(r"(?i)(?P<q>[\"'`])(?P<name>[^\"'`\n]{0,80}|[^\n]{0,80}?)(?P=q)(?P<mid>\s*,\s*)(?=[\"'`])")
_NAMED = re.compile(r"(?i)\b(?:name|key|header|field|id|variable)[\"']?\s*[:=]\s*[\"']?(?P<name>[\w.-]{2,80})[\"']?[\s,;}-]{0,40}[\"']?\b(?:value|val|content)[\"']?\s*[:=]\s*")
_ELSE = re.compile(r"[^\n;]{0,100}?(?:\bor\b|\|\||\?\?)\s*(?=[\"'`])")
_NEAR = re.compile(r"(?i)\b(?:pass(?:word|wort|phrase|code)|pwd|credentials?|log(?:in|ged in| in)|sign(?:ed)? in|otp|pin|zugangsdaten|kennwort)\b"
                   r"[^\n<>]{0,80}?(?<![\w./\\-])(?P<v>(?=[A-Za-z_!$%&*+#-]*\d)(?=\d*[A-Za-z_!$%&*+#-])[\w!$%&*+#-]{6,40})(?![\w./\\-]*[/\\]|\.\w)")
_CODE = re.compile(r"(?i)(\b(?:code|otp|pin|tan)\b(?:[ \t]+(?:is|was|ist|:|=)|[ \t]*[:=])?[ \t]+)(\d{4,8})(?![\w.])")
_NOTE = re.compile(r"(?:^|\s)(?:#|//|--|/?\*)")          # the line is a comment from here on
_OPEN = {"(": ")", "[": "]", "{": "}"}


def _bracket(s: str, at: int) -> int:
    """The end of the bracket that opens at `at`, its strings skipped; BRACKET_MAX further when nothing closes it."""
    deep, i = [], at
    while i < min(len(s), at + BRACKET_MAX):
        c = s[i]
        if c in "\"'`":
            m = _STRING.match(s, i)
            i = m.end("v") + len(m["q"]) if m else i + 1
            continue
        if c in _OPEN:
            deep.append(_OPEN[c])
        elif deep and c == deep[-1]:
            deep.pop()
            if not deep:
                return i + 1
        i += 1
    return i


def _strings_out(s: str, least: int) -> str:
    """`s` with each string in it taken out, but the names of a table."""
    def one(m: re.Match) -> str:
        return m[0] if m["name"] or _empty(m["v"]) or len(m["v"]) < least else f"{m['q']}{SECRET}{m['q']}"
    return _STRING.sub(one, s)


def _pairs(s: str, code: bool) -> str:
    """The values that stand after a name: `password: …`, `"token": "…"`, `--token …`, `TOKEN=…`, `auth=(…, …)`."""
    if not _HINTS.search(s):
        return s
    out, done, pos, seen = [], 0, 0, 0
    while True:
        m = _NAME.search(s, pos)
        if not m:
            break
        pos = max(m.end("name"), m.start() + 1)
        name = m["name"]
        kind = kind_of(name)
        if not kind:
            continue
        sep = _SEP.match(s, m.end())
        spaced = False
        if not sep and m["q"] and kind != "who":
            sep = _COMMA.match(s, m.end())
        if not sep and kind not in ("key", "who") and _SPACE.match(s, m.end()):
            sep, spaced = _SPACE.match(s, m.end()), True
        if not sep:
            continue
        at = sep.end()
        if at >= len(s):
            break
        if s[at] in _OPEN and not spaced and kind != "key":
            if at < seen:
                continue                               # (inside a bracket whose strings are out already)
            seen = _bracket(s, at)
            hit = (at, seen, _strings_out(s[at:seen], 1))
        else:
            line = max(s.rfind("\n", max(0, at - 300), at) + 1, at - 300, 0)
            hit = _value(s, at, kind, name, code and not _NOTE.search(s[line:at]), spaced, "=" in sep[0])
        if hit and hit[2] != s[hit[0]:hit[1]]:
            out += [s[done:hit[0]], hit[2]]
            done = pos = hit[1]
    return "".join([*out, s[done:]])


def _value(s: str, at: int, kind: str, name: str, code: bool, spaced: bool, given: bool) -> tuple[int, int, str] | None:
    q = _QUOTED.match(s, at)
    if q:
        g = "v" if q["q"] else "v2"
        if spaced and kind != "strong" and not name.startswith("-"):
            return None
        return (q.start(g), q.end(g), SECRET) if _secret_value(kind, name, q[g], True, code) else None
    if spaced and not name.startswith("--"):
        m = _MIXED.match(s, at) if kind == "strong" or not code else None
        return (m.start(), m.end(), SECRET) if m and (kind == "strong" or len(m[0]) >= 12) and "(" not in m[0] else None
    if not code and any(p in name.lower() for p in ("phrase", "mnemonic", "recovery", "backup")):
        m = _REST.match(s, at)                         # (words with spaces between them)
        return (m.start(), m.end(), SECRET) if m and not _empty(m[0]) else None
    m = (_BARE_ALL if kind == "strong" and not code else _BARE).match(s, at)
    if not m:
        return None
    if _ENV_READ.match(m["v"]):                        # os.getenv("X") or "what it is when X is not set"
        q = (e := _ELSE.match(s, at)) and _STRING.match(s, e.end())
        return (q.start("v"), q.end("v"), SECRET) if q and not _empty(q["v"]) else None
    if given and name.isupper() and len(m["v"]) >= 4 and not m["v"].isdigit() and not code and not _empty(m["v"]):
        return m.start("v"), m.end("v"), SECRET        # TOKEN=abcdef
    return (m.start("v"), m.end("v"), SECRET) if _secret_value(kind, name, m["v"], False, code) else None


def _apart(s: str, code: bool) -> str:
    """The values whose name stands in another string, or a few words before."""
    out, done = [], 0
    for rx in (_FIELD, _NAMED):
        for m in rx.finditer(s):
            name = m["name"]
            q = _QUOTED.match(s, m.end()) or (_BARE.match(s, m.end()) if rx is _NAMED else None)
            if not q or not _HINTS.search(name) and "email" not in name.lower() or m.end() < done:
                continue
            kind = max((kind_of(x) for x in re.findall(r"[\w-]+", name)), key=("", "key", "who", "weak", "strong").index, default="")
            g = "v" if q["v"] is not None else "v2"
            if kind in ("strong", "weak", "who") and len(q[g]) >= 3 and not _empty(q[g]) and not (rx is _FIELD and re.fullmatch(r"[a-z_]+", q[g])):
                out += [s[done:q.start(g)], SECRET]
                done = q.end(g)
        s, out, done = "".join([*out, s[done:]]), [], 0
    if not code:
        s = _NEAR.sub(lambda m: m[0] if _DATE.fullmatch(m["v"]) else m[0][:m.start("v") - m.start()] + SECRET, s)
        s = _CODE.sub(lambda m: m[1] + SECRET, s)
    return s


def _calls(s: str) -> str:
    """login("…", "…") and what else takes a password without its name."""
    out, done = [], 0
    for m in _CALLS.finditer(s):
        if m.end() < done:
            continue
        end = _bracket(s, m.end()) if s[m.end()] == "(" else _STRING.match(s, m.end()).end() if _STRING.match(s, m.end()) else m.end()
        out += [s[done:m.end()], _strings_out(s[m.end():end], 1)]
        done = end
    return "".join([*out, s[done:]])


# ---------------------------------------------------------------------------------------------------------------------
# shapes
# ---------------------------------------------------------------------------------------------------------------------

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,60}(?:KEY|CERTIFICATE|MESSAGE)[A-Z0-9 ]{0,20}-----"
                  r"(?:[^-]|-(?!----))*(?:-----END [A-Z0-9 ]{0,80}-----)?")
_PUTTY = re.compile(r"PuTTY-User-Key-File-\d[\s\S]*?(?:Private-MAC:[^\n]*|\Z)")
_JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*){1,4}")
_KEYS_RX = re.compile(
    r"(?<![A-Za-z0-9])(?:(?:test|profit|live|free)-(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{24,}|(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}|(?:AKIA|ASIA)[0-9A-Z]{16}|"
    r"gh[oprsu]_[A-Za-z0-9]{16,}|github_pat_\w{16,}|gl[a-z]{2,6}-[A-Za-z0-9_-]{16,}|AIza[\w-]{30,}|ya29\.[\w-]{10,}|GOCSPX-[\w-]{10,}|"
    r"xox[a-z]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}|SG\.[\w-]{10,}\.[\w-]{10,}|hf_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{16,}|"
    r"pypi-[\w-]{16,}|do[a-z]_v1_[a-f0-9]{16,}|whsec_[\w+/=]{10,}|shp[a-z]{2}_[a-fA-F0-9]{16,}|sq0[a-z]{3}-[\w-]{16,}|EAA[A-Za-z0-9]{20,}|"
    r"key-[a-f0-9]{16,}|\d{8,11}:[\w-]{30,})(?![A-Za-z0-9])")
_AUTH = re.compile(r"(?i)\b((?:basic|bearer|digest|negotiate|token|apikey)[ \t]+)([A-Za-z0-9._~+/=:-]{6,})")
_HEADER = re.compile(r"(?i)((?<![\w])(?:proxy-)?authorization\b(?:\\*[\"'])?\s*[:=,]\s*(?:[bf]?\\*[\"'])?)([^\r\n\"'\\]{3,})")
_COOKIE = re.compile(r"(?i)((?<![\w])(?:set-)?cookie2?\b(?:\\*[\"'])?\s*[:=,]\s*(?:[bf]?\\*[\"'])?)([^\r\n\"'\\]*=[^\r\n\"'\\]*)")
_X_HEADER = re.compile(r"(?i)((?<![\w-])x-[\w-]*(?:key|token|auth|secret|session|signature)[\w-]*(?:\\*[\"'])?\s*[:=,]\s*(?:\\*[\"'])?)([^\s\"'\\,;<>]{3,})")
_CURL_USER = re.compile(r"((?<!\S)(?:-u|--user|--proxy-user|-U)[ \t=]*[\"']?)([^\s\"':<>]+:[^\s\"'<>]*)")
_CURL_COOKIE = re.compile(r"((?<!\S)(?:-b|--cookie)[ \t=]+)([\"'][^\"']*=[^\"']*[\"']|[^\s\"'<>]+=\S+)")
_SHORT_PASS = re.compile(r"(\b(?:sshpass|mysql|mysqldump|mysqladmin|mariadb|sqlcmd|redis-cli|7z|unzip|zip)\b[^\n|;&]*?\s-(?:p|P|a)[ \t]*[\"']?)([^\s\"'<>-][^\s\"'<>]*)")
_SUDO = re.compile(r"(\b(?:echo|printf)\s+(?:-\w+\s+)*[\"']?)([^\s\"'|]+)(?=[\"']?\s*\|\s*(?:sudo|su|docker login|passwd|openssl|gpg)\b)")
_NETRC = re.compile(r"(?i)(\blogin\s+)(\S+)(\s+password\s+)(\S+)")
_XML = re.compile(r"<([A-Za-z_][\w:.-]*)(\s[^<>]*)?>([^<>]{1,2000})</")
_INPUT = re.compile(r"(?i)(<input\b[^>]*?\bvalue\s*=\s*\\*[\"'])([^\"'<>\\]+)")
_RUN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{20,}(?![A-Za-z0-9])")
_RUN_LONG = re.compile(r"(?<![\w-])[\w-]{32,}(?![\w-])")
_HEX = re.compile(r"(?<![A-Za-z0-9])(?:0x)?[0-9a-fA-F]{32,}(?![A-Za-z0-9])")
_UUID = re.compile(r"(?i)(?<![A-Za-z0-9])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![A-Za-z0-9])")
_B64 = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/=])")
_LINK = re.compile(r"(/(?:s|carts|checkout)/)[A-Za-z0-9_-]{16,}")
_EMAIL = re.compile(r"(?i)(?<![\w.+%-])[\w.+%-]*[\w+-](?:@|%40)(?:[\w-]+\.)+[a-z]{2,24}(?![\w-])")
_EMAIL_WORDS = re.compile(r"(?i)(?<![\w.+-])[\w.+-]{1,64}\s*(?:\[at\]|\(at\)|\{at\})\s*[\w-]+(?:(?:\.|\s*[\[({]dot[\])}]\s*)[\w-]+)*")
_DATE = re.compile(r"[\d_-]+(?:T[\d-]*Z?)?|\d+(?:mm|cm|kg|ms|min|sec|rows|px|k|m|h|d|s|x)?", re.I)
_AT_HOST = re.compile(r"(?<![\w.@/-])[\w.-]{2,64}@[A-Za-z0-9][\w.-]*(?=:|/|\s|$)")
_PHONE = re.compile(r"(?<![\w+.])(?:\+|00)[1-9](?:[ ().\-/\u00a0]{0,2}\d){7,14}(?!\d)")
_PHONE_US = re.compile(r"(?<![\w.-])(?:1[ .-])?\(?[2-9]\d{2}\)?[ .-]\d{3}[ .-]\d{4}(?![\d.-]?\d)")
_PHONE_NAMED = re.compile(r"(?i)((?:phone|telephone|telefon|tel|mobile|handy|whatsapp|fax)(?:[_ -]?(?:number|no|nr))?\.?(?:\\*[\"'])?\s*[:=]?\s*(?:\\*[\"'])?)"
                          r"(\+?\(?\d(?:[ ()./-]{0,2}\d){5,14})(?!\d)")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?(?![A-Za-z0-9])")
_CARD = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-]|\.\d)")
_SSN = re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")
_IP4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)")
_IP6 = re.compile(r"(?i)(?<![\w:.])(?=[0-9a-f:]*:[0-9a-f:]*:)[0-9a-f:]{6,45}(?![\w:])")
_MAC = re.compile(r"(?i)(?<![\w:-])[0-9a-f]{2}(?:([:-])[0-9a-f]{2})(?:\1[0-9a-f]{2}){4}(?![\w:-])")
_URL = re.compile(r"(?i)(?<![A-Za-z0-9])([a-z][a-z0-9+.-]{1,20}:(?:\\?/){2})([^\s\"'`<>]*(?:<[a-z ]+>[^\s\"'`<>]*)*)")
_QUERY = re.compile(r"([?&;](?:amp;)?[\w.\[\]%-]+=)([^&;#\s\"'`<>\\]+)")
_SLASH = r"(?:\\+|/|%2[Ff]|%5[Cc])"
_USER_DIR = re.compile(r"(?i)((?:/|%2F)(?:home|users|export/home|var/home|run/media|media|run/user|volumes|var/mail)" + _SLASH + r")([^\\/\"'`\s:;,<>|%)\]]+)")
_USER_DIR_WIN = re.compile(r"(?i)((?:(?<![A-Za-z])[a-z]:|/mnt/[a-z]|/cygdrive/[a-z]|(?<![\w.])/[a-z])" + _SLASH + r"(?:users|documents and settings)" + _SLASH
                           + r")([^\\/\"'`\r\n:;,<>|%]{1,64}?(?=" + _SLASH + r"|[\"'`])|[^\\/\"'`\s:;,<>|%]+)")
_UNC = re.compile(r"(?<![\\\w:/])(\\\\(?:\\\\)?)([A-Za-z0-9][\w.$-]*)(?=\\)")
_FILE_HOST = re.compile(r"(?i)(\bfile:(?:\\?/){2})([A-Za-z0-9][\w.-]*)(?=\\?/)")
_TILDE = re.compile(r"(?<![\w/.~])~([A-Za-z_][\w.-]*)(?=/)")
_DASHED = re.compile(r"(?i)(?<![\w-])-(home|users)-([a-z0-9_.]+)-")
_GENERIC = {"public", "shared", "default", "all users", "user", "users", "home"}


def _digits(v: str) -> int:
    return sum(c.isdigit() for c in v)


def _random(m: re.Match) -> str:
    v = m[0]
    lower, upper, n = any(c.islower() for c in v), any(c.isupper() for c in v), _digits(v)
    return SECRET if lower and upper and n >= 2 or len(v) >= 24 and (lower or upper) and n >= 4 or len(v) >= 40 and n and lower and upper else v


def _random_long(m: re.Match) -> str:
    v = m[0]
    words = re.split(r"[_-]+", v)
    if len(words) >= 3 and all(w.isdigit() or not _digits(w) for w in words):
        return v                                       # (words and dates with dashes between them)
    return SECRET if any(c.islower() for c in v) and any(c.isupper() for c in v) and _digits(v) else v


def _b64(m: re.Match) -> str:
    v = m[0]
    if v.count("/") > len(v) / 12 and "+" not in v and not v.endswith("="):
        return v                                       # (a path)
    return SECRET if any(c.islower() for c in v) and any(c.isupper() for c in v) and (_digits(v) or v.endswith("=") or "+" in v) else v


def _luhn(m: re.Match) -> str:
    d = [int(c) for c in m[0] if c.isdigit()]
    total = sum(x if i % 2 == 0 else (x * 2 - 9 if x > 4 else x * 2) for i, x in enumerate(reversed(d)))
    return m[0] if total % 10 or len(set(d)) < 2 else "<card number>"


def _iban(m: re.Match) -> str:
    v = m[0].replace(" ", "")
    for cut in range(len(v), 14, -1):                  # (the next word may have come along)
        n = "".join(str(int(c, 36)) for c in v[4:cut] + v[:4])
        if int(n) % 97 == 1:
            return "<account number>"
    return m[0]


def _ip(m: re.Match) -> str:
    try:
        ip = ipaddress.ip_address(m[0])
    except ValueError:
        return m[0]
    return "<ip address>" if ip.is_global else m[0]


def _keep_who(m: re.Match) -> str:
    who = m[2].rstrip(".")
    return m[0] if who.lower() in _GENERIC or who.startswith("<") else f"{m[1]}<user>{m[2][len(who):]}"


def _url(code: bool) -> Callable[[re.Match], str]:
    def one(m: re.Match) -> str:
        scheme, rest = m[1], m[2]
        head = re.split(r"[/?#]", rest, maxsplit=1)[0]
        if "@" in head:
            cut = head.rfind("@")
            if head[:cut] != "<login>":
                rest = "<login>" + rest[cut:]
        else:                                          # a password with a slash in it
            odd = re.match(r"[^/:@<>]+:[^@<>]*@", rest)
            if odd:
                rest = "<login>@" + rest[odd.end():]
        low = rest.lower()
        if "hook" in low.partition("?")[0]:             # an address that is a password: whoever has it can post there
            host, slash, _ = rest.partition("/")
            return f"{scheme}{host}{slash}{SECRET if slash else ''}"
        path, mark, query = rest.partition("?")
        if not code and "#" in (query if mark else path):
            if mark:
                query = query.partition("#")[0]
            else:
                path = path.partition("#")[0]

        def segment(s: re.Match) -> str:
            v = s[0]
            return SECRET if len(v) >= 16 and any(c.islower() for c in v) and any(c.isupper() for c in v) and _digits(v) else v
        host, slash, tail = path.partition("/")
        path = host + slash + re.sub(r"[^/<>]+", segment, tail)

        def value(q: re.Match) -> str:
            if not code:
                return q[1] + VALUE
            name, v = q[1].strip("?&;=").removeprefix("amp;"), q[2]
            odd = len(v) >= 8 and _classes(v) >= 2 and not re.fullmatch(r"[\d.,:T+-]+|\{.*|%[sd]", v)
            return q[1] + (VALUE if odd or kind_of(name) and not v.startswith(("{", "$")) else v)
        return scheme + path + (_QUERY.sub(value, mark + query) if mark else "")
    return one


def _tag(m: re.Match) -> str:
    v = m[3]
    kind = kind_of(m[1].rpartition(":")[2])
    return m[0] if not kind or not _secret_value(kind, m[1], v.strip(), True, False) else m[0][:m.start(3) - m.start()] + SECRET + "</"


# ---------------------------------------------------------------------------------------------------------------------
# the member's own
# ---------------------------------------------------------------------------------------------------------------------

_COMMON = {"user", "admin", "root", "administrator", "ubuntu", "debian", "runner", "home", "test", "guest", "localhost", "none", "default", "main", "null",
           "true", "false", "desktop", "laptop", "computer"}


def _folder(path: str) -> str:
    """A folder in every way it is written: slashes of both kinds, doubled, encoded; C: as /c and /mnt/c."""
    parts = [p for p in re.split(r"[\\/]+", path) if p]
    drive = re.fullmatch(r"([A-Za-z]):", parts[0]) if parts else None
    if len(parts) < (3 if drive else 1) or len(path) < 5:
        return ""
    names = [f"(?:{re.escape(p)}|{re.escape(quote(p))})" for p in parts[1 if drive else 0:]]
    head = rf"(?:{drive[1]}(?::|%3[Aa])|/mnt/{drive[1]}|/cygdrive/{drive[1]}|(?<![\w.])/{drive[1]}){_SLASH}" if drive else _SLASH
    return head + _SLASH.join(names) + r"(?![\w-])"


def _ways(value: str) -> Iterable[str]:
    """A secret as it stands in an address, in JSON, in a header, in a command and in a page."""
    yield value
    page = html.escape(value)
    before = lambda chars, mark: re.sub(f"([{chars}])", lambda m: mark + m[1], value)                    # noqa: E731
    typed = {html.escape(value, quote=False), page, page.replace("&#x27;", "&#39;"), page.replace("&#x27;", "&apos;"),
             page.replace("&#x27;", "&#39;").replace("&quot;", "&#34;"), html.escape(json.dumps(value)[1:-1]),
             value.replace("'", "'\\''"), value.replace("'", "'\"'\"'"), value.replace("'", "''"),           # in '…'; '' is PowerShell's
             before(r"\\'", "\\"), value.replace('"', '""'),                                             # in a program's '…'; in a table or PowerShell's "…"
             before(r'\\"$`', "\\"), before(r'\\"$`!', "\\"), before(r'`"$', "`"),                         # in "…"
             before(r"^\w@%+=:,./-", "\\"), before(r"\s\\\"'$`!&|;<>(){}\[\]*?^,", "\\"), before(r'\^&|<>()"', "^")}   # without quotes; ^ is cmd's
    yield json.dumps(value, ensure_ascii=False)[1:-1].replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    yield from (x for w in typed for x in (w, json.dumps(w)[1:-1], json.dumps(w, ensure_ascii=False)[1:-1]))
    yield from (quote(value, safe=""), quote_plus(value), json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1])
    if len(value) >= 6:
        raw = value.encode()
        yield from (base64.b64encode(raw).decode().rstrip("="), base64.urlsafe_b64encode(raw).decode().rstrip("="), raw.hex())
    lines = [x.strip() for x in value.splitlines()]
    if len(lines) > 1:
        yield from (x for x in lines if len(x) >= 8)


class Masker:
    """`values`: the member's secrets, exactly. `folders`: {folder: what stands there instead}. `names`: accounts and
    computers. `find`: the app's own check, text -> [{kind, start, end}]. `counts`: how much was taken out, by kind."""

    def __init__(self, values: Iterable[str] = (), folders: dict[str, str] | None = None, names: Iterable[str] = (),
                 find: Callable[[str], list[dict]] | None = None):
        ways = {w for v in values if isinstance(v, str) and len(v.strip()) >= 4 for w in _ways(v.strip()) if len(w) >= 4}
        whole = sorted((w for w in ways if len(w) >= 16 or not w.isalnum()), key=len, reverse=True)
        words = sorted((w for w in ways if len(w) < 16 and w.isalnum()), key=len, reverse=True)
        self._values = [re.compile("|".join(map(re.escape, x))) for x in (whole[i:i + 200] for i in range(0, len(whole), 200))]
        # (a short one only as a word of its own; with a digit in it also inside a longer one)
        self._values += [re.compile("|".join(re.escape(w) if _digits(w) and not w.isdigit() and len(w) >= 6
                                             else rf"(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])" for w in x))
                         for x in (words[i:i + 200] for i in range(0, len(words), 200))]
        self._long = [w for w in ways if len(w) >= 12]
        given = sorted((folders or {}).items(), key=lambda x: len(x[0]), reverse=True)
        self._folders = [(re.compile(p, re.I), mark) for path, mark in given if (p := _folder(path))]
        kept = sorted({n.strip() for n in names if isinstance(n, str) and len(n.strip()) >= 4 and n.strip().lower() not in _COMMON}, key=len, reverse=True)
        self._names = re.compile(r"(?<![A-Za-z0-9<])(?:" + "|".join(map(re.escape, kept)) + r")(?![A-Za-z0-9>])", re.I) if kept else None
        self._find = find
        self.counts: dict[str, int] = {}

    def _sub(self, kind: str, rx: re.Pattern, to: Any, s: str) -> str:
        n = 0

        def one(m: re.Match) -> str:
            nonlocal n
            got = to(m) if callable(to) else to
            n += got != m[0]
            return got
        s = rx.sub(one, s)
        if n:
            self.counts[kind] = self.counts.get(kind, 0) + n
        return s

    def _changed(self, kind: str, was: str, now: str) -> str:
        if now != was:
            self.counts[kind] = self.counts.get(kind, 0) + max(1, now.count(SECRET) - was.count(SECRET))
        return now

    def _cut_value(self, s: str) -> str:
        """The app cuts long texts: the first part of a secret may stand at the cut."""
        for end in {len(s), *(m.start() for m in re.finditer(r"\n?… \[", s))}:
            for w in self._long:
                for n in range(min(len(w) - 1, end), 7, -1):
                    if s.endswith(w[:n], 0, end):
                        s = self._changed("secret", s, s[:end - n] + SECRET + s[end:])
                        return self._cut_value(s)
        return s

    def _pass(self, s: str, code: bool) -> str:
        after = lambda m: m[1] + (m[2] if _empty(m[2]) else SECRET)                 # noqa: E731
        quiet = lambda m: m[1] + (m[2] if _empty(m[2]) or _ENV_READ.match(m[2]) or code and _EXPRESSION.match(m[2]) else SECRET)   # noqa: E731
        for rx in self._values:
            s = self._sub("secret", rx, SECRET, s)
        s = self._cut_value(s)
        for rx in (_PEM, _PUTTY, _JWT):
            s = self._sub("secret", rx, SECRET, s)
        for rx, mark in self._folders:
            s = self._sub("path", rx, mark, s)
        s = self._sub("path", _USER_DIR, _keep_who, s)
        s = self._sub("path", _USER_DIR_WIN, _keep_who, s)
        s = self._sub("path", _UNC, lambda m: m[1] + "<computer>", s)
        s = self._sub("path", _FILE_HOST, lambda m: m[1] + "<computer>", s)
        s = self._sub("path", _TILDE, "~<user>", s)
        s = self._sub("path", _DASHED, lambda m: f"-{m[1]}-<user>-", s)
        s = self._sub("address", _URL, _url(code), s)
        s = self._sub("address", _QUERY, lambda m: m[1] + (VALUE if kind_of(m[1].strip("?&;=")) else m[2]) if not m[2].startswith(("{", "$")) else m[0], s)
        for rx, to in ((_KEYS_RX, SECRET), (_HEADER, after), (_COOKIE, after), (_X_HEADER, quiet), (_CURL_USER, after), (_CURL_COOKIE, after),
                       (_SHORT_PASS, after), (_SUDO, after), (_NETRC, lambda m: f"{m[1]}<user>{m[3]}{SECRET}"), (_XML, _tag),
                       (_AUTH, lambda m: m[1] + (SECRET if _digits(m[2]) or _classes(m[2]) >= 2 and len(m[2]) >= 12 else m[2])),
                       (_INPUT, lambda m: m[0] if not _HINTS.search(m[1]) or _empty(m[2]) else m[1] + SECRET), (_LINK, lambda m: m[1] + SECRET)):
            s = self._sub("secret", rx, to, s)
        s = self._changed("secret", s, _calls(s))
        s = self._changed("secret", s, _apart(s, code))
        s = self._changed("secret", s, _pairs(s, code))
        for rx, to in ((_UUID, "<id>"), (_HEX, lambda m: SECRET if not m[0].isdigit() else m[0]), (_RUN, _random), (_RUN_LONG, _random_long), (_B64, _b64)):
            s = self._sub("secret", rx, to, s)
        s = self._sub("email", _EMAIL, "<email>", s)
        s = self._sub("email", _EMAIL_WORDS, "<email>", s)
        s = self._sub("account", _AT_HOST, lambda m: "<user>@" + m[0].partition("@")[2], s)
        s = self._sub("bank", _IBAN, _iban, s)
        s = self._sub("bank", _CARD, _luhn, s)
        for rx in (_PHONE, _PHONE_US):
            s = self._sub("phone", rx, "<phone>", s)
        s = self._sub("phone", _PHONE_NAMED, lambda m: m[1] + "<phone>", s)
        s = self._sub("person", _SSN, "<id number>", s)
        s = self._sub("address", _MAC, "<device>", s)
        s = self._sub("address", _IP4, _ip, s)
        s = self._sub("address", _IP6, _ip, s)
        if self._names:
            s = self._sub("name", self._names, "<name>", s)
        return self._app(s, code)

    def _app(self, s: str, code: bool) -> str:
        """The app's own check, which knows shapes this one may not."""
        hits = self._find(s) if self._find else []
        for h in sorted(hits, key=lambda x: x["start"], reverse=True):
            if code and h["kind"] == "password":
                continue                               # (it takes the expression after `token =` for a value; _pairs reads code)
            s = self._changed("secret", s, s[:h["start"]] + SECRET + s[h["end"]:])
        return s

    def text(self, s: str, code: bool = False) -> str:
        """`s` without all this. Masked again until nothing changes: what one rule takes out can show the next its place."""
        for _ in range(ROUNDS):
            was, s = s, self._pass(s, code)
            if s == was:
                return s
        raise CannotMask("a text did not come to rest")

    def named(self, name: str, value: str) -> str:
        """A text that stands under a name, such as a field's."""
        kind = kind_of(name)
        if kind and _secret_value(kind, name, value, True, False):
            self.counts["secret"] = self.counts.get("secret", 0) + 1
            return SECRET
        return self.text(value)

    def obj(self, v: Any, code: bool = False) -> Any:
        """The same for everything in a JSON value; the name of a field says what its text is."""
        if isinstance(v, str):
            return self.text(v, code)
        if isinstance(v, (list, tuple)):
            return [self.obj(x, code) for x in v]
        if isinstance(v, dict):
            return {self.text(str(k)): self.named(str(k), x) if isinstance(x, str) and not code else self.obj(x, code) for k, x in v.items()}
        return v

    def file(self, source: str, language: str) -> str | None:
        """A program, or None when it cannot be read well enough to be safe."""
        if "\x00" in source or max(map(len, source.splitlines()), default=0) > LINE_MAX and language != "python":
            return None
        if language == "python":
            had, source = source.count(SECRET), _python(source)
            if source is None or max(map(len, source.splitlines()), default=0) > LINE_MAX:
                return None
            if (n := source.count(SECRET) - had) > 0:
                self.counts["secret"] = self.counts.get("secret", 0) + n
        elif _table(source.splitlines()):
            return None
        return self.text(source, code=language != "shell")


def _table(lines: list[str]) -> bool:
    """More than LITERAL_MAX lines in a row that hold values, not code."""
    run = 0
    for x in lines:
        x = x.strip()
        if x:
            data = x[0] in "\"'0123456789" or x[0] in "{[(" and len(x) > 2 or len(re.findall(r"[,;|\t]", x)) >= 2 and not re.search(r"[({=]", x)
            run = run + 1 if data else 0
            if run > LITERAL_MAX:
                return True
    return False


# ---------------------------------------------------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------------------------------------------------

def _names_of(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return [str(node.slice.value)]
    return []


def _given(tree: ast.AST) -> Iterable[tuple[str, ast.AST]]:
    """(name, expression) of everything that gets a name in a program."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, (ast.Tuple, ast.List)) and isinstance(n.value, (ast.Tuple, ast.List)) and len(t.elts) == len(n.value.elts):
                    yield from ((x, v) for a, v in zip(t.elts, n.value.elts) for x in _names_of(a))
                else:
                    yield from ((x, n.value) for x in _names_of(t))
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr, ast.AugAssign)) and n.value is not None:
            yield from ((x, n.value) for x in _names_of(n.target))
        elif isinstance(n, ast.keyword) and n.arg:
            yield n.arg, n.value
        elif isinstance(n, ast.Dict):
            yield from ((str(k.value), v) for k, v in zip(n.keys, n.values) if isinstance(k, ast.Constant))
        elif isinstance(n, ast.Compare):
            for other in n.comparators:
                yield from ((x, other) for x in _names_of(n.left))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = n.args
            flat = [*a.posonlyargs, *a.args]
            yield from ((x.arg, v) for x, v in zip(flat[len(flat) - len(a.defaults):], a.defaults))
            yield from ((x.arg, v) for x, v in zip(a.kwonlyargs, a.kw_defaults) if v is not None)


def _texts(node: ast.AST) -> Iterable[ast.AST]:
    """The strings an expression is made of; not those that say where to look something up."""
    if isinstance(node, ast.JoinedStr):
        if any(isinstance(x, ast.Constant) and len(str(x.value)) > 7 for x in node.values):
            yield node
    elif isinstance(node, ast.Constant):
        if isinstance(node.value, (str, bytes)) or type(node.value) is int:
            yield node
    elif isinstance(node, ast.Call):
        name = (_names_of(node.func) or [""])[0]
        yield from (t for x in (node.args[1:] if name in ("get", "getenv", "pop", "setdefault") else node.args) for t in _texts(x))
        if isinstance(node.func, ast.Attribute):
            yield from _texts(node.func.value)
    elif isinstance(node, (ast.BinOp, ast.BoolOp, ast.IfExp, ast.Tuple, ast.List, ast.Set, ast.Starred, ast.Await)):
        for x in ast.iter_child_nodes(node):
            yield from _texts(x)
    elif isinstance(node, ast.Dict):
        for x in node.values:
            yield from _texts(x)


def _python(source: str) -> str | None:
    """`source` without the tables and long texts in it, and without the strings its secrets are made of."""
    source = source.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").replace("\f", " ")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
        cuts = _cuts(tree)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    lines = source.encode().split(b"\n")
    starts, at = [], 0
    for x in lines:
        starts.append(at)
        at += len(x) + 1
    raw, out, done = source.encode(), [], 0
    for a, b, words in sorted((starts[n.lineno - 1] + n.col_offset, starts[n.end_lineno - 1] + n.end_col_offset, w) for n, w in cuts):
        if a >= done:
            out += [raw[done:a], words.encode()]
            done = b
    return b"".join([*out, raw[done:]]).decode()


def _cuts(tree: ast.AST) -> list[tuple[ast.AST, str]]:
    cuts, inside = [], {id(x) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for x in ast.walk(n) if x is not n}
    for n in ast.walk(tree):
        if id(n) in inside:
            continue
        if isinstance(n, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
            many = sum(isinstance(x, ast.Constant) for x in ast.walk(n))
            if many > LITERAL_MAX:
                cuts.append((n, f'"<{many} values left out>"'))
        elif isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)):
            v = n.value if isinstance(n.value, str) else n.value.decode("latin-1")
            if len(v) > STRING_MAX or _table(v.splitlines()):
                cuts.append((n, f'"<text of {len(v)} characters left out>"'))
    for name, node in _given(tree):
        kind = kind_of(name)
        if not kind:
            continue
        for t in _texts(node):
            if id(t) in inside:
                continue
            if isinstance(t, ast.JoinedStr):
                if kind in ("strong", "weak"):
                    cuts.append((t, f'"{SECRET}"'))
            elif isinstance(t.value, int):
                if kind == "strong" and t.value > 999:
                    cuts.append((t, f'"{SECRET}"'))
            else:
                v = t.value if isinstance(t.value, str) else t.value.decode("latin-1")
                split = t is not node and kind in ("strong", "weak") and len(v) >= 6 and not _empty(v) and " " not in v
                if split or _secret_value(kind, name, v, True, True):
                    cuts.append((t, f'"{SECRET}"' if isinstance(t.value, str) else f'b"{SECRET}"'))
    return cuts


# ---------------------------------------------------------------------------------------------------------------------
# what this computer knows
# ---------------------------------------------------------------------------------------------------------------------

def _here() -> list[str]:
    """The member's name on this computer, and the computer's."""
    import getpass
    import socket
    out = [socket.gethostname(), socket.gethostname().partition(".")[0]]
    try:
        out.append(getpass.getuser())
    except (OSError, KeyError, ImportError):
        pass
    if sys.platform != "win32":
        import os
        import pwd
        try:
            out.append(pwd.getpwuid(os.getuid()).pw_gecos.partition(",")[0])
        except KeyError:
            pass
    return out


def _details() -> tuple[list[str], list[str]]:
    """What "Company details & documents" holds: (numbers, birth dates and registrations' passwords, names and addresses).
    CannotMask when one cannot be read: the app's own lists leave such a one out."""
    from bizbuilder import db, identity, registration_records
    have = [identity._stored(r["id"]) for r in db.q("SELECT id FROM identity_profiles")]
    if any(not isinstance(v, str) for h in have for v in h.values()):
        raise CannotMask("the company details cannot be read")
    # (a country or a state says little about who it is, and "California" stands in many a market's text)
    broad = {"country", "home_country", "region", "home_region", "nationality", "entity_type", "job_title"}
    people = [v for h in have for k, v in h.items() if k not in broad]
    people += [f"{h['first_name']} {h['last_name']}" for h in have if h.get("first_name") and h.get("last_name")]
    passwords = [registration_records.password(r) for r in db.q("SELECT id, secret FROM registrations WHERE secret IS NOT NULL")]
    return [*identity.secret_values(), *identity.birth_values(), *passwords], people


def from_app(extra: Iterable[str] = (), folders: dict[str, str] | None = None) -> Masker:
    """The masker with the member's own secrets and names. CannotMask when any of them cannot be read."""
    import pathlib
    try:
        from bizbuilder import account, app_access, cloud_browser, config, db, secretscan, support, vault

        from . import shared, unjailed
        rows = db.q("SELECT name, username, secret, notes FROM vault")
        if any(r["secret"] for r in rows) and not config.VAULT_KEY_FILE.exists():
            raise CannotMask("the Vault's key is not there")
        values = [*support._secret_values(), *cloud_browser.secret_values(), *shared.gateway_secrets().values(), *unjailed.secrets(),
                  account.p34_key(), account.byok_key(), *extra]
        for r in rows:
            v = vault.secret(r["name"]) if r["secret"] else ""
            if r["secret"] and not v:
                raise CannotMask("an entry of the Vault cannot be read")
            values += [v, *(x for x in str(r["notes"] or "").split() if len(x) >= 8 and _classes(x) >= 2)]
        ours, people = _details()
        values += ours
        names = [r["username"] for r in rows] + [app_access.known_owner_name(), *_here(), *people]
        if db.q1("SELECT 1 FROM sqlite_master WHERE type='table' AND name='browser_link_devices'"):
            names += [r["name"] for r in db.q("SELECT name FROM browser_link_devices")]
        places: dict[str, str] = {}
        for p, mark in ((pathlib.Path.home(), "<home>"), (config.WORKDIR, "<businesses>"), (config.HOME, "<app>")):
            places.update({str(p): mark, str(pathlib.Path(p).resolve()): mark})
        values = [v for v in values if v]
        return Masker(values, {**places, **(folders or {})}, [n for n in names if n], lambda t: secretscan.find(t, values=[]))
    except CannotMask:
        raise
    except Exception as e:  # noqa: BLE001 - whatever it is, a secret may be missing from the list
        raise CannotMask(f"the app's secrets cannot be read ({type(e).__name__})") from None
