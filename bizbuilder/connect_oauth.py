from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import pathlib
import re
import secrets
import time
import urllib.parse
from typing import Any, Callable, Iterable

import httpx

from . import psl, websearch

TIMEOUT_S = 10.0
DEADLINE_S = 20.0
DISCOVER_S = 30.0
ANSWER_MAX = 256 * 1024
CARD_MAX = 8000
TEXT_MAX = 300
WAYS = ("key", "client", "code")
AUTH = ("basic", "body", "none")
ACCESS_S = 3600
ACCESS_MAX_S = 400 * 86400
KNOWN_NO = ("invalid_grant", "invalid_client", "invalid_request", "invalid_scope", "unauthorized_client", "unsupported_grant_type",
            "access_denied", "temporarily_unavailable")
DEAD = ("invalid_grant",)

URLS = ("authorize", "token", "refresh", "revoke", "register", "issuer")
FIELDS: dict[str, type | tuple[type, ...]] = {
    "way": str, **{u: str for u in URLS}, "scopes": list, "scope_sep": str, "pkce": bool, "auth": str, "json": bool,
    "authorize_params": dict, "token_params": dict, "refresh_params": dict, "names": dict, "code_param": str,
    "fragment": str, "redirect_name": str, "answer": dict, "keep": list, "headers": dict, "test": str,
    "refresh_days": (int, float), "source": str, "published": str, "signs": bool, "account": str,
}
OURS = {"client_id", "client_secret", "redirect_uri", "state", "code", "code_challenge", "code_challenge_method",
        "code_verifier", "refresh_token", "client_assertion", "assertion", "request", "request_uri", "response_type",
        "response_mode", "grant_type", "scope", "scopes", "redirect_url", "return_to", "return_url", "callback", "callback_url",
        "id_token_hint", "login_hint"}
_OURS = {re.sub(r"[_\-]", "", x) for x in OURS}
NO_HEADERS = {"host", "cookie", "user-agent", "referer", "origin", "from", "via", "forwarded", "connection", "upgrade", "te",
              "expect", "transfer-encoding", "keep-alive", "trailer", "x-real-ip", "x-http-method-override", "x-http-method",
              "x-method-override"}
NO_HEADER_STARTS = ("x-forwarded-", "x-original-", "x-rewrite-", "content-", "proxy-", "sec-")
SECRET_FIELDS = ("client_secret", "refresh_token", "code")
_SAYS_SECRET = re.compile(r"(?i)secret|key|token|code|pass|sign|verif|grant")
_NO_ACCOUNT = re.compile(r"(?i)token|secret|key|code|pass|pwd|credential|private|(?<![a-z])(?:pin|otp|auth|sign)(?![a-z])")
_ACCOUNT = re.compile(r"(?i)(?:name|login|mail|title|id|user|account|shop|store|company|seller|handle|domain)$")
_NOT_ACCESS = re.compile(r"(?i)refresh|secret|id_?token")
RENAMES = {"client_id", "client_secret", "scope", "redirect_uri", "response_type", "code", "refresh_token"}
ANSWERS = {"access_token", "refresh_token", "expires_in", "refresh_expires_in", "scope"}
REFRESH_LIFE = ("refresh_token_expires_in", "refresh_expires_in", "x_refresh_token_expires_in")
FAMILIES: tuple[tuple[str, ...], ...] = (
    ("google.com", "googleapis.com", "youtube.com", "withgoogle.com"),
    ("microsoft.com", "microsoftonline.com", "live.com", "azure.com", "office.com"),
    ("shopify.com", "myshopify.com", "shopify.dev"),
    ("paypal.com", "paypalobjects.com"),
    ("squareup.com", "square.com"),
    ("walmart.com", "walmartapis.com"),
    ("facebook.com", "instagram.com", "meta.com", "threads.net", "fb.com"),
    ("tiktok.com", "tiktokapis.com", "tiktokglobalshop.com", "tiktokshop.com", "tiktok-shops.com"),
    ("x.com", "twitter.com"),
    ("intuit.com", "quickbooks.com"),
    ("salesforce.com", "force.com", "salesforceliveagent.com"),
    ("hubspot.com", "hubapi.com"),
    ("dropbox.com", "dropboxapi.com"),
    ("atlassian.com", "atlassian.net", "bitbucket.org"),
    ("shipstation.com", "shipengine.com", "auctane.com"),
    ("goshippo.com", "shippo.com"),
    ("etsy.com", "etsystatic.com"),
    ("ebay.com", "ebaystatic.com"),
)
SHARED = ("myshopify.com", "force.com", "atlassian.net", "script.google.com", "sites.google.com", "docs.google.com",
          "bitbucket.org", "etsystatic.com", "ebaystatic.com", "paypalobjects.com",
          "storage.googleapis.com", "commondatastorage.googleapis.com", "firebasestorage.googleapis.com", "lookerstudio.google.com",
          "datastudio.google.com", "gist.github.com", "cloudapp.azure.com", "inference.ml.azure.com", "database.azure.com",
          "cache.azure.com", "forms.office.com", "sway.office.com", "forms.microsoft.com", "customervoice.microsoft.com")
SHARED_LABELS = {"hooks", "hook", "webhook", "webhooks", "catch", "gist", "raw", "pages", "sites", "usercontent", "cdn", "static"}
WELL_KNOWN = ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration")
SPEAKS = ("", "www.", "api.", "auth.", "accounts.", "login.")

WORDS: dict[str, Any] = {
    "card": {
        "shape": "the description is one JSON object",
        "long": "the description is longer than {n} characters",
        "field": "“{k}” is no field of a description. The fields: {all}",
        "type": "“{k}” is not of the right kind ({want})",
        "way": "way: “key” (a key that stands on a page), “client” (a key pair a program swaps for short-lived keys) or "
               "“code” (an approval page)",
        "url": "{k}: “{v}” is no https address",
        "private": "{k}: {why}",
        "need": "{k}: missing. {why}",
        "foreign": "{k}: {host} does not belong to {site}. The app sends the keys only to the site itself. Does the site "
                   "publish this address about itself? Then give the address of that page as “published” (as in "
                   "https://{site}/.well-known/oauth-authorization-server)",
        "ours": "{k}: the app sets “{p}” itself",
        "param": "{k}: every value is a short text",
        "in_url": "{k}: “{p}” cannot stand in the address: the app sets it itself",
        "site": "{site} is no single website: many owners have pages under it. Name the exact one",
        "published": "published: the address of what the site publishes about its approval page, on the site's own host, as in "
                     "https://{site}/.well-known/oauth-authorization-server",
        "sent": "headers: “{h}” is not set by a description",
        "signs": "headers: ${{client_secret}} needs “signs”: true, for programs read the app's secret then",
        "auth": "auth: “basic” (the app's secret in a header), “body” (in the request) or “none” (the app has no secret)",
        "sep": "scope_sep: one character: a space, a comma or a plus",
        "scopes": "scopes: a list of the site's names for rights, at most 40",
        "secret": "{k}: this looks like a key or a secret. A description holds none: save it with `hcb connect secret`",
        "answer": "{k}: {known}",
        "header": "headers: a name and a short text each. ${{access}}, ${{client_id}} and ${{client_secret}} are filled in "
                  "by the app",
        "days": "refresh_days: from 1 to 4000",
        "account": "account: where the name of the account stands in the test's answer. Its last part is a name, a login, an e-mail, a "
                   "title or an id, never a key, a code or a secret",
        "names": "names: {k}: a plain name of a field (letters, digits, _ and -){more}",
        "names_more": ", which says that it is a secret, a key, a token or a code",
        "access": "answer: access_token is the short key that programs send, never the refresh key or a secret",
    },
    "need": {"authorize": "The address of the site's approval page", "token": "The address where the code is swapped for keys"},
    "dead": "{site} ended this approval: {why}",
    "refused": "{site} refused: {why}",
    "down": "{site} does not answer ({why})",
    "limited": "{site} asks to wait",
    "no_key": "{site} answered without a key",
    "wrong_key": "{site} gave its keys, but the description, or its small program, takes another value for the access key",
    "no_json": "{site} answered something that is no data ({status})",
    "status": "{status}",
    "headers": "a header that is not ours to set",
    "other_back": "it registered another return address than the one it was told",
    "issuer": "The answer did not come from {site}",
    "no_register": "{site} has no address where a program registers its own app",
    "no_metadata": "{site} publishes no description of its approval page at the usual addresses",
}


class Trouble(Exception):
    """A site's no."""

    def __init__(self, words: str, *, said: str = "", status: int = 0, retry_s: float | None = None) -> None:
        super().__init__(words)
        self.words, self.said, self.status, self.retry_s = words, said, status, retry_s


class Dead(Trouble):
    """The approval is over: nothing but a new one helps."""


class Refused(Trouble):
    """The site does not take this request: the card, the app or its rights are wrong."""


class Down(Trouble):
    """No answer that counts: the same request may pass later."""


class BadCard(ValueError):
    """What is wrong with a card, every point of it."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclasses.dataclass(frozen=True)
class Keys:
    """What a site gave."""

    access: str
    refresh: str
    expires: float | None
    refresh_expires: float | None = None
    scope: str = ""
    kept: dict = dataclasses.field(default_factory=dict)

    def __repr__(self) -> str:
        return f"Keys(expires={self.expires}, refresh={'yes' if self.refresh else 'no'})"



def cards() -> dict[str, dict]:
    """The cards the app ships with, by site."""
    global _cards
    if _cards is None:
        p = pathlib.Path(__file__).parent / "data" / "connect_sites.json"
        _cards = json.loads(p.read_text(encoding="utf-8"))["sites"]
    return _cards


_cards: dict[str, dict] | None = None


def family(host: str) -> tuple[str, ...]:
    """The registrable domains of the company that runs `host`: its own, and those FAMILIES names with it."""
    h = psl.canon_host(host)
    own = psl.etld1(h)
    for fam in FAMILIES:
        if any(_under(h, d) for d in fam):
            return fam
    return (own,) if own else ()


def _under(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def shared(host: str, site: str) -> bool:
    h, s = psl.canon_host(host), psl.canon_host(site)
    return h != s and any(_under(h, d) and not _under(s, d) for d in SHARED)


def belongs(url: str, site: str) -> bool:
    """This address is run by the company of `site` (never one where its customers run pages of their own, unless the site is that very host)."""
    h = psl.url_host(url)
    if h and h == psl.canon_host(site):
        return True
    if not h or any(_under(h, d) for d in SHARED) or SHARED_LABELS & set(h.split(".")[:-1]):
        return False
    return any(_under(h, d) for d in family(site))


def one_site(site: str) -> bool:
    h = psl.canon_host(site)
    return bool(h) and "." in h and psl.public_suffix(h) != h


def speaks(url: str, site: str) -> bool:
    """What this address says about the approval page is the site's own word: its well-known place, on a host of the site's own."""
    base, host = psl.etld1(psl.canon_host(site)), psl.url_host(url)
    return (_https(url) and not re.search(r"[%?#]", url) and _well_known(urllib.parse.urlsplit(url).path)
            and host in {psl.canon_host(site), *(p + base for p in SPEAKS)} and belongs(url, site))


def _well_known(path: str) -> bool:
    return any(path == w or path.startswith(w + "/") for w in WELL_KNOWN) and not {"", ".", ".."} & set(path.split("/")[1:])


def _ours(name: Any) -> bool:
    return re.sub(r"[_\-]", "", str(name).lower()) in _OURS


def bad_header(name: str) -> bool:
    n = str(name).lower()
    return n in NO_HEADERS or n.startswith(NO_HEADER_STARTS) or not re.fullmatch(r"[a-z0-9\-]{1,60}", n)


def _https(v: Any) -> bool:
    try:
        u = urllib.parse.urlsplit(str(v))
        return (u.scheme == "https" and bool(u.hostname) and "." in u.hostname and not u.username and not u.password
                and u.port in (None, 443) and not re.search(r"[\s\\<>\"'{}|^`]", str(v)) and len(str(v)) <= 500)
    except ValueError:
        return False


def _texts(d: Any, n: int = 20) -> bool:
    return (isinstance(d, dict) and len(d) <= n and all(isinstance(k, str) and re.fullmatch(r"[\w.\-\[\]]{1,60}", k)
            and isinstance(v, (str, int, bool)) and len(str(v)) <= 300 and str(v).isprintable() for k, v in d.items()))


def check(card: Any, site: str, *, published: dict | None = None, secret: Callable[[str], bool] | None = None) -> dict:
    """The card as the app uses it (only fields that say something), or BadCard with every point."""
    W = WORDS["card"]
    if isinstance(card, str):
        try:
            card = json.loads(card)
        except ValueError:
            raise BadCard([W["shape"]]) from None
    if not isinstance(card, dict):
        raise BadCard([W["shape"]])
    if len(json.dumps(card)) > CARD_MAX:
        raise BadCard([W["long"].format(n=CARD_MAX)])
    errs: list[str] = [] if one_site(site) else [W["site"].format(site=site)]
    out: dict = {}
    for k, v in card.items():
        if k not in FIELDS:
            errs.append(W["field"].format(k=str(k)[:40], all=", ".join(FIELDS)))
        elif v is None or v == "" or v == {} or v == []:
            continue
        elif not isinstance(v, FIELDS[k]) or (isinstance(v, bool) and FIELDS[k] is not bool):
            want = FIELDS[k]
            errs.append(W["type"].format(k=k, want=" or ".join(t.__name__ for t in (want if isinstance(want, tuple) else (want,)))))
        else:
            out[k] = v
    out.setdefault("way", "code")
    if out["way"] not in WAYS:
        errs.append(W["way"])
    named = _named(published or {}, str(out.get("published") or ""), site)
    for k in (*URLS, "test", "source", "published"):
        if k not in out:
            continue
        if not _https(out[k]):
            errs.append(W["url"].format(k=k, v=str(out[k])[:80]))
        elif why := websearch.private_address(out[k]):
            errs.append(W["private"].format(k=k, why=why))
        elif k == "published":
            if not speaks(out[k], site):
                errs.append(W["published"].format(site=site))
        elif k != "source" and not belongs(out[k], site) and named.get("token" if k == "refresh" else k) != out[k]:
            errs.append(W["foreign"].format(k=k, host=psl.url_host(out[k]), site=site))
        elif k != "source":
            errs += [W["in_url"].format(k=k, p=p) for p, _ in urllib.parse.parse_qsl(urllib.parse.urlsplit(out[k]).query, True) if _ours(p)]
    for k in {"code": ("authorize", "token"), "client": ("token",)}.get(out["way"], ()):
        if k not in out and not any(e.startswith(k + ":") for e in errs):
            errs.append(W["need"].format(k=k, why=WORDS["need"][k]))
    if out.get("auth", "body") not in AUTH:
        errs.append(W["auth"])
    if "scope_sep" in card and card["scope_sep"] not in (None, "") and out.get("scope_sep") not in (" ", ",", "+"):
        errs.append(W["sep"])
    sc = out.get("scopes") or []
    if len(sc) > 40 or not all(isinstance(s, str) and re.fullmatch(r"[\x21-\x7e]{1,200}", s) for s in sc):
        errs.append(W["scopes"])
    for k in ("authorize_params", "token_params", "refresh_params"):
        if k in out:
            if not _texts(out[k]):
                errs.append(W["param"].format(k=k))
            else:
                errs += [W["ours"].format(k=k, p=p) for p, v in out[k].items() if _ours(p) or p in (out.get("names") or {}).values()
                         or p == "prompt" and v == "none"]
    if "names" in out and not (_texts(out["names"]) and set(out["names"]) <= RENAMES):
        errs.append(W["answer"].format(k="names", known="the app's own names are " + ", ".join(sorted(RENAMES))))
    elif "names" in out:
        errs += [W["names"].format(k=k, more=W["names_more"] if k in SECRET_FIELDS else "") for k, v in out["names"].items()
                 if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{0,39}", str(v)) or k in SECRET_FIELDS and not _SAYS_SECRET.search(str(v))]
    if "answer" in out and not (_texts(out["answer"]) and set(out["answer"]) <= ANSWERS):
        errs.append(W["answer"].format(k="answer", known="where these stand in the site's answer: " + ", ".join(sorted(ANSWERS))))
    elif "answer" in out and _other_key(str(out["answer"].get("access_token", "")).split(".")):
        errs.append(W["access"])
    if "keep" in out and not (len(out["keep"]) <= 10 and all(
            isinstance(x, str) and re.fullmatch(r"[\w.\-]{1,60}", x) and not _NO_ACCOUNT.search(x)
            for x in out["keep"])):
        errs.append(W["answer"].format(k="keep", known="names of values in the answer that are no secret, at most 10"))
    if "headers" in out and not (_texts(out["headers"], 10) and all(re.fullmatch(r"[A-Za-z0-9\-]{1,60}", k) for k in out["headers"])
                                 and all(b in ("access", "client_id", "client_secret") for v in out["headers"].values()
                                         for b in re.findall(r"\$\{([^}]*)\}", str(v)))):
        errs.append(W["header"])
    elif "headers" in out:
        errs += [W["sent"].format(h=h) for h in out["headers"] if bad_header(h)]
        if not out.get("signs") and any("${client_secret}" in str(v) for v in out["headers"].values()):
            errs.append(W["signs"])
    for k in ("account", "code_param", "redirect_name", "fragment"):
        if k in out and not re.fullmatch(r"[\w.\-/]{1,200}", out[k]):
            errs.append(W["param"].format(k=k))
    if "account" in out and (_NO_ACCOUNT.search(out["account"]) or not _ACCOUNT.search(re.split(r"[./]", out["account"])[-1])):
        errs.append(W["account"])
    if "refresh_days" in out and not 1 <= float(out["refresh_days"]) <= 4000:
        errs.append(W["days"])
    if secret is not None:
        for k, v in out.items():
            flat = [str(x) for x in (v.values() if isinstance(v, dict) else v if isinstance(v, list) else [v])]
            if any(secret(re.sub(r"\$\{[^}]*\}", "", x)) for x in flat if k not in ("scopes",)):
                errs.append(W["secret"].format(k=k))
    if errs:
        raise BadCard(list(dict.fromkeys(errs)))
    return out


def _named(meta: dict, url: str, site: str) -> dict[str, str]:
    """The addresses a site's metadata names, by card field; nothing when it is not the site's own word, or speaks for another."""
    said = meta.get("issuer")
    if not meta or not speaks(url, site) or not isinstance(said, str) or not belongs(said, site):
        return {}
    return {k: meta[v] for k, v in _META.items() if k != "issuer" and isinstance(meta.get(v), str)}



def _transport() -> httpx.BaseTransport:
    """Public addresses only, connected to the very address that was checked (tests put a stand-in here)."""
    return websearch._PinnedTransport()


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, trust_env=False, transport=_transport(),
                        headers={"User-Agent": "BusinessBuilder/1.0", "Accept": "application/json"})


def _site(url: str) -> str:
    return psl.etld1(psl.url_host(url)) or psl.url_host(url)


def _send(method: str, url: str, **kw: Any) -> tuple[int, Any, httpx.Headers]:
    """One request: (status, the answer as data or text, its headers)."""
    site, until = _site(url), time.monotonic() + DEADLINE_S
    if any(bad_header(h) for h in kw.get("headers") or {}):
        raise Refused(WORDS["refused"].format(site=site, why=WORDS["headers"]))
    try:
        with _client() as c, c.stream(method, url, **kw) as r:
            raw = b""
            for chunk in r.iter_bytes():
                raw += chunk
                if len(raw) > ANSWER_MAX:
                    raw = raw[:ANSWER_MAX]
                    break
                if time.monotonic() > until:
                    raise httpx.ReadTimeout("the answer took too long")
            status, head = r.status_code, r.headers
    except websearch.PrivateAddress as e:
        raise Refused(WORDS["refused"].format(site=site, why=str(e))) from None
    except httpx.HTTPError as e:
        raise Down(WORDS["down"].format(site=site, why=type(e).__name__)) from None
    text = raw.decode("utf-8", "replace")
    if status == 429 or status >= 500:
        wait = head.get("retry-after", "")
        w = WORDS["limited"].format(site=site) if status == 429 else WORDS["down"].format(site=site, why=status)
        raise Down(w, status=status, retry_s=min(float(wait), 86400.0) if re.fullmatch(r"\d{1,6}", wait) else None)
    try:
        got: Any = json.loads(text)
    except ValueError:
        got = text
        if "form-urlencoded" in head.get("content-type", ""):
            got = dict(urllib.parse.parse_qsl(text)) or text
    return status, got, head


def holds(text: str, values: Iterable[str]) -> bool:
    """This text has one of the values in it, or a piece of one, in any of the forms a site may give it back."""
    low = str(text).lower()
    for v in values:
        v = str(v or "")
        if len(v) < 6:
            continue
        raw = v.encode()
        for form in (v, urllib.parse.quote(v, safe=""), raw.hex(), base64.b64encode(raw).decode().rstrip("="),
                     base64.urlsafe_b64encode(raw).decode().rstrip("=")):
            f, n = form.lower(), min(8, len(form))
            if any(f[k:k + n] in low for k in range(len(f) - n + 1)):
                return True
    return False


def said(got: Any, mask: Iterable[str] = ()) -> tuple[str, str]:
    """(the site's error word, its sentence), short; a text with a value of ours in it, or a piece of one, is not repeated."""
    word = text = ""
    if isinstance(got, dict):
        e = got.get("error")
        if isinstance(e, dict):
            word, text = str(e.get("code") or e.get("type") or ""), str(e.get("message") or e.get("description") or "")
        else:
            word = str(e or got.get("errorId") or got.get("code") or "")
            text = str(got.get("error_description") or got.get("message") or got.get("detail") or got.get("errors") or "")
    elif isinstance(got, str) and "<" not in got[:200]:
        text = got
    mask = [m for m in mask if m]
    word, text = (("" if holds(x, mask) else re.sub(r"[A-Za-z0-9_\-.~+/=]{40,}", "••••", " ".join(x.split()))) for x in (word, text))
    return re.sub(r"[^\w.\-]", "", word)[:60], text[:TEXT_MAX]


def _no(status: int, got: Any, site: str, mask: Iterable[str]) -> Trouble:
    """Which error a refusal is."""
    word, text = said(got, mask)
    why = " · ".join(x for x in (word, text) if x) or WORDS["status"].format(status=status)
    if word in DEAD:
        return Dead(WORDS["dead"].format(site=site, why=why), said=word, status=status)
    return Refused(WORDS["refused"].format(site=site, why=why), said=word, status=status)


def _at(got: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(got, list) and part.isdigit() and int(part) < len(got):
            got = got[int(part)]
        elif isinstance(got, dict):
            got = got.get(part)
        else:
            return None
    return got


def _other_key(path: list[str]) -> bool:
    for name in reversed(path):
        if _NOT_ACCESS.search(name):
            return True
        if "access" in name.lower():
            return False
    return False


def _places(body: Any) -> Iterable[tuple[list[str], str]]:
    """Every text of an answer with the names on the way to it."""
    todo: list[tuple[list[str], Any]] = [([], body)]
    while todo:
        path, x = todo.pop()
        if isinstance(x, str):
            if x.lstrip()[:1] in ("{", "["):
                try:
                    todo.append((path, json.loads(x)))
                    continue
                except (ValueError, RecursionError):
                    pass
            yield path, x
        elif isinstance(x, dict):
            todo += [([*path, str(k)], v) for k, v in x.items()]
        elif isinstance(x, list):
            todo += [([*path, *(str(y[k]) for k in ("type", "name", "kind", "token_type") if isinstance(y.get(k), str))]
                      if isinstance(y, dict) else path, y) for y in x]


def _refresh_key(value: str, body: Any) -> bool:
    good = bad = named = another = False
    for path, text in _places(body):
        at = [m.start() for m in re.finditer(re.escape(value), text)]
        for i in at:
            here = [*path, *re.findall(r"[\w\-]+", text[:i])[-1:]]
            if _other_key(here) or value != text.strip() and re.search(r"[=&<>\":,\s]", value.rstrip("=")):
                bad = True
            else:
                good, named = True, named or any("access" in n.lower() for n in here)
        if not at and text.strip() and not _other_key(path) and re.search(r"(?i)access.{0,3}(?:token|key)$", ".".join(path)):
            another = True
    return not good or bad and another and not named


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f >= 0 else None


def _keys(card: dict, status: int, got: Any, site: str, mask: Iterable[str], now: float, old: Keys | None = None,
          back: dict | None = None, secret: str = "") -> Keys:
    """A site's answer as Keys, or its error."""
    if status not in (200, 201) or not isinstance(got, dict):
        if status in (200, 201):
            raise Refused(WORDS["no_json"].format(site=site, status=status), status=status)
        raise _no(status, got, site, mask)
    names = card.get("answer") or {}

    def val(k: str) -> Any:
        return _at(got, names[k]) if k in names else got.get(k)

    access = val("access_token")
    if not isinstance(access, str) or not access.strip():
        if said(got, mask)[0]:
            raise _no(status, got, site, mask)
        raise Refused(WORDS["no_key"].format(site=site), status=status)
    if secret and access == secret or _refresh_key(access, got):
        raise Refused(WORDS["wrong_key"].format(site=site), status=status)
    fresh = val("refresh_token")
    refresh = fresh if isinstance(fresh, str) and fresh.strip() else (old.refresh if old else "")
    life = _num(val("expires_in"))
    if life is not None and life > now / 2:
        life = max(0.0, life / (1000.0 if life > 1e12 else 1.0) - now)
    long = next((n for k in ("refresh_expires_in", *REFRESH_LIFE) if (n := _num(val(k))) is not None), None)
    if long is not None and long > 0:
        ends: float | None = now + long
    elif card.get("refresh_days") and (not old or refresh != old.refresh):
        ends = now + float(card["refresh_days"]) * 86400
    else:
        ends = old.refresh_expires if old else None
    mine = [*mask, access, refresh]
    kept = dict(old.kept) if old else {}
    for k in card.get("keep") or []:
        v = (back or {}).get(k) if k in (back or {}) else _at(got, k)
        if isinstance(v, (str, int, float)) and not isinstance(v, bool) and len(str(v)) <= 300 and not holds(v, mine):
            kept[k] = v
    scope = val("scope")
    if holds(scope if isinstance(scope, str) else json.dumps(scope), mine):
        scope = ""
    ends_at = now + min(life, ACCESS_MAX_S) if life else now + ACCESS_S if refresh or card.get("way") == "client" else None
    return Keys(access=access, refresh=refresh, expires=ends_at,
                refresh_expires=ends, scope=str(scope)[:2000] if isinstance(scope, (str, list)) else (old.scope if old else ""), kept=kept)


def _shaped(card: dict, url: str, app: dict, fields: dict, step: str) -> tuple[int, Any, str, list[str]]:
    """The same request, its parts made by the site's adapter; the address is the card's."""
    values = {**{k: str(v) for k, v in fields.items()}, "client_id": str(app.get("id") or ""),
              "client_secret": str(app.get("secret") or ""), "url": url, "now": time.time(), "nonce": secrets.token_hex(16)}
    got = app["shape"](step, values)
    kw: dict[str, Any] = {"headers": got.get("headers") or {}, "params": got.get("query") or None}
    if got.get("json") is not None:
        kw["json"] = got["json"]
    elif got.get("form"):
        kw["data"] = got["form"]
    status, ans, _ = _send("GET" if got.get("method") == "GET" else "POST", url, **kw)
    if status in (200, 201):
        body, ans = ans, app["shape"]("answer", {"status": status, "body": ans, "step": step})
        no = {k for k in ("access_token", "scope") if isinstance(ans.get(k), str) and ans[k] and _refresh_key(ans[k], body)}
        if "access_token" in no:
            raise Refused(WORDS["wrong_key"].format(site=_site(url)), status=status)
        ans = {k: v for k, v in ans.items() if k not in no}
    else:
        word = said(ans)[0]
        ans = {"error": word if word in KNOWN_NO else ""}
    return status, ans, _site(url), []


def _token(card: dict, url: str, app: dict, fields: dict, step: str) -> tuple[int, Any, str, list[str]]:
    """One request to the site's key address, in the form this site wants."""
    if app.get("shape"):
        return _shaped(card, url, app, fields, step)
    names = card.get("names") or {}
    how = card.get("auth") or ("body" if app.get("secret") else "none")
    cid, sec = str(app.get("id") or ""), str(app.get("secret") or "")
    head: dict[str, str] = {}
    if how == "basic" and sec:
        q = urllib.parse.quote
        head["Authorization"] = "Basic " + base64.b64encode(f"{q(cid, safe='')}:{q(sec, safe='')}".encode()).decode()
    else:
        fields = {**fields, "client_id": cid, **({"client_secret": sec} if how == "body" and sec else {})}
    fields = {names.get(k, k): v for k, v in fields.items() if v not in (None, "")}
    mask = [sec, *(str(v) for k, v in fields.items() if k in ("code", "refresh_token", "code_verifier")
                   or k in (names.get("code"), names.get("refresh_token"), names.get("client_secret"))), head.get("Authorization", "")[6:]]
    kw: dict[str, Any] = {"json": fields} if card.get("json") else {"data": {k: str(v) for k, v in fields.items()}}
    status, got, _ = _send("POST", url, headers=head, **kw)
    return status, got, _site(url), mask



def new_state() -> str:
    return secrets.token_urlsafe(32)


def new_verifier() -> str:
    return secrets.token_urlsafe(48)


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def scopes(card: dict) -> str:
    return (card.get("scope_sep") or " ").join(card.get("scopes") or [])


def authorize_url(card: dict, app: dict, *, state: str, verifier: str, back: str) -> str:
    """The approval page's address for this one approval."""
    names = card.get("names") or {}
    q: dict[str, Any] = {"response_type": "code", "client_id": app["id"], "redirect_uri": card.get("redirect_name") or back,
                         "scope": scopes(card), "state": state}
    if card.get("pkce", True):
        q |= {"code_challenge": challenge(verifier), "code_challenge_method": "S256"}
    q = {names.get(k, k): v for k, v in q.items() if v != ""}
    q |= {k: str(v).lower() if isinstance(v, bool) else v for k, v in (card.get("authorize_params") or {}).items()}
    base = card["authorize"] + (("#" + card["fragment"]) if card.get("fragment") else "")
    return base + ("&" if "?" in base else "?") + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


def answer_of(card: dict, query: dict) -> str:
    """The code an approval's return carries."""
    if card.get("issuer") and query.get("iss") and str(query["iss"]).rstrip("/") != card["issuer"].rstrip("/"):
        raise Refused(WORDS["issuer"].format(site=_site(card["authorize"])), said="iss")
    code = query.get(card.get("code_param") or "code") or ""
    if not code:
        word, text = said({"error": query.get("error"), "error_description": query.get("error_description")})
        raise Refused(WORDS["refused"].format(site=_site(card["authorize"]), why=" · ".join(x for x in (word, text) if x)
                                              or WORDS["no_key"].format(site=_site(card["authorize"]))), said=word)
    return str(code)


def exchange(card: dict, app: dict, *, code: str, verifier: str, back: str, query: dict | None = None,
             now: float | None = None) -> Keys:
    """The approval's code, swapped for keys."""
    f = {"grant_type": "authorization_code", "code": code, "redirect_uri": card.get("redirect_name") or back,
         **(card.get("token_params") or {})}
    if card.get("pkce", True):
        f["code_verifier"] = verifier
    status, got, site, mask = _token(card, card["token"], app, f, "exchange")
    return _keys(card, status, got, site, mask, time.time() if now is None else now, back=query,
                 secret=str(app.get("secret") or ""))


def renewable(card: dict, keys: Keys) -> bool:
    """The app can get the next key by itself: with a refresh key, or because the way is a key pair."""
    return card.get("way") == "client" or bool(keys.refresh)


def renew(card: dict, app: dict, old: Keys, *, now: float | None = None) -> Keys:
    """New keys for the old ones."""
    now = time.time() if now is None else now
    if card.get("way") == "client":
        return machine_key(card, app, now=now, old=old)
    if not old.refresh:
        raise Dead(WORDS["dead"].format(site=_site(card["token"]), why=WORDS["no_key"].format(site=_site(card["token"]))))
    f = {"grant_type": "refresh_token", "refresh_token": old.refresh, **(card.get("refresh_params") or {})}
    status, got, site, mask = _token(card, card.get("refresh") or card["token"], app, f, "renew")
    return _keys(card, status, got, site, [*mask, old.access], now, old, secret=str(app.get("secret") or ""))


def machine_key(card: dict, app: dict, *, now: float | None = None, old: Keys | None = None) -> Keys:
    """A key pair swapped for a short-lived key (client credentials): no approval page, no return address."""
    f = {"grant_type": "client_credentials", "scope": scopes(card), **(card.get("token_params") or {})}
    status, got, site, mask = _token(card, card["token"], app, f, "machine")
    return _keys(card, status, got, site, mask, time.time() if now is None else now, old, secret=str(app.get("secret") or ""))


def register_app(card: dict, *, back: str, name: str) -> dict:
    if not card.get("register"):
        raise Refused(WORDS["no_register"].format(site=_site(card.get("token") or card.get("authorize") or "")))
    body = {"client_name": name[:60], "redirect_uris": [back], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method":
                {"basic": "client_secret_basic", "body": "client_secret_post"}.get(card.get("auth", "none"), "none"),
            **({"scope": " ".join(card["scopes"])} if card.get("scopes") else {})}
    status, got, _ = _send("POST", card["register"], json=body)
    site = _site(card["register"])
    if status not in (200, 201) or not isinstance(got, dict) or not got.get("client_id"):
        raise _no(status, got, site, ())
    if got.get("redirect_uris") not in (None, [back]):
        raise Refused(WORDS["refused"].format(site=site, why=WORDS["other_back"]))
    return {"id": str(got["client_id"]), **({"secret": str(got["client_secret"])} if got.get("client_secret") else {})}


def revoke(card: dict, app: dict, keys: Keys) -> bool:
    """Tell the site that the keys are not used any more."""
    if not card.get("revoke"):
        return False
    try:
        status, _, _, _ = _token(card, card["revoke"], app, {"token": keys.refresh or keys.access}, "revoke")
    except Trouble:
        return False
    return status in (200, 204)


def headers(card: dict, app: dict, keys: Keys) -> dict[str, str]:
    """What a program sends with each request: the card's headers, with `Authorization: Bearer` unless one of them carries the key already."""
    vals = {"access": keys.access, "client_id": str(app.get("id") or ""), "client_secret": str(app.get("secret") or "")}
    own = {k: str(v) for k, v in (card.get("headers") or {}).items()}
    tpl = own if any("${access}" in v for v in own.values()) else {"Authorization": "Bearer ${access}", **own}
    return {k: re.sub(r"\$\{(\w+)\}", lambda m: vals.get(m[1], ""), v) for k, v in tpl.items()}


ACCOUNT_AT = ("shop_name", "shop.name", "store_name", "account_name", "company_name", "organization.name", "user.name", "user.login",
              "data.name", "data.username", "username", "user_name", "login", "display_name", "name", "email", "shop_id", "user_id")
_IS_ID = re.compile(r"(?:^|[._\-])id$|[a-z]I[Dd]$")
ID_AT = ("shop_id", "user_id", "account_id", "shop.id", "user.id", "account.id")


def _anyones(v: Any, mask: Iterable[str]) -> str:
    from . import browser_access, secretscan
    if not isinstance(v, (str, int)) or isinstance(v, bool):
        return ""
    text = " ".join(str(v).split())[:80]
    return "" if holds(text, mask) or secretscan.find(text) or any(browser_access.looks(w) for w in text.split()) else text


def probe(card: dict, app: dict, keys: Keys) -> dict:
    mask = [keys.access, keys.refresh, str(app.get("secret") or "")]
    status, got, _ = _send("GET", card["test"], headers=headers(card, app, keys))
    if 200 <= status < 300 and not (isinstance(got, dict) and got.get("error")):
        own = card.get("account") or ""
        name = next((x for p in ((own,) if own else ACCOUNT_AT) if (x := _anyones(_at(got, p), mask))), "")
        num = next((f"{p} {x}" for p in ((own,) if _IS_ID.search(own) else ID_AT) if (x := _anyones(_at(got, p), mask))), "")
        return {"ok": True, "status": status, "why": "", "account": name, "account_id": num}
    return {"ok": False, "status": status, "why": f"{status} " + " · ".join(x for x in said(got, mask) if x), "account": "",
            "account_id": ""}



_META = {"authorize": "authorization_endpoint", "token": "token_endpoint", "revoke": "revocation_endpoint",
         "register": "registration_endpoint", "issuer": "issuer"}


def read_metadata(url: str) -> dict:
    """One metadata document, or {}."""
    try:
        status, got, _ = _send("GET", url)
    except Trouble:
        return {}
    return got if status == 200 and isinstance(got, dict) else {}


def from_metadata(m: dict, url: str) -> dict:
    """A card from a site's metadata: what it says, nothing guessed."""
    card: dict = {k: m[v] for k, v in _META.items() if isinstance(m.get(v), str) and _https(m[v])}
    if not card.get("token"):
        return {}
    grants = m.get("grant_types_supported") or ["authorization_code"]
    card["way"] = "code" if card.get("authorize") and "authorization_code" in grants else "client"
    how = m.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    card["auth"] = "none" if "none" in how else "basic" if "client_secret_basic" in how else "body"
    if card["way"] == "code":
        card["pkce"] = "S256" in (m.get("code_challenge_methods_supported") or ["S256"])
    return card | {"published": url}


def discover(site: str, more: Iterable[str] = ()) -> tuple[dict, list[str]]:
    base = psl.etld1(psl.canon_host(site)) or psl.canon_host(site)
    hosts = [h for h in dict.fromkeys([psl.canon_host(site), *(psl.url_host(x) for x in more), *(
        f"{p}{base}" for p in SPEAKS)]) if h and belongs(f"https://{h}/", site)]
    until = time.monotonic() + DISCOVER_S
    for h in hosts[:8]:
        for path in ("oauth-authorization-server", "openid-configuration", "oauth-protected-resource"):
            if time.monotonic() > until:
                return {}, []
            url = f"https://{h}/.well-known/{path}"
            m = read_metadata(url)
            if path == "oauth-protected-resource":
                srv = next((s for s in m.get("authorization_servers") or [] if isinstance(s, str) and _https(s)), "")
                if not srv or not belongs(srv, site):
                    continue
                u = urllib.parse.urlsplit(srv)
                url = f"https://{u.netloc}/.well-known/oauth-authorization-server{u.path.rstrip('/')}"
                m = read_metadata(url)
            if card := from_metadata(m, url):
                rights = [s for s in m.get("scopes_supported") or [] if isinstance(s, str)][:200]
                return card, rights
    return {}, []
