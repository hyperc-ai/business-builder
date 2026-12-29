"""Web search and page fetch for the robots (`hcb web …`)."""
from __future__ import annotations

import codecs
import html
import inspect
import ipaddress
import json
import re
import socket
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

import httpx

from . import account, config, db, llm

PROVIDERS = ("deepseek", "hub", "datagw", "bing_rss")
AUTO_ORDER = ("deepseek", "datagw", "bing_rss")
PAID = {"deepseek", "hub", "datagw"}
_PRIVATE = re.compile(
    r"/s/[A-Za-z0-9_-]{16,}"
    r"|\bsk-[A-Za-z0-9]{20,}"
    r"|\b(?:profit|test|free)-[A-Za-z0-9_-]{12,}"
    r"|(?:access_)?token=|api[_-]?key|password|passwd|secret|bearer\s|PRIVATE KEY"
    r"|[\w.+-]+@[\w-]+\.[\w.-]+"
    r"|\b10\.11\.\d{1,3}\.\d{1,3}\b",
    re.I)

BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")
FETCH_MAX_BYTES = 3 * 1024 * 1024
UNLOCK_MAX_BYTES = 4 * FETCH_MAX_BYTES
LINKS_MAX = 150


class _Enough(Exception):
    pass


def _squash(s: str) -> str:
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


class _Text(HTMLParser):
    def __init__(self, chars: int = 0, links: int = 0) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skip = 0
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self.want_chars, self.want_links = chars, links
        self.n, self.at = 0, chars
        self.full = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip += 1
        if tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section", "article") and not self.full:
            self.out.append("\n")
        if tag == "a":
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self.skip:
            self.skip -= 1
        if tag == "a":
            self._href = None

    def handle_data(self, data):
        if self.skip:
            return
        if self._href and data.strip():
            self.links.append((data.strip(), self._href))
        if not self.full:
            self.out.append(data)
            self.n += len(data)
            if self.want_chars and self.n >= self.at:
                got = len(_squash("".join(self.out)))
                self.full = got >= self.want_chars
                self.at = self.n + max(self.want_chars - got, self.n // 4)
        if self.full and len(self.links) >= self.want_links:
            raise _Enough


def html_to_text(body: str, chars: int = 0, links: int = 0) -> tuple[str, list[tuple[str, str]]]:
    """The page's text and its links [(text, href)]."""
    p = _Text(chars, links)
    try:
        p.feed(body)
    except Exception:
        pass
    return _squash("".join(p.out)), p.links


def _blocked(status: int, body: str) -> bool:
    if status in (403, 429, 503):
        return True
    t = body[:3000].lower()
    return "captcha" in t or "are you a robot" in t or "unusual traffic" in t


def _read(r: httpx.Response, cap: int, chars: int = 0) -> tuple[str, bool]:
    dec = codecs.getincrementaldecoder(r.encoding or "utf-8")(errors="replace")
    out: list[str] = []
    n = got = 0
    for chunk in r.iter_bytes():
        if n + len(chunk) > cap:
            out.append(dec.decode(chunk[:cap - n]))
            return "".join(out), True
        n += len(chunk)
        out.append(dec.decode(chunk))
        got += len(out[-1])
        if chars and got >= chars:
            return "".join(out), True
    out.append(dec.decode(b"", True))
    return "".join(out), False


_JS_MOUNT = re.compile(r"(?i)<div[^>]+id=[\"'](?:root|app|__next|__nuxt)[\"'][^>]*>\s*</div>")
_JS_MARKERS = re.compile(
    r"(?i)(?:enable javascript|javascript (?:is )?(?:required|disabled)|requires javascript|__NEXT_DATA__|ng-app|"
    r"ng-version|data-reactroot|window\.__(?:INITIAL|PRELOADED|NUXT|APOLLO)_?\w*)")
JS_HINT = ("this page builds its content with JavaScript, so values may be missing or blank in this text — read it "
           "in the browser: `hcb browser open URL`, then `hcb browser wait SELECTOR` (or --text \"…\") for a value "
           "filled in later, `hcb browser text`, and `hcb browser eval \"document.querySelector('#id').value\"` for "
           "an input field's value (never on a page with card fields, a payment processor's or the market's own: "
           "there `text` and `elements` only)")


def js_rendered(body: str, text: str) -> bool:
    scripts = re.findall(r"(?is)<script\b[^>]*>(.*?)</script>", body or "")
    if not scripts and not re.search(r"(?i)<script\b", body or ""):
        return False
    n = len((text or "").strip())
    if _JS_MOUNT.search(body) or (n < 2000 and _JS_MARKERS.search(body)):
        return True
    code = sum(len(x) for x in scripts)
    return n < 400 or (n < 3000 and code > 20 * n)


_TOKEN_WORDS = {"token", "access", "sig", "signature", "key", "apikey", "session", "sessionid", "sid", "auth", "secret",
                "code", "cart", "checkout", "password", "pwd", "otp", "jwt", "nonce", "hmac", "ticket", "state",
                "credential", "credentials", "t", "h", "x"}
_OPAQUE = re.compile(r"(?:[A-Za-z0-9_\-]{32,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})")


def unlock_refusal(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "an unreadable URL"
    for name, _v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        words = {w for w in re.split(r"[_\-.\[\]]+", name.lower()) if w}
        if words & _TOKEN_WORDS and not (words <= {"t", "h", "x"} and len(name) > 1):
            return "its address carries what looks like a token or a cart link"
    if _OPAQUE.search(parts.path or "") or _OPAQUE.search(parts.fragment or ""):
        return "its address carries what looks like a token"
    from . import browser
    host = browser.host_of(url)
    try:
        from . import vault
        for e in vault.list_entries(include_internal=False):
            h = browser.host_of(str(e.get("url") or ""))
            if h and browser.same_site(host, h) and (e.get("kind") or "login") in ("login", "code", "totp", "signin"):
                return "the member logs in there (a Vault login): read it in the robot's browser"
    except Exception:
        pass
    return ""


class PrivateAddress(httpx.RequestError):
    """A guarded fetch (`guard`) met an address of this machine or a private network."""


_NO_NAME = frozenset(getattr(socket, n) for n in ("EAI_NONAME", "EAI_NODATA") if hasattr(socket, n))


class NoSuchHost(httpx.ConnectError):
    pass


def no_such_host_words(host: str) -> str:
    return (f"{host} does not exist (no DNS record for it): this address is wrong — look the site up with a search "
            "instead of guessing its address")


def missing_host(exc: BaseException, url: str = "") -> str:
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, NoSuchHost) or (isinstance(e, socket.gaierror) and e.errno in _NO_NAME):
            host = ""
            try:
                host = exc.request.url.host or ""
            except (AttributeError, RuntimeError):
                pass
            if not host:
                try:
                    host = urllib.parse.urlsplit(url).hostname or ""
                except ValueError:
                    pass
            return host.strip().lower().rstrip(".") or "the site"
        e = e.__cause__ or e.__context__
    return ""


def _private_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not ip.is_global


def _addresses(host: str) -> list[str]:
    return [i[4][0].split("%", 1)[0] for i in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]


def private_address(url: str) -> str:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return "not a valid address"
    if not host:
        return "no host"
    if host == "localhost" or host.endswith(".localhost"):
        return f"{host} is this machine"
    try:
        lits = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            lits = [ipaddress.ip_address(a) for a in _addresses(host)]
        except (OSError, ValueError):
            return ""
    for ip in lits:
        if _private_ip(ip):
            return f"{host} is {ip}, an address of this machine or a private network"
    return ""


class _PinnedTransport(httpx.HTTPTransport):

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").strip().lower().rstrip(".")
        if not host or host == "localhost" or host.endswith(".localhost"):
            raise PrivateAddress(f"{host or 'no host'} is this machine", request=request)
        try:
            addrs = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                addrs = [ipaddress.ip_address(a) for a in _addresses(host)]
            except socket.gaierror as e:
                if e.errno in _NO_NAME:
                    raise NoSuchHost(no_such_host_words(host), request=request) from None
                raise httpx.ConnectError(f"{host} does not resolve ({e.strerror or e})", request=request) from None
            except (OSError, ValueError):
                raise httpx.ConnectError(f"{host} does not resolve", request=request) from None
        bad = next((a for a in addrs if _private_ip(a)), None)
        if bad is not None or not addrs:
            raise PrivateAddress(f"{host} is {bad}, an address of this machine or a private network", request=request)
        ip = str(addrs[0])
        if ip != host:
            name = request.headers.get("host") or host
            request.url = request.url.copy_with(host=ip)
            request.headers["Host"] = name
            request.extensions = {**request.extensions, "sni_hostname": host}
        return super().handle_request(request)


def _gateway_words(status: int, got: str) -> str:
    code = detail = ""
    try:
        e = json.loads(got).get("error") or {}
        code, detail = str(e.get("code") or ""), " ".join(str(e.get("detail") or "").split())
    except (ValueError, AttributeError):
        pass
    return f"the gateway answered {status}" + (f" {code}" if code else "") + (f": {detail[:200]}" if detail else "")


UNLOCK_EMPTY = "unlock: the unblocking service got an empty page too (it could not read the page either)"


def _unlock(url: str) -> tuple[str | None, str, int]:
    with httpx.stream("GET", f"{config.DATAGW_URL}/v1/unlock", params={"url": url}, timeout=90) as r:
        if r.status_code != 200:
            return None, f"unlock: {_gateway_words(r.status_code, _read(r, 64 * 1024)[0])}", 0
        got, cut = _read(r, UNLOCK_MAX_BYTES)
    if cut:
        return None, f"unlock: its answer is over {UNLOCK_MAX_BYTES >> 20} MB", 0
    try:
        j = json.loads(got)
    except ValueError:
        j = None
    if isinstance(j, dict):
        d = j["data"] if isinstance(j.get("data"), dict) else j
        body = d.get("body")
        if isinstance(body, str) and body.strip():
            st = d.get("status")
            return body[:FETCH_MAX_BYTES], "", st if isinstance(st, int) and 100 <= st <= 599 else 200
        return None, UNLOCK_EMPTY if "body" in d else "unlock: the gateway's answer carries no page", 0
    if not got.strip():
        return None, UNLOCK_EMPTY, 0
    return got[:FETCH_MAX_BYTES], "", 200


def fetch(url: str, raw: bool = False, max_chars: int = 60000, *, guard: bool = False,
          business_id: str | None = None, can_browse: bool = True) -> dict:
    """A page as text (or `raw`)."""
    src = "direct"
    if guard and (why := private_address(url)):
        return {"url": url, "status": 0, "source": "refused", "error": f"refused: {why} — public pages only",
                **({"body": ""} if raw else {"text": "", "links": []})}
    hdrs = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
    want = max(max_chars, 3000) if raw else 0
    try:
        if guard:
            with httpx.Client(timeout=30, follow_redirects=True, transport=_PinnedTransport()) as c, \
                    c.stream("GET", url, headers=hdrs) as r:
                body, status = _read(r, FETCH_MAX_BYTES, want)[0], r.status_code
        else:
            with httpx.stream("GET", url, headers=hdrs, timeout=30, follow_redirects=True) as r:
                body, status = _read(r, FETCH_MAX_BYTES, want)[0], r.status_code
        blocked = _blocked(status, body)
    except PrivateAddress as e:
        return {"url": url, "status": 0, "source": "refused", "error": f"refused: {e} — public pages only",
                **({"body": ""} if raw else {"text": "", "links": []})}
    except httpx.HTTPError as e:
        body, status = "", 0
        host = missing_host(e, url)
        blocked = not host
        err = str(e) if isinstance(e, NoSuchHost) or not host else no_such_host_words(host)
    else:
        err = ""
    from . import tier
    private = unlock_refusal(url) if blocked and config.DATAGW_URL else ""
    member = _member_first(url, business_id, status, can_browse) if blocked and config.DATAGW_URL and not private else ""
    if member:
        err = "; ".join(x for x in (err, member["error"]) if x)
        extra = {"member_computer": True, "note": member["note"], **({"waits": True} if member.get("waits") else {})}
        if raw:
            return {"url": url, "status": status, "source": src, "body": body[:max_chars], "error": err, **extra}
        text, links = html_to_text(body, max(max_chars, 3000), LINKS_MAX) if "<" in body[:2000] else (body, [])
        return {"url": url, "status": status, "source": src, "text": text[:max_chars],
                "links": [{"text": t[:80], "href": urllib.parse.urljoin(url, h)} for t, h in links[:LINKS_MAX]],
                "error": err, **extra}
    if private:
        err = "; ".join(x for x in (err, f"unlock: not tried — {private}") if x)
    elif blocked and config.DATAGW_URL and tier.datagw_refusal():
        err = "; ".join(x for x in (err, f"unlock: datagw {tier.WORDS['datagw_search']}") if x)
    elif blocked and config.DATAGW_URL:
        try:
            got, why, ustatus = _unlock(url)
            if got is not None:
                body, status, src = got, ustatus, "datagw-unlock"
            elif why:
                err = "; ".join(x for x in (err, why) if x)
        except httpx.HTTPError as e:
            err = f"{err}; unlock: {e}"
    if raw:
        return {"url": url, "status": status, "source": src, "body": body[:max_chars], "error": err}
    text, links = html_to_text(body, max(max_chars, 3000), LINKS_MAX) if "<" in body[:2000] else (body, [])
    out = {"url": url, "status": status, "source": src, "text": text[:max_chars],
           "links": [{"text": t[:80], "href": urllib.parse.urljoin(url, h)} for t, h in links[:LINKS_MAX]],
           "error": err}
    if status and status < 400 and "<" in body[:2000] and js_rendered(body, text):
        out.update(js_rendered=True, hint=JS_HINT)
    return out


def _member_first(url: str, business_id: str | None, status: int, can_browse: bool = True) -> dict | str:
    if not business_id or status == 429:
        return ""
    try:
        from . import browser_link, cloud_browser
        if not browser_link.enabled():
            return ""
        site = cloud_browser.site_of(url)
        if not site:
            return ""
        row = cloud_browser.site_row(url)
        on_member = bool(row and row["rung"] == cloud_browser.MEMBER)
        if on_member and not can_browse:
            return {"error": browser_link.WORDS["fetch_unlock_skipped"].format(site=site),
                    "note": browser_link.WORDS["fetch_only"].format(site=site)} \
                if row.get("only") else ""
        place, why = cloud_browser.member_place(business_id, url, row=row) if on_member else ("", "")
        if place == cloud_browser.MEMBER and not why:
            return {"error": browser_link.WORDS["fetch_unlock_skipped"].format(site=site),
                    "note": browser_link.WORDS["fetch_member"].format(site=site, url=url)}
        if on_member or site in browser_link.offer_sites():
            browser_link.offer(site, business_id, f"hcb web fetch: HTTP {status or 'no answer'}", "fetch")
        if on_member:
            why = cloud_browser.member_site_waits(business_id, url, row)
            if why:
                return {"error": browser_link.WORDS["fetch_unlock_waits"].format(site=site), "waits": True,
                        "note": browser_link.WORDS["fetch_waits"].format(site=site, url=url, why=why)}
    except Exception as e:
        print(f"[websearch] Browser Link not asked: {type(e).__name__}", flush=True)
    return ""


def _bing_rss(q: str, n: int) -> list[dict]:
    r = httpx.get("https://www.bing.com/search", params={"q": q, "format": "rss", "count": n},
                  headers={"User-Agent": BROWSER_UA}, timeout=20)
    root = ET.fromstring(r.text)
    out = []
    for it in root.iter("item"):
        out.append({"title": (it.findtext("title") or "").strip(), "url": (it.findtext("link") or "").strip(),
                    "snippet": html.unescape(it.findtext("description") or "").strip()[:400]})
    return out[:n]


class _NoGatewaySearch(Exception):
    """This gateway has no web search of its own: an older one without the route, or one without Parallel's key."""


def _datagw_search(q: str, n: int) -> list[dict]:
    r = httpx.get(f"{config.DATAGW_URL}/v1/websearch", params={"q": q, "limit": n}, timeout=40)
    if r.status_code != 200:
        try:
            code = (r.json().get("error") or {}).get("code")
        except (ValueError, AttributeError):
            code = ""
        if r.status_code == 404 or code == "SOURCE_NOT_CONFIGURED":
            raise _NoGatewaySearch(_gateway_words(r.status_code, r.text))
        raise RuntimeError(_gateway_words(r.status_code, r.text))
    return r.json()["data"]["results"][:n]


def _datagw_bing(q: str, n: int) -> list[dict]:
    url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": q, "count": n})
    r = httpx.get(f"{config.DATAGW_URL}/v1/unlock", params={"url": url}, timeout=90)
    if r.status_code != 200:
        raise RuntimeError(f"datagw unlock {r.status_code}: {r.text[:200]}")
    body = r.text
    try:
        j = r.json()
        body = j.get("body") or j.get("data", {}).get("body") or body
    except ValueError:
        pass
    out = []
    for m in re.finditer(r'<li class="b_algo".*?<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?(?:<p[^>]*>(.*?)</p>)?',
                         body, re.S):
        out.append({"title": html.unescape(re.sub("<[^>]+>", "", m.group(2))).strip(), "url": html.unescape(m.group(1)),
                    "snippet": html.unescape(re.sub("<[^>]+>", "", m.group(3) or "")).strip()[:400]})
        if len(out) >= n:
            break
    return out


SEARCH_INSTRUCTIONS = """You are a web research tool. Use the web search tool: search, then open the
most relevant pages (prefer primary sources: official sites, APIs, docs, marketplaces, filings).
Then reply with ONLY one JSON object, no prose around it:
{"answer": "<3-8 sentences answering the query with concrete figures, dates and names>",
 "results": [{"title": "...", "url": "https://...", "snippet": "<what this page says that matters for the query>"}]}
List at most %d results and only URLs you actually retrieved. If nothing relevant exists, say so in answer."""
CALLS_RULE = ("\nYou have at most %d tool calls: every search and every page you open counts as one. When they are "
              "used up, stop and reply with the JSON object.")


_CARDISH = re.compile(r"(?<![\d-])(?:\d[ -]?){14,18}\d(?![\d-])")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def looks_private(q: str) -> bool:
    from . import secretscan
    if _PRIVATE.search(q or "") or any(h["kind"] != "password" for h in secretscan.find(q or "")):
        return True
    for m in _CARDISH.finditer(q or ""):
        d = re.sub(r"\D", "", m.group(0))
        if len(d) in (15, 16) and d[0] in "3456" and _luhn(d):
            return True
    return False


def _json_object(text: str) -> dict:
    """The first JSON object in the model's reply that looks like our answer — tolerant of prose around it, several fenced blocks and stray braces."""
    text = text or ""
    dec = json.JSONDecoder()
    best: dict = {}
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            v, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(v, dict):
            if "answer" in v or "results" in v:
                return v
            best = best or v
    return best


def _takes(fn, name: str) -> bool:
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind is p.VAR_KEYWORD for p in ps.values())


MAX_TOOL_CALLS = 10
RETRY_CALLS = 5
HOSTED_TOOL = {"type": "deepseek_web_search"}


class HostedRefused(RuntimeError):
    pass


def _ds_call(model: str, q: str, n: int, extra: str, business_id, run_id, *, source: str = "search",
             member: bool | None = None, product: str = "", calls: int = MAX_TOOL_CALLS) -> dict:
    kw: dict = {"source": source, "business_id": business_id, "run_id": run_id}
    if member is not None:
        kw["member"] = member
    if product and _takes(llm.responses, "product"):
        kw["product"] = product
    return llm.responses({"model": model, "instructions": SEARCH_INSTRUCTIONS % n + CALLS_RULE % calls + extra,
                          "input": q, "tools": [HOSTED_TOOL], "reasoning": {"effort": "low"},
                          "max_tool_calls": calls}, **kw)


def _call_cost(data, model: str) -> float:
    """What one hosted call cost: the credits llm.responses recorded for it (`hcb_cost`, product bot), else its usage priced at the model's member price."""
    c = data.get("hcb_cost") if isinstance(data, dict) else None
    if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0:
        return float(c)
    try:
        from . import robot_models
        u = (data or {}).get("usage") or {}
        cached = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
        return float(robot_models.cost(model, int(u.get("input_tokens") or 0), cached, int(u.get("output_tokens") or 0)))
    except Exception:
        return 0.0


def _hosted(model: str, q: str, n: int, extra: str, business_id, run_id, who: dict, before, after,
            calls: int = MAX_TOOL_CALLS) -> dict:
    """One hosted call between the caller's hooks: `before(model)` False → HostedRefused (nothing is sent); `after(cost)` always follows an admitted call, with that call's own cost (0 when it failed)."""
    if before is not None and not before(model):
        raise HostedRefused("the caller's pace holds paid search for now")
    cost = 0.0
    try:
        data = _ds_call(model, q, n, extra, business_id, run_id, calls=calls, **who)
        if after is not None:
            cost = _call_cost(data, model)
        return data
    finally:
        if after is not None:
            after(cost)


def _parse_ds(data: dict) -> tuple[list[str], list[dict], str]:
    queries, opened, seen, text = [], [], set(), ""
    for o in data.get("output") or []:
        if o.get("type") == "web_search_call":
            a = o.get("action") or {}
            if a.get("type") == "search":
                queries += [x for x in a.get("queries") or [] if not x.startswith("ws_call_id=")]
            elif a.get("type") == "open_page" and a.get("url"):
                url = a["url"].split("#ws_call_id=")[0]
                if url not in seen:
                    seen.add(url)
                    opened.append({"url": url, "ok": o.get("status") == "completed"})
        elif o.get("type") == "message":
            text += "".join(c.get("text", "") for c in o.get("content") or [])
    return queries, opened, text


def _sources(data: dict) -> list[dict]:
    """The results DeepSeek's hosted search found ({title, url, snippet}: each finished search call's `action.sources`, deepseek_web_search) — the answer's results when the model's own JSON lists none."""
    out, seen = [], set()
    for o in (data or {}).get("output") or []:
        if not isinstance(o, dict) or o.get("type") != "web_search_call" or o.get("status") == "failed":
            continue
        for x in (o.get("action") or {}).get("sources") or []:
            if isinstance(x, dict) and isinstance(x.get("url"), str) and x["url"] and x["url"] not in seen:
                seen.add(x["url"])
                out.append({"title": str(x.get("title") or "")[:200], "url": x["url"],
                            "snippet": str(x.get("snippet") or "")[:600]})
    return out


def deepseek_search(q: str, n: int = 8, *, business_id: str | None = None, run_id: str | None = None,
                    source: str = "search", member: bool | None = None, product: str = "",
                    before_hosted_call=None, after_hosted_call=None) -> dict:
    """DeepSeek's hosted search: one Responses call; the same call once more when the first did not search at all; and a tighter one when a call searched but never answered."""
    from . import robot_models
    model = robot_models.search_model()
    who = {"source": source, "member": member, "product": product}
    hooks = (before_hosted_call, after_hosted_call)
    data = _hosted(model, q, n, "", business_id, run_id, who, *hooks)
    queries, opened, text = _parse_ds(data)
    if not queries and not opened:
        data = _hosted(model, q, n, "", business_id, run_id, who, *hooks)
        queries, opened, text = _parse_ds(data)
    if (queries or opened) and not text.strip():
        try:
            again = _hosted(model, q, n, "\nAn earlier try searched but never replied: you MUST reply with the JSON "
                            "object.", business_id, run_id, who, *hooks, calls=RETRY_CALLS)
        except HostedRefused:
            again = None
        if again is not None:
            data = again
            q2, o2, text = _parse_ds(data)
            queries += q2
            opened += [p for p in o2 if p["url"] not in {x["url"] for x in opened}]
    if not queries and not opened:
        raise RuntimeError(f"{model} did not run web_search (answer discarded)")
    parsed = _json_object(text)
    results, seen = [], set()
    for r in parsed.get("results") or []:
        if isinstance(r, dict) and r.get("url") and r["url"] not in seen:
            seen.add(r["url"])
            results.append({"title": str(r.get("title") or "")[:200], "url": r["url"],
                            "snippet": str(r.get("snippet") or "")[:600]})
    if not results:
        results = _sources(data) or [{"title": "", "url": p["url"], "snippet": ""} for p in opened if p["ok"]]
    u = data.get("usage") or {}
    return {"provider": "deepseek", "model": model, "answer": parsed.get("answer") or text.strip()[:4000],
            "results": results[:n], "queries": queries, "pages_opened": opened,
            "tokens": {"in": u.get("input_tokens"), "out": u.get("output_tokens")}}


FREE_ENOUGH = 3


def search(q: str, n: int = 8, *, business_id: str | None = None, run_id: str | None = None,
           source: str = "search", order: tuple | list | None = None, member: bool | None = None,
           product: str = "", before_hosted_call=None, after_hosted_call=None) -> dict:
    if looks_private(q):
        return {"provider": None, "results": [], "errors": [
            "refused: the query looks private (a credential, a workspace link, an e-mail, a card number or a "
            "workspace address) and every search provider is a third party. Search for the public question only."]}
    pref = db.get_setting("search_provider", "auto")
    errors = []
    mine = [p for p in (order or ()) if p in PROVIDERS]
    if mine:
        order = list(dict.fromkeys(mine))
    else:
        order = list(AUTO_ORDER) if pref == "auto" else [pref]
    enough = min(FREE_ENOUGH, max(1, int(n or 1))) if mine else 1
    spare: dict | None = None
    no_paid = False
    for i, prov in enumerate(order):
        if no_paid and prov in PAID:
            continue
        try:
            if prov == "deepseek":
                return deepseek_search(q, n, business_id=business_id, run_id=run_id, source=source, member=member,
                                       product=product, before_hosted_call=before_hosted_call,
                                       after_hosted_call=after_hosted_call)
            if prov == "hub" and account.capabilities().get("hub"):
                from . import pacing, robot_models
                if member is None:
                    who = pacing.initiator(source, pacing.run_of(run_id))
                else:
                    who = "member" if member else "robot"
                if who == "robot" and (why := pacing.robot_reason()):
                    raise llm.Paced(why)
                r = httpx.get(f"{config.HUB_URL}/v1/search", params={"q": q, "n": n}, timeout=120,
                              headers={"Authorization": f"Bearer {account.p34_key()}", "User-Agent": config.USER_AGENT,
                                       **robot_models.hub_headers(source, business_id, run_id, initiator=who)})
                if r.status_code >= 400 and llm.is_paced(r.status_code, r.text):
                    info = pacing.note_refusal(r.text)
                    raise llm.Paced(info.get("message") or pacing.robot_reason() or r.text[:300], code=info["code"])
                if r.status_code == 200 and r.json().get("results"):
                    out = r.json()
                    out["provider"] = "hub"
                    out["results"] = out["results"][:n]
                    return out
                errors.append(f"hub: {r.status_code}")
            elif prov == "datagw" and config.DATAGW_URL:
                from . import tier
                if tier.datagw_refusal():
                    errors.append(f"datagw: {tier.WORDS['datagw_search']}")
                    continue
                try:
                    res = _datagw_search(q, n)
                except _NoGatewaySearch:
                    res = _datagw_bing(q, n)
                if res:
                    return {"provider": "datagw", "results": res}
                errors.append("datagw: no results")
            elif prov == "bing_rss":
                res = _bing_rss(q, n)
                if res and (len(res) >= enough or i == len(order) - 1):
                    return {"provider": "bing_rss", "results": res}
                if res:
                    spare = spare or {"provider": "bing_rss", "results": res}
                    errors.append(f"bing_rss: only {len(res)} results")
                else:
                    errors.append("bing_rss: empty")
        except HostedRefused as e:
            errors.append(f"{prov}: {e}")
            no_paid = True
        except llm.BudgetExhausted as e:
            errors.append(f"{prov}: budget exhausted ({str(e)[:120]})")
            no_paid = True
        except llm.Paced:
            from . import pacing
            errors.append(f"{prov}: {pacing.WORDS['search']}")
            no_paid = True
        except Exception as e:
            errors.append(f"{prov}: {e}")
    if spare:
        return {**spare, "errors": errors}
    return {"provider": None, "results": [], "errors": errors}
