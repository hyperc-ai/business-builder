"""hcb_images: a listing's pictures to the marketplace.

Standard library only. The app copies this file into the business folder as exit/hcb_images.py (beside hcb_exit.py) and
process/hcb_images.py (beside hcb_process.py), and keeps each copy up to date while nobody edited it.

A marketplace keeps the pictures itself: it takes a file and gives an address, and the listing names that address. A link
to the workspace is never one. The upload happens BEFORE act(), in decide():

    from hcb_images import hosted, prepare

    def decide(state):
        wait = prepare(state)                              # {position id: why it waits}: at most 20 s of uploads a look
        out = []
        for p in state["positions"]:
            if p["id"] in wait and p["price"] is None:
                out.append({"position": p["id"], "action": "hold", "reason": wait[p["id"]]})
                continue
            out.append(price_of(p))
            if p["content"]["changed"] and p["id"] not in wait:
                out.append({"position": p["id"], "action": "revise", "reason": "its title, text or pictures changed"})
        return out

    def act(decision):
        c = decision.get("content")                        # {sha, title, description, aspects {name: [values]}, category,
                                                           # condition, images [{id, path, alt, …}, …]}
        if c:                                              # (the act that makes the listing, and `revise`: no other)
            at = hosted("ebay", ACCOUNT, [i["id"] for i in c["images"]])
            urls = [at[i["id"]]["url"] for i in c["images"]]     # in this order: the first one is the main picture
            listing = put_up(decision, c, urls)            # (yours; decision["listed_ref"]: the listing that is up)
            return {"ok": True, "venue_ref": listing, "content_sha": c["sha"]}    # this content is on the listing now
        reprice(decision)                                  # a new price of a listing that is up: the price alone

An act that carries `content` answers with `content_sha`: without it the app writes down that the listing went up without
its text and pictures. A new price carries none, so never ask for a picture's address there: an address at eBay counts for
30 days, and what is up shows its pictures all the same.

prepare() uploads only when the app says "auto" and the member allowed it (state["content"]["allowed"]): a dry run and
checklist mode upload nothing. act() never uploads: one slow file there would hold every other price back.

eBay: the access token comes from the plan's Vault entry (`ebay-seller`: skills/listing-images.md §6). Your own calls to
eBay use the same: `ebay_token(ACCOUNT)`. `token=` takes another one, or a function that gives it. Etsy: `token=` and
`api_key=` are yours to give, and a picture belongs to a listing, so a draft listing comes first: `listing=draft_of`, a
function that gives the id of the position's DRAFT, never of a listing that is up (its pictures would change before the
app said so). act() puts a picture that Etsy has on a listing by its `venue_id`, the listing_image_id. Another
marketplace: `upload=send`, a function (path, image, position) that uploads one file and gives its address, or an Address:
send the file at `path`, a copy that is gone afterwards. What a camera wrote into a photo (where, when, serial numbers)
is taken out of every file that leaves this way.

Thousands of pictures: a process step does it, so no price waits: `prepare(pictures_state(), seconds=600)`.
"""
from __future__ import annotations

import base64
import collections
import contextlib
import datetime
import hashlib
import http.client
import json
import os
import pathlib
import re
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from typing import Any, Callable, Iterable

KIT_VERSION = 1
API = {"ebay": "https://apim.ebay.com", "ebay_sandbox": "https://apim.sandbox.ebay.com",
       "etsy": "https://openapi.etsy.com",
       "ebay_token": "https://api.ebay.com", "ebay_sandbox_token": "https://api.sandbox.ebay.com"}
EBAY_SCOPES = ("https://api.ebay.com/oauth/api_scope/sell.inventory "
               "https://api.ebay.com/oauth/api_scope/sell.fulfillment")
LOOK_S = 20.0
TIMEOUT_S = 60.0
FILE_MAX = 20 * 1024 * 1024
EBAY_CALLS, EBAY_PER_S = 50, 5.0
ETSY_FIRST_PER_S = 5
NO_KEY_TRIES, NO_KEY_S = 2, 2.0
RETRY_S, RETRY_MAX_S = 60.0, 3600.0
POSITIONS_A_CALL = 50
MIMES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}

WORDS = {
    "wait": "pictures are being uploaded",
    "failed": "a picture could not be uploaded: {why}",
    "sign_in": "the marketplace did not accept the account's sign-in ({why})",
    "status": "it answered {status}: {why}",
    "network": "no answer ({why})",
    "no_url": "it gave no address for the picture",
    "file": "{path}: not a picture file of this business",
    "changed": "{path} is no longer the picture the app checked",
    "too_big": "{path} is over 20 MB",
    "notes": "{path}: what the camera wrote into it (where, when, serial numbers) could not be taken out",
    "limit": "the marketplace's limit is reached: tried again in {s} s",
    "today": "the marketplace takes no more requests today",
    "no_token": "it gave no access token",
    "no_entry": "the access to the marketplace is not set up yet (the Vault entry “{account}” is missing)",
    "entry": "the Vault entry “{account}” needs the App ID as its username, and as its secret the Cert ID, a space and the "
             "refresh token",
    "etsy_token": "Etsy: prepare() needs token=, an access token or a function that gives one, and api_key=",
    "etsy_listing": "Etsy: prepare() needs listing=, a function that gives the position's draft listing id",
    "upload": "{venue}: prepare() needs upload=, a function that sends one file to the marketplace",
}


class AppError(Exception):
    """The app refused the call: every error in its words."""

    def __init__(self, status: int, errors: list, *, unavailable: bool = False):
        super().__init__("; ".join(str(e) for e in errors) or f"HTTP {status}")
        self.status, self.errors, self.unavailable = status, errors, unavailable


class UploadError(Exception):
    """The marketplace did not take the picture."""

    def __init__(self, words: str, *, status: int = 0, sign_in: bool = False, retry_s: float | None = None):
        super().__init__(words)
        self.words, self.status, self.sign_in, self.retry_s = words, status, sign_in, retry_s


class Address(str):
    """The marketplace's address of a picture, with its own id of it and the day it drops one that no listing uses."""
    venue_id: str = ""
    expires_at: float | None = None

    def __new__(cls, url: str, venue_id: Any = "", expires_at: float | None = None) -> "Address":
        a = super().__new__(cls, url)
        a.venue_id, a.expires_at = str(venue_id or ""), expires_at
        return a



def call(cmd: str, body: dict | None = None, *, timeout: float = 60.0) -> Any:
    """POST /api/agent/<cmd> as this script (HCB_URL, HCB_HOME/agent.token, HCB_BUSINESS, HCB_SCRIPT)."""
    url = os.environ.get("HCB_URL", "http://127.0.0.1:8800").rstrip("/") + f"/api/agent/{cmd}"
    tok = (os.environ.get("HCB_AGENT_TOKEN") or "").strip()
    if not tok:
        home = os.environ.get("HCB_HOME") or os.path.expanduser("~/.hyperc-business")
        with open(os.path.join(home, "agent.token"), encoding="utf-8") as fh:
            tok = fh.read().strip()
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-HCB-Token": tok, "X-HCB-Business": os.environ.get("HCB_BUSINESS", ""),
        "X-HCB-Run": os.environ.get("HCB_RUN", ""), "X-HCB-Script": os.environ.get("HCB_SCRIPT", "")})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            detail = json.loads(raw).get("detail")
        except (ValueError, AttributeError):
            detail = raw
        errs = detail.get("errors") if isinstance(detail, dict) else None
        raise AppError(e.code, errs or [detail], unavailable=isinstance(detail, dict) and
                       bool(detail.get("unavailable"))) from None


def vault(name: str, field: str = "secret", *, refused: str = "") -> Any:
    """A Vault entry's field (never printed, never written to a file)."""
    ask = {"name": name, "field": field, **({"refused": hashlib.sha256(refused.encode()).hexdigest()[:16]} if refused else {})}
    for n in range(NO_KEY_TRIES, -1, -1):
        try:
            got = call("vault_get", ask).get("value") or ""
            return got if isinstance(got, dict) else str(got)
        except AppError as e:
            if not n or not e.unavailable:
                raise
            time.sleep(NO_KEY_S)
    raise AssertionError("unreachable")


def hosted(venue: str, account: str, images: Iterable[int]) -> dict[int, dict]:
    """{picture id: {url, venue_id, expires_at}} of those this account of the marketplace has now."""
    ids = [int(i) for i in images]
    if not ids:
        return {}
    got = call("image_hosted", {"venue": venue, "account": account, "images": ids}).get("hosted") or {}
    return {int(k): v for k, v in got.items()}


def pictures_state() -> dict:
    """For a process step: the part of the exit system's state that prepare() reads, {mode, content, positions}."""
    st = call("listing_content", {"waiting": True})
    if os.environ.get("HCB_PROCESS_DRY") == "1" or "--dry" in sys.argv:
        st["mode"] = "dry"
    return st


def save_hosted(venue: str, account: str, rows: list[dict]) -> int:
    """Keep the addresses the marketplace gave: [{image, url, venue_id, expires_at}]."""
    out = 0
    for i in range(0, len(rows), 200):
        out += int(call("image_hosted", {"venue": venue, "account": account, "save": rows[i:i + 200]}).get("saved") or 0)
    return out



def _root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent.parent


def read_picture(path: str | os.PathLike, sha256: str = "", camera: bool = True) -> tuple[str, bytes, str]:
    """(the file's name, its bytes, its type) of a picture in the business folder."""
    p = pathlib.Path(path)
    p = p if p.is_absolute() else _root() / p
    mime = MIMES.get(p.suffix.lower())
    if not mime or p.is_symlink() or not p.is_file() or _root() not in p.resolve().parents:
        raise UploadError(WORDS["file"].format(path=path))
    if p.stat().st_size > FILE_MAX:
        raise UploadError(WORDS["too_big"].format(path=path))
    data = p.read_bytes()
    if sha256 and hashlib.sha256(data).hexdigest() != sha256:
        raise UploadError(WORDS["changed"].format(path=path))
    if camera:
        try:
            data = without_notes(data)
        except (struct.error, LookupError, ValueError):
            raise UploadError(WORDS["notes"].format(path=path)) from None
    return p.name, data, mime


_AI_MARK = re.compile(rb"compositeWithTrainedAlgorithmicMedia|trainedAlgorithmicMedia")
_JPEG_KEEPS = {0xE0: b"JFIF\0", 0xE2: b"ICC_PROFILE\0", 0xEE: b"Adobe"}
_PNG_DROPS = (b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME", b"caBX")


def without_notes(data: bytes) -> bytes:
    """The same picture, to the pixel, without what a camera or a program noted in its file: where and when it was taken, serial numbers, names, a small copy of it, a film behind it."""
    found = _AI_MARK.search(data)
    xmp = b"" if not found else (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
        b'rdf:about="" xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"><Iptc4xmpExt:DigitalSourceType>'
        b"http://cv.iptc.org/newscodes/digitalsourcetype/" + found[0] +
        b"</Iptc4xmpExt:DigitalSourceType></rdf:Description></rdf:RDF></x:xmpmeta>")
    if data[:2] == b"\xff\xd8":
        return _jpeg(data, xmp)
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return _png(data, xmp)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _webp(data, xmp)
    return data


def _turned(tiff: bytes) -> bytes:
    e = {b"II": "<", b"MM": ">"}[tiff[:2]]
    at, = struct.unpack_from(e + "I", tiff, 4)
    for i in range(struct.unpack_from(e + "H", tiff, at)[0]):
        tag, kind, _n, v = struct.unpack_from(e + "HHIH", tiff, at + 2 + 12 * i)
        if tag == 0x0112 and kind == 3 and 2 <= v <= 8:
            return b"MM\0*\0\0\0\x08\0\x01" + struct.pack(">HHIHHI", 0x0112, 3, 1, v, 0, 0)
    return b""


def _jpeg(data: bytes, xmp: bytes) -> bytes:
    def note(body: bytes) -> bytes:
        return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
    first, rest, turn, at = b"", bytearray(), b"", 2
    while True:
        while data[at:at + 2] == b"\xff\xff":
            at += 1
        if data[at] != 0xFF:
            raise ValueError("no marker")
        kind = data[at + 1]
        if kind == 0xD9:
            rest += b"\xff\xd9"
            break
        end = at + 2 + struct.unpack_from(">H", data, at + 2)[0]
        seg, body = data[at:end], data[at + 4:end]
        if kind == 0xE1 and body[:6] == b"Exif\0\0":
            with contextlib.suppress(struct.error, LookupError):
                turn = _turned(body[6:])
        if kind == 0xE0 and not rest and not first and body.startswith(b"JFIF\0"):
            first = seg
        elif not (0xE0 <= kind <= 0xEF or kind == 0xFE) or kind in _JPEG_KEEPS and body.startswith(_JPEG_KEEPS[kind]):
            rest += seg
        at = end
        if kind == 0xDA:
            m = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]").search(data, at)
            rest += data[at:m.start() if m else len(data)]
            if not m:
                break
            at = m.start()
    return b"\xff\xd8" + first + (note(b"Exif\0\0" + turn) if turn else b"") + (
        note(b"http://ns.adobe.com/xap/1.0/\0" + xmp) if xmp else b"") + bytes(rest)


def _png(data: bytes, xmp: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    out, at, turn = [], 8, b""
    while at < len(data):
        n, kind = struct.unpack_from(">I4s", data, at)
        if kind == b"eXIf":
            with contextlib.suppress(struct.error, LookupError):
                turn = _turned(data[at + 8:at + 8 + n])
        elif kind not in _PNG_DROPS:
            out.append(data[at:at + 12 + n])
        at += 12 + n
        if kind == b"IEND":
            break
    return data[:8] + out[0] + (chunk(b"eXIf", turn) if turn else b"") + (
        chunk(b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0" + xmp) if xmp else b"") + b"".join(out[1:])


def _webp(data: bytes, xmp: bytes) -> bytes:
    out, at, turn, big = [], 12, b"", False
    while at + 8 <= len(data):
        kind, n = struct.unpack_from("<4sI", data, at)
        body = data[at + 8:at + 8 + n]
        if kind == b"EXIF":
            with contextlib.suppress(struct.error, LookupError):
                turn = _turned(body[6:] if body[:6] == b"Exif\0\0" else body)
        elif kind != b"XMP ":
            big = big or kind == b"VP8X"
            out.append((kind, body))
        at += 8 + n + n % 2
    if big:
        body = out[0][1]
        out[0] = (b"VP8X", bytes([body[0] & ~0x0C | (8 if turn else 0) | (4 if xmp else 0)]) + body[1:])
        out += [(k, v) for k, v in ((b"EXIF", turn), (b"XMP ", xmp)) if v]
    raw = b"WEBP" + b"".join(k + struct.pack("<I", len(v)) + v + b"\0" * (len(v) % 2) for k, v in out)
    return b"RIFF" + struct.pack("<I", len(raw)) + raw


def multipart(fields: dict[str, Any], files: list[tuple[str, str, bytes, str]]) -> tuple[str, bytes]:
    """(the Content-Type, the body) of a multipart/form-data request: `fields` {name: value}, `files` [(name, file name, bytes, type)]."""
    def q(s: Any) -> str:
        return re.sub(r"[\r\n]+", " ", str(s)).replace("\\", "\\\\").replace('"', '\\"')
    edge = "hcb" + uuid.uuid4().hex
    while any(edge.encode() in f[2] for f in files):
        edge = "hcb" + uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += f'--{edge}\r\nContent-Disposition: form-data; name="{q(k)}"\r\n\r\n{v}\r\n'.encode()
    for name, file, data, mime in files:
        out += (f'--{edge}\r\nContent-Disposition: form-data; name="{q(name)}"; filename="{q(file)}"\r\n'
                f"Content-Type: {mime}\r\n\r\n").encode() + data + b"\r\n"
    return f"multipart/form-data; boundary={edge}", bytes(out + f"--{edge}--\r\n".encode())


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **kw: Any) -> None:
        return None


def _post(url: str, headers: dict, kind: str, body: bytes, timeout: float) -> tuple[dict, Any]:
    """(the answer's headers, its JSON)."""
    timeout, box = max(0.5, timeout), {}

    def run() -> None:
        try:
            box["v"] = _request(url, headers, kind, body, timeout)
        except Exception as e:
            box["e"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if "e" in box:
        raise box["e"]
    if "v" not in box:
        raise UploadError(WORDS["network"].format(why=f"{round(timeout)} s"))
    return box["v"]


def _request(url: str, headers: dict, kind: str, body: bytes, timeout: float) -> tuple[dict, Any]:
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Accept": "application/json", **headers, "Content-Type": kind})
    try:
        with urllib.request.build_opener(_Stay).open(req, timeout=timeout) as r:
            raw, head = r.read(2_000_000), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        head = {k.lower(): v for k, v in (e.headers or {}).items()}
        why = _said(e.read(20_000))
        if e.code in (401, 403):
            raise UploadError(WORDS["sign_in"].format(why=why or e.code), status=e.code, sign_in=True) from None
        err = UploadError(WORDS["status"].format(status=e.code, why=why or "no reason"), status=e.code,
                          retry_s=_num(head.get("retry-after")) if e.code in (429, 503) else None)
        err.head = head
        raise err from None
    except (OSError, http.client.HTTPException) as e:
        raise UploadError(WORDS["network"].format(why=getattr(e, "reason", None) or type(e).__name__)) from None
    try:
        return head, json.loads(raw or b"{}")
    except ValueError:
        return head, {}


def _said(raw: bytes) -> str:
    """The marketplace's own reason, short: its JSON's message, else its first words."""
    text = raw.decode(errors="replace")
    try:
        d = json.loads(text)
        e = (d.get("errors") or [d])[0] if isinstance(d, dict) else {}
        text = (e.get("longMessage") or e.get("message") or e.get("error_description") or e.get("error") or "") \
            if isinstance(e, dict) else str(e)
    except (ValueError, LookupError, TypeError):
        text = re.sub(r"<[^>]*>", " ", text)
    return " ".join(str(text).split())[:200]


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Pace:
    """At most `n` requests in any `per` seconds."""

    def __init__(self, n: int, per: float):
        self.n, self.per, self.not_before = n, per, 0.0
        self.sent: collections.deque = collections.deque()

    def wait(self, most: float) -> bool:
        now = time.monotonic()
        while self.sent and now - self.sent[0] >= self.per:
            self.sent.popleft()
        s = self.not_before - now
        if len(self.sent) >= self.n:
            s = max(s, self.per - (now - self.sent[len(self.sent) - self.n]))
        if s > most:
            return False
        if s > 0:
            time.sleep(s)
        self.sent.append(time.monotonic())
        return True

    def hold(self, s: float) -> None:
        self.not_before = max(self.not_before, time.monotonic() + max(0.0, s))

    def left(self) -> float:
        return max(0.0, self.not_before - time.monotonic())


_paces: dict[tuple, Pace] = {}


def _pace(venue: str, who: str, n: int, per: float) -> Pace:
    return _paces.setdefault((venue, hashlib.sha256(who.encode()).hexdigest()[:12]), Pace(n, per))


def _go(pace: Pace, most: float) -> None:
    if not pace.wait(most):
        raise UploadError(WORDS["limit"].format(s=round(pace.left()) or 1), status=429, retry_s=pace.left() or 1.0)


def _slower(pace: Pace, e: UploadError) -> None:
    if e.status in (429, 503):
        pace.hold(e.retry_s if e.retry_s is not None else pace.per)


_tokens: dict[str, tuple[str, float]] = {}
_given: dict[str, str] = {}


def _read(account: str, field: str = "secret", new: bool = False) -> Any:
    """What the account's Vault entry holds."""
    old = _given.get(account) if new else ""
    try:
        return vault(account, field, **({"refused": old} if old else {}))
    except AppError as e:
        raise UploadError(WORDS["no_entry"].format(account=account) if "no vault entry" in str(e) else str(e),
                          status=503 if e.unavailable else 0, sign_in=e.status == 422) from None


def ebay_token(account: str, sandbox: bool = False, *, timeout: float = 20.0, new: bool = False) -> str:
    secret = _read(account, new=new).split()
    if len(secret) == 1:
        _given[account] = secret[0]
        return secret[0]
    who = vault(account, "username").strip()
    if len(secret) != 2 or not who:
        raise UploadError(WORDS["entry"].format(account=account), sign_in=True)
    key = hashlib.sha256("\0".join((who, *secret, str(sandbox))).encode()).hexdigest()
    kept, until = _tokens.get(key) or ("", 0.0)
    if kept and not new and time.monotonic() < until:
        return kept
    if _down(("token", key)):
        raise UploadError(_down(("token", key)), sign_in=True)
    try:
        _, d = _post(API["ebay_sandbox_token" if sandbox else "ebay_token"] + "/identity/v1/oauth2/token",
                     {"Authorization": "Basic " + base64.b64encode(f"{who}:{secret[0]}".encode()).decode()},
                     "application/x-www-form-urlencoded",
                     urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": secret[1],
                                             "scope": EBAY_SCOPES}).encode(), timeout)
        tok = d.get("access_token") if isinstance(d, dict) else None
        if not tok:
            raise UploadError(WORDS["no_token"])
    except UploadError as e:
        _tokens.pop(key, None)
        if e.status not in (400, 401, 403):
            raise
        why = e.words if e.sign_in else WORDS["sign_in"].format(why=e.words)
        _fail(("token", key), why)
        raise UploadError(why, status=e.status, sign_in=True) from None
    _failed.pop(("token", key), None)
    _tokens[key] = (str(tok), time.monotonic() + max(60.0, (_num(d.get("expires_in")) or 7200.0) - 300.0))
    return str(tok)


def ebay_upload(path: str | os.PathLike, token: str, sandbox: bool = False, *, sha256: str = "",
                timeout: float = TIMEOUT_S, seller: str = "", camera: bool = True) -> Address:
    name, data, mime = read_picture(path, sha256, camera)
    pace = _pace("ebay_sandbox" if sandbox else "ebay", seller or token, EBAY_CALLS, EBAY_PER_S)
    end = time.monotonic() + timeout
    _go(pace, timeout)
    try:
        head, d = _post(API["ebay_sandbox" if sandbox else "ebay"] + "/commerce/media/v1_beta/image/create_image_from_file",
                        {"Authorization": f"Bearer {token}"}, *multipart({}, [("image", name, data, mime)]),
                        end - time.monotonic())
    except UploadError as e:
        _slower(pace, e)
        raise
    url = d.get("imageUrl") if isinstance(d, dict) else None
    if not url:
        raise UploadError(WORDS["no_url"])
    return Address(url, (head.get("location") or "").rstrip("/").rsplit("/", 1)[-1], _when(d.get("expirationDate")))


def _when(iso: Any) -> float | None:
    try:
        t = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


def etsy_access(account: str, *, new: bool = False) -> tuple[str, str]:
    """(token, api_key) of a shop whose access the app renews: its Vault entry gives the headers to send."""
    head = _read(account, "headers", new)
    head = {str(k).lower(): str(v) for k, v in head.items()} if isinstance(head, dict) else {}
    token, key = head.get("authorization", "").removeprefix("Bearer "), head.get("x-api-key", "")
    if not token or not key:
        raise UploadError(WORDS["etsy_token"], sign_in=True)
    _given[account] = token
    return token, key


def _renewed(account: str) -> bool:
    """Whether the app renews this account's access: then its Vault entry gives headers."""
    if account and account not in _given:
        try:
            etsy_access(account)
        except UploadError as e:
            return e.status == 503
        except Exception:
            return False
    return account in _given


def etsy_upload(path: str | os.PathLike, shop_id: Any, listing_id: Any, token: str, api_key: str, rank: int = 1, *,
                sha256: str = "", alt: str = "", overwrite: bool = False, timeout: float = TIMEOUT_S,
                camera: bool = True) -> Address:
    """One picture onto an Etsy listing, a draft (uploadListingImage): its address there, with `.venue_id`, the listing_image_id."""
    name, data, mime = read_picture(path, sha256, camera)
    ids = [int(shop_id), int(listing_id)]
    pace = _pace("etsy", api_key, ETSY_FIRST_PER_S, 1.0)
    end = time.monotonic() + timeout
    _go(pace, timeout)
    try:
        head, d = _post(f"{API['etsy']}/v3/application/shops/{ids[0]}/listings/{ids[1]}/images",
                        {"Authorization": f"Bearer {token}", "x-api-key": api_key},
                        *multipart({"rank": int(rank), **({"overwrite": "true"} if overwrite else {}),
                                    **({"alt_text": alt[:500]} if alt else {})}, [("image", name, data, mime)]),
                        end - time.monotonic())
    except UploadError as e:
        _etsy_limits(pace, getattr(e, "head", {}))
        _slower(pace, e)
        raise
    _etsy_limits(pace, head)
    url = d.get("url_fullxfull") if isinstance(d, dict) else None
    if not url:
        raise UploadError(WORDS["no_url"])
    return Address(url, d.get("listing_image_id"))


def _etsy_limits(pace: Pace, head: dict) -> None:
    """Etsy says with every answer how many requests a second and a day the app key has, and how many are left."""
    n = _num(head.get("x-limit-per-second"))
    if n and n >= 1:
        pace.n = int(n)
    if _num(head.get("x-remaining-this-second")) == 0:
        pace.hold(1.0)
    if _num(head.get("x-remaining-today")) == 0:
        pace.hold(RETRY_MAX_S)



_failed: dict[tuple, dict] = {}


def _down(key: tuple) -> str:
    f = _failed.get(key)
    return f["why"] if f and time.monotonic() < f["until"] else ""


def _fail(key: tuple, why: str) -> None:
    if len(_failed) >= 2000:
        _failed.clear()
    n = int((_failed.get(key) or {}).get("n") or 0) + 1
    _failed[key] = {"n": n, "why": why, "until": time.monotonic() + min(RETRY_S * 2 ** (n - 1), RETRY_MAX_S)}


def _pictures(c: dict) -> list[dict]:
    """The pictures of a content and of each item of a grouped line, each once, in their order."""
    out: dict[int, dict] = {}
    for part in (c, *(c.get("items") or [])):
        for i in (part or {}).get("images") or []:
            out.setdefault(int(i["id"]), i)
    return list(out.values())


def prepare(state: dict, *, token: str | Callable[[], str] | None = None, api_key: str = "", shop_id: Any = "",
            listing: Callable[[dict], Any] | None = None, upload: Callable[[str, dict, dict], Any] | None = None,
            sandbox: bool = False, seconds: float = LOOK_S) -> dict[str, str]:
    """The pictures of the positions about to be listed, then of the listings whose content changed, to the marketplace: at most `seconds` a look, each address saved at once."""
    head = state.get("content") or {}
    if not head:
        return {}
    venue, account = head.get("venue") or "", head.get("account") or ""
    mine = False
    if upload is None:
        if venue == "etsy" and listing is None:
            raise ValueError(WORDS["etsy_listing"])
        if venue == "etsy" and (token is None or not api_key) and not (mine := token is None and not api_key and _renewed(account)):
            raise ValueError(WORDS["etsy_token"])
        if venue not in ("ebay", "etsy"):
            raise ValueError(WORDS["upload"].format(venue=venue))
    if state.get("mode") != "auto" or not head.get("allowed"):
        return {}
    want = [p for p in state.get("positions") or [] if isinstance(p.get("content"), dict) and
            p["content"].get("state") in ("ready", "used") and not p["content"].get("hosted") and
            (p.get("price") is None or p["content"].get("changed"))]
    want.sort(key=lambda p: p.get("price") is not None)
    if not want:
        return {}
    end = time.monotonic() + max(0.0, float(seconds))
    waits = {p["id"]: WORDS["wait"] for p in want}
    got: dict[str, str] = {}

    def left() -> float:
        return end - time.monotonic()

    def secret(new: bool = False) -> str:
        if mine and ("t" not in got or new):
            got["t"], got["key"] = etsy_access(account, new=new)
        elif "t" not in got or new:
            got["t"] = token() if callable(token) else token or ebay_token(account, sandbox, new=new,
                                                                          timeout=max(1.0, min(20.0, left())))
        return got["t"]

    def send(img: dict, p: dict, rank: int, where: Any) -> Address:
        sha, camera = img.get("sha256") or "", img.get("camera", True)
        if upload is not None:
            name, data, _mime = read_picture(img["path"], sha, camera)
            with tempfile.TemporaryDirectory(prefix="hcb-picture-") as d:
                f = pathlib.Path(d) / name
                f.write_bytes(data)
                a = upload(str(f), img, p)
            return a if isinstance(a, Address) else Address(str(a))

        def go() -> Address:
            if venue == "ebay":
                return ebay_upload(img["path"], secret(), sandbox, sha256=sha, timeout=left(), seller=account, camera=camera)
            return etsy_upload(img["path"], shop_id, where, secret(), got.get("key") or api_key, rank, sha256=sha,
                               alt=img.get("alt") or "", overwrite=p.get("price") is None, timeout=left(), camera=camera)
        try:
            return go()
        except UploadError as e:
            if e.status != 401 or token is not None or got.get("again"):
                raise
        got["again"] = "1"
        secret(new=True)
        return go()

    for n in range(0, len(want), POSITIONS_A_CALL):
        if left() <= 0:
            break
        some = want[n:n + POSITIONS_A_CALL]
        try:
            full = call("listing_content", {"positions": [p["id"] for p in some]}, timeout=max(1.0, left()))
            pics = {p["id"]: _pictures(full[p["id"]]) for p in some if full.get(p["id"])}
            have = hosted(venue, account, {int(i["id"]) for x in pics.values() for i in x})
        except (AppError, OSError) as e:
            _say(f"the listing content was not read: {e}")
            break
        for p in some:
            if p["id"] not in pics:
                continue
            why, where = "", None
            for rank, img in enumerate(pics[p["id"]], 1):
                iid = int(img["id"])
                if iid in have:
                    continue
                key = (venue, account, iid)
                why = why or _down(key)
                if _down(key) or left() <= 0:
                    continue
                try:
                    if venue == "etsy" and upload is None and where is None:
                        where = listing(p)
                    a = send(img, p, rank, where)
                    row = {"image": iid, "url": str(a), "venue_id": a.venue_id, "expires_at": a.expires_at}
                    save_hosted(venue, account, [row])
                    have[iid] = row
                    _failed.pop(key, None)
                except Exception as e:
                    if isinstance(e, UploadError) and (e.sign_in or e.status in (429, 503)):
                        said = e.words if e.sign_in else WORDS["wait"]
                        _say(e.words)
                        if e.sign_in:
                            with contextlib.suppress(AppError, OSError):
                                call("image_hosted", {"venue": venue, "account": account, "refused": e.words[:200]}, timeout=10)
                        return _open(waits, want, pics, have, said)
                    if left() <= 0 and isinstance(e, UploadError) and not e.status:
                        break
                    why = WORDS["failed"].format(why=e.words if isinstance(e, UploadError) else
                                                 f"{type(e).__name__}: {str(e)[:150]}")
                    _say(f"{p['id']}, picture {iid}: {why}")
                    _fail(key, why)
            if all(int(i["id"]) in have for i in pics[p["id"]]):
                p["content"]["hosted"] = True
                waits.pop(p["id"], None)
            elif why:
                waits[p["id"]] = why[:450]
    return waits


def _open(waits: dict, want: list[dict], pics: dict, have: dict, why: str) -> dict[str, str]:
    """What still waits when a look's uploads end at once, each with `why`."""
    for p in want:
        x = pics.get(p["id"])
        if x is not None and all(int(i["id"]) in have for i in x):
            p["content"]["hosted"] = True
            waits.pop(p["id"], None)
        elif p["id"] in waits and waits[p["id"]] == WORDS["wait"]:
            waits[p["id"]] = why[:450]
    return waits


def _say(line: str) -> None:
    print(f"[pictures] {line}", file=sys.stderr, flush=True)
