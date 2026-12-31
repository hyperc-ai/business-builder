from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import pathlib
import re
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.robotparser
import uuid
import zlib
from html.parser import HTMLParser
from typing import Any, Callable, Iterable

import httpx
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from . import caller, content_rights as rights, db, events, member_tasks, psl, site_limits, websearch, workflow_schema
from .content_rights import Invalid, Refused
from .images_child import PIXELS_MAX

router = APIRouter()

SIGNAL = rights.SIGNAL
CATEGORY = "image_origin"
ORIGIN_REF = "images:origin"
FOLDER = "images"
KIT_SRC = pathlib.Path(__file__).resolve().parent / "data" / "exit_kit" / "hcb_images.py"
SUBDIRS = {"source": "source", "shot": "source", "upload": "source", "made": "made", "listing": "listing"}
TEXT_DIR, THUMB_DIR = "texts", "thumbs"
KINDS = tuple(SUBDIRS)
STATES = ("usable", "held", "rejected")
SIZE_MAX = 20 * 1024 * 1024
TEXT_MAX = 400_000
PAGE_MAX = 6 * 1024 * 1024
THUMB_PX = 320
NEAR_BITS = 4
BATCH_MAX = 500
LIST_MAX = 200
HOPS = 5
READ_S = 300
PACE_S = 1.0
FETCH_LANES = 4
TRIES = 3
PARKS_MAX = 20
ROOM_WAIT_S = 3600
ROBOTS_TTL_S, ROBOTS_MAX = 86400, 300
SHOWS_TTL_S = 600
SUMS_MAX = 5000
JOBS_KEEP_D = 90
CHILD_S = 60
CHILD_ENV = ("PATH", "LANG", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
WAIT_POLL_S = 3
LONG_WAIT_S = 300
DAY = 86400
AGENT = "HyperC-Business-Builder"
UNFINISHED = ("queued", "running")

db.register_schema("""
CREATE TABLE IF NOT EXISTS image_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  dhash TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,
  path TEXT NOT NULL,
  mime TEXT NOT NULL,
  width INTEGER NOT NULL DEFAULT 0,
  height INTEGER NOT NULL DEFAULT 0,
  size INTEGER NOT NULL DEFAULT 0,
  how TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  prompt TEXT NOT NULL DEFAULT '',
  cost REAL,
  unit TEXT NOT NULL DEFAULT '',
  real TEXT NOT NULL DEFAULT '',
  edited INTEGER NOT NULL DEFAULT 0,
  edits TEXT NOT NULL DEFAULT '[]',

  state TEXT NOT NULL DEFAULT 'held',
  held_why TEXT NOT NULL DEFAULT '',
  check_state TEXT NOT NULL DEFAULT '',
  check_note TEXT NOT NULL DEFAULT '',
  alt TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT '',
  origin_by TEXT NOT NULL DEFAULT '', origin_at REAL,
  ai TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL,
  UNIQUE (business_id, sha256)
);
CREATE INDEX IF NOT EXISTS image_files_state ON image_files(business_id, state, id);
CREATE INDEX IF NOT EXISTS image_files_sha ON image_files(sha256);
CREATE TABLE IF NOT EXISTS image_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  image_id INTEGER NOT NULL,
  parent_id INTEGER,
  grant_id INTEGER,
  page_url TEXT NOT NULL DEFAULT '',
  source_url TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS image_links_image ON image_links(image_id);
CREATE INDEX IF NOT EXISTS image_links_parent ON image_links(parent_id);
CREATE INDEX IF NOT EXISTS image_links_source ON image_links(business_id, source_url);
CREATE TABLE IF NOT EXISTS image_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  run_id TEXT,
  op TEXT NOT NULL,
  lane TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  prompt TEXT NOT NULL DEFAULT '',
  size TEXT NOT NULL DEFAULT '',
  aspect TEXT NOT NULL DEFAULT '',
  refs TEXT NOT NULL DEFAULT '[]',
  url TEXT NOT NULL DEFAULT '',
  page_url TEXT NOT NULL DEFAULT '',
  key_sha TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',
  image_id INTEGER,
  est_cost REAL, cost REAL,
  unit TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  tries INTEGER NOT NULL DEFAULT 0,
  parked INTEGER NOT NULL DEFAULT 0,
  not_before REAL NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, started_at REAL, ended_at REAL
);
CREATE INDEX IF NOT EXISTS image_jobs_due ON image_jobs(status, lane, not_before);
CREATE INDEX IF NOT EXISTS image_jobs_business ON image_jobs(business_id, id);
CREATE INDEX IF NOT EXISTS image_jobs_key ON image_jobs(business_id, key_sha);
CREATE INDEX IF NOT EXISTS image_jobs_turn ON image_jobs(business_id, lane, started_at);
CREATE TABLE IF NOT EXISTS source_texts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  page_url TEXT NOT NULL,
  grant_id INTEGER,
  path TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  chars INTEGER NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL,
  UNIQUE (business_id, page_url, sha256)
);
""")
TABLES = ("image_files", "image_links", "image_jobs", "source_texts")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

PRESETS: dict[str, dict[str, Any]] = {
    "ebay": {"side": 1600, "min": 500, "max": 24,
             "source": "https://www.ebay.com/help/policies/listing-policies/picture-policy?id=4370"},
    "etsy": {"side": 2000, "min": 635, "source": "https://help.etsy.com/hc/en-us/articles/115015663347"},
    "amazon": {"canvas": 2000, "fill": 0.85, "trim": True, "min": 1000, "white": True,
               "source": "https://sell.amazon.com/blog/product-photos"},
    "bricklink": {"box": [800, 600], "source": "https://www.bricklink.com/help.asp?helpID=26"},
    "shopify": {"side": 2048, "alpha": True, "source": "https://www.shopify.com/legal/aup"},
}
ANY = {"side": 2000}
SITE_FLAGS = {"side": (100, 10_000), "square": (100, 6000), "min": (1, 10_000), "max_mb": (0.05, 20.0)}
AI_MARKS = ("trainedAlgorithmicMedia", "compositeWithTrainedAlgorithmicMedia")
_AI_CODE = "http://cv.iptc.org/newscodes/digitalsourcetype/"

WORDS: dict[str, Any] = {
    "state": {"usable": "Can be used", "held": "On hold", "rejected": "Rejected"},
    "badge": {"member": "Your photo", "own": "Your picture", "source": "From {site}", "made": "Made with AI",
              "listing": "Prepared for {venue}", "unknown": "Origin unknown", "edited": "Changed with AI",
              "cutout": "Cut out on white"},
    "why": {
        "gone": "The picture is not there any more.", "text": "The text is not there any more.",
        "file": "Its file is missing.", "changed": "Its file was changed after it was saved. Add the picture again.",
        "rejected": "It was rejected.", "rejected_note": "It was rejected: {note}",
        "unknown": "Nobody has said yet where it is from. The member says so on the Pictures page.",
        "parent": "It was made from picture #{id}, which cannot be used: {why}",
        "parents": "It is not known any more which picture it was made from.",
    },
    "err": {
        "none": "Name at least one {what}.", "many": "At most {n} {what} at once.",
        "what": {"url": "address", "path": "file", "id": "picture", "job": "job"},
        "url": "{url}: only a web address (http or https) can be fetched",
        "page": "--page: the address of the page the pictures are on. The permission is for that page’s site",
        "path": "{path}: a file inside this business’s folder, not a link",
        "path_gone": "{path}: there is no such file", "path_big": "{path}: larger than {mb} MB",
        "big": "The file is larger than 20 MB.",
        "pixels": "The picture has more than 50 megapixels.",
        "type": "This is not a picture the app takes. PNG, JPEG, WebP and still GIF files are taken.",
        "type_more": "This is not a picture the app can open.", "moving": "A moving picture is not taken.",
        "read": "The picture could not be read: {why}.",
        "decoder": "The picture could not be opened just now ({why}).", "src": "the picture’s address cannot be read",
        "notes": "What the camera wrote into this picture could not be taken out.",
        "library": "This needs the picture library (Pillow), which is not installed here.",
        "folder": "The folder for pictures cannot be used: something else has its name.",
        "id": "#{id}: this business has no such picture", "job": "#{id}: this business has no such job",
        "venue": "--for: one of {known}, other, or the address of the site (example.com)",
        "flag_both": "--side or --square, not both", "flag": "{flag}: a number from {low} to {high}", "state": "--state: one of {known}",
        "why": "--why: say in a few words what is wrong with it",
        "room": "Business data storage is full, so no picture can be saved. Free some space first.",
        "origin": "Say either that these are your own photos, or which permission covers them.",
        "origin_kind": "It comes from {site}. Only a permission of {site} can cover it.",
        "origin_near": "It looks like a picture from {site}. Is it really your own photo?",
        "origin_near_grant": "It looks like a picture from {site}, and this permission is not for that site. Is it really "
                             "covered?",
        "origin_made": "It looks like picture #{id}, which was made with AI here. Is it really a photo you took?",
        "origin_changed": "It looks like picture #{id} from {site}, but it is not the same file, so somebody may have changed "
                          "it. Does the permission cover it as it is?",
        "origin_known": "Where it is from is known already.",
        "grant": "This permission is not confirmed.",
        "rejected": "It was rejected.",
        "member_computer": "refused: the browser runs on the member’s own computer, and the app saves no files from "
                           "there. Ask the member for the pictures.",
        "pay": "refused: this robot only pays. It saves no pictures.",
        "selector": "browser save-image: name the picture on the page (a CSS selector)",
        "page_read": "{url} could not be read: {why}",
        "guest": "Only the owner of this app may do this.",
        "agent": "Only the member says where a picture is from: it is their own statement.",
        "files": "Add at least one picture.",
    },
    "job": {
        "host_asked": "{why} The member is asked whether that address belongs to it.",
        "host_no": "{why} The member said that this address does not belong to it.",
        "host_none": "{why} That address is not one website, so no permission can name it.",
        "host_many": "{why} The member has several such questions already. Fetch it again when they are answered.",
        "host_unseen": "{why} The app read {page} and saw no picture from that address there, so the member is not asked "
                       "about it. Name the page that shows it (`hcb image pictures` lists what a page shows), or save it "
                       "from the open page with `hcb browser save-image`.",
        "file_unseen": "Many sellers keep their files on {host}, and {page} does not show this one. Only what the page "
                       "shows is fetched from there: `hcb image pictures` lists it.",
        "private": "refused: {why}. Only public pages are fetched",
        "robots": "refused: the site’s robots.txt does not allow software to fetch {path}, and the permission does not "
                  "allow automatic download. Ask the member to get that allowed, or have them add the pictures",
        "robots_unread": "the site’s robots.txt could not be read",
        "site": "waits until {when}: {site} asked for a pause",
        "room": "waits: business data storage is full",
        "status": "the site answered {status}", "html": "the address leads to a web page, not to a picture",
        "hops": "the address was forwarded too often", "address": "the site forwarded it to something that is no web "
                                                                 "address",
        "network": "the site did not answer ({why})", "again": "{why}; tried again at {when}",
        "parked": "the site asked for a pause {n} times. Fetch it later",
        "lost": "the app stopped while it worked on this", "gone": "the business is not there any more",
        "fault": "it could not be done ({why})", "op": "this version of the app cannot do “{op}”",
    },
    "check": {
        "small": "It is {w} × {h} px. {venue} needs at least {min} px on the longer side.",
        "smaller": "It is {w} × {h} px, smaller than the {side} px {venue} shows best. It was not enlarged.",
        "white": "Its background is not pure white. {venue} needs that for the first picture: cut the product out first.",
        "big_file": "The file is larger than 20 MB.",
        "any": "The app does not know what pictures {venue} takes. Read it on the site's own form or help page, and give the "
               "numbers: --side or --square, --min, --max-mb.",
        "heavy": "The file is {mb} MB, over the {max} MB asked for. Make it smaller: --side N.",
        "type": "{venue} does not take {ext} files. `hcb image prepare` makes a JPEG.",
        "ok": "Ready for {venue}.", "usable": "It can be used.",
        "no_crop": "The permission does not allow cropping, so the picture was only made smaller.",
    },
    "task": {
        "origin": "Say where {n} are from",
        "origin_body": "The robots added pictures from files, and nobody knows whose they are. No listing uses them until "
                       "you say so.\n\nOpen the Pictures page, tick them, and say that they are your own photos or which "
                       "permission covers them. One click is enough for all of them.",
        "pictures": ("picture", "pictures"), "open": "Open the pictures",
        "done": "This is done on the Pictures page: open it.", "over": "Every picture has its origin.",
        "bell": "{n} wait for you: where are they from?",
    },
    "said": {
        "added": "{n} added.", "added_left": "{n} need another look: {why}",
        "added_unknown": "Pictures are on hold until you say where they are from.", "origin": "Saved for {n}.",
        "origin_left": "Saved for {n}. {left} left out: {why}",
        "rejected": "Rejected.", "restored": "Taken back.", "shows": "Saved for {n}.",
        "pictures": ("picture", "pictures"),
    },
    "note": {
        "fetch": "The fetch goes on by itself: `hcb image wait {ids}` tells when it is done.",
        "held": "It is on hold: nobody has said where it is from. The member has a task for that; go on meanwhile.",
        "matched": "It looks like a picture of {site}: the permission of that site decides.",
        "copy": "#{id} looks like picture #{twin}, and it is not the same file. It counts as a changed copy of #{twin}: the "
                "permission has to allow the change, and somebody has to compare the two. Use #{twin} itself.",
        "no_library": "The picture library is not installed here, so it was saved without a look at its content.",
        "browser_text": "This page builds its content with scripts. Open it with `hcb browser open` to see its text.",
    },
    "waiting": "{n} of {total} jobs are not finished",
    "page": {"title": "Pictures", "none": "No pictures yet.", "own": "These are my own photos",
             "this_item": "Photos of this very item", "grant": "They are covered by a permission",
             "reject": "Reject", "restore": "Take back", "add": "Add photos",
             "guest": "Only the owner of this app sees the pictures.",
             "no_library": "The picture library (Pillow) is not installed, so there are no small previews and nothing "
                           "can be prepared for a marketplace."},
}



def _line(v: Any, cap: int = 0) -> str:
    return rights._line(v, cap)


def count(n: int, one_many: tuple[str, str] = WORDS["said"]["pictures"]) -> str:
    return f"{n:,} {one_many[n != 1]}"


def _library_dir() -> str:
    import importlib.util
    spec = importlib.util.find_spec("PIL")
    return str(pathlib.Path(spec.origin).parent.parent) if spec and spec.origin else ""


def library() -> bool:
    """Pillow is there: small previews, difference hashes, prepared pictures."""
    return bool(_library_dir())


def folder_of(b: dict, sub: str) -> pathlib.Path:
    """`images/<sub>` of a business, made when it is missing."""
    d = pathlib.Path(b["folder"])
    if not d.is_dir():
        raise Refused(WORDS["job"]["gone"])
    for part in (FOLDER, sub):
        d = d / part
        with contextlib.suppress(FileExistsError):
            d.mkdir()
        if not stat.S_ISDIR(os.lstat(d).st_mode):
            raise Refused(WORDS["err"]["folder"])
    return d


def read_inside(b: dict, path: Any, most: int) -> bytes:
    """A file of the business's folder by its name there (or whole), read without following a link."""
    err, said = WORDS["err"], _line(path, 200)
    root = pathlib.Path(os.path.realpath(b["folder"]))
    p = pathlib.Path(str(path or "").strip())
    try:
        rel = (p.relative_to(b["folder"]) if p.is_relative_to(b["folder"]) else p.relative_to(root)) \
            if p.is_absolute() else p
    except ValueError:
        raise Invalid(err["path"].format(path=said)) from None
    if not rel.parts or ".." in rel.parts:
        raise Invalid(err["path"].format(path=said))
    here = root
    try:
        for part in rel.parts:
            here = here / part
            if stat.S_ISLNK(os.lstat(here).st_mode):
                raise Invalid(err["path"].format(path=said))
        fd = os.open(here, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) |
                     getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        raise Invalid(err["path_gone"].format(path=said)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or os.path.realpath(here) != str(here):
            raise Invalid(err["path"].format(path=said))
        if st.st_size > most:
            raise Invalid(err["path_big"].format(path=said, mb=most >> 20))
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(most)
    finally:
        os.close(fd)


def sniff(raw: bytes) -> tuple[str, str, int, int] | None:
    """(ext, media type, width, height) by a file's first bytes."""
    from .publishing import IMAGE_TYPES, image_kind
    k = image_kind(raw)
    if k:
        return k[0], IMAGE_TYPES[k[0]], k[1], k[2]
    if raw[:6] in (b"GIF87a", b"GIF89a") and len(raw) > 10:
        w, h = struct.unpack("<HH", raw[6:10])
        return "gif", "image/gif", w, h
    if raw[4:8] == b"ftyp":
        brands = raw[8:40]
        if b"avif" in brands:
            return "avif", "image/avif", 0, 0
        if any(x in brands for x in (b"heic", b"heix", b"mif1", b"heim")):
            return "heic", "image/heic", 0, 0
    return None


def _moving(raw: bytes, ext: str) -> bool:
    """An animation, by its marks (with the library its frames are counted: images_child.py)."""
    return ext == "gif" and b"NETSCAPE2.0" in raw[:4096] or ext == "png" and b"acTL" in raw[:4096] or \
        ext == "webp" and raw[12:16] == b"VP8X" and bool(raw[20] & 2)


_decoder = threading.Semaphore(2)


class Decoder(Invalid):
    """The decoding process did not do its work: too slow, stopped by the system, no room to write."""


def child(job: dict) -> dict:
    """images_child's answer to one job; Invalid with its words, Decoder when it gave none."""
    with _decoder:
        try:
            r = subprocess.run([sys.executable, "-I", str(pathlib.Path(__file__).with_name("images_child.py"))],
                               input=json.dumps({**job, "lib": _library_dir()}), capture_output=True, text=True,
                               timeout=CHILD_S, cwd=tempfile.gettempdir(), check=False,
                               env={k: v for k, v in os.environ.items() if k.upper() in CHILD_ENV})
        except subprocess.TimeoutExpired:
            raise Decoder(WORDS["err"]["decoder"].format(why=f"it took more than {CHILD_S} s")) from None
        except OSError as e:
            raise Decoder(WORDS["err"]["decoder"].format(why=type(e).__name__)) from None
    lines = [x for x in r.stdout.splitlines() if x.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        raise Decoder(WORDS["err"]["decoder"].format(why=f"the picture reader ended with {r.returncode}"))
    if out.get("error"):
        err = WORDS["err"]
        if out.get("kind") == "write":
            raise Decoder(err["decoder"].format(why=out["error"]))
        raise Invalid({"library": err["library"], "big": err["pixels"], "moving": err["moving"],
                       "type": err["type_more"]}.get(out.get("kind")) or err["read"].format(why=out["error"]))
    return out


def ai_mark(raw: bytes) -> str:
    if AI_MARKS[1].encode() in raw:
        return AI_MARKS[1]
    return AI_MARKS[0] if AI_MARKS[0].encode() in raw else ""


def with_ai_mark(raw: bytes, mark: str) -> bytes:
    """A JPEG or PNG with the mark written into its XMP."""
    if mark not in AI_MARKS or ai_mark(raw):
        return raw
    xmp = ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
           'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
           'xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"><Iptc4xmpExt:DigitalSourceType>'
           f'{_AI_CODE}{mark}</Iptc4xmpExt:DigitalSourceType></rdf:Description></rdf:RDF></x:xmpmeta>'
           '<?xpacket end="w"?>').encode()
    if raw[:3] == b"\xff\xd8\xff":
        body = b"http://ns.adobe.com/xap/1.0/\x00" + xmp
        at = 2
        if raw[2:4] == b"\xff\xe0":
            at = 4 + struct.unpack(">H", raw[4:6])[0]
        return raw[:at] + b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body + raw[at:]
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        data = b"iTXt" + b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + xmp
        chunk = struct.pack(">I", len(data) - 4) + data + struct.pack(">I", zlib.crc32(data))
        return raw[:33] + chunk + raw[33:]
    return raw


def _write(d: pathlib.Path, name: str, raw: bytes) -> pathlib.Path:
    """The file, whole or not at all."""
    tmp = d / f".{name}.{uuid.uuid4().hex[:8]}.part"
    try:
        with open(tmp, "xb") as fh:
            fh.write(raw)
        os.replace(tmp, d / name)
    except OSError as e:
        from . import data_quota
        with contextlib.suppress(OSError):
            tmp.unlink()
        if data_quota.is_quota_error(e):
            raise Refused(WORDS["err"]["room"]) from None
        raise
    return d / name


def room_for(size: int) -> bool:
    """Whether the plan's business data storage takes `size` bytes more (no plan limit: it does)."""
    from . import data_quota
    left = data_quota.room()
    return left is None or size <= left and not data_quota.full()


def row(image_id: Any, b: Any = None) -> dict | None:
    """The picture's row (of business `b` only, when it is given)."""
    ok = isinstance(image_id, int) and not isinstance(image_id, bool) or isinstance(image_id, str) and image_id.isdigit()
    r = db.q1("SELECT * FROM image_files WHERE id=?", (int(image_id),)) if ok else None
    return r if r and (b is None or r["business_id"] == rights._bid(b)) else None


def file_of(r: dict, folder: str = "") -> pathlib.Path | None:
    """The picture's file, when it is there as a file of its own."""
    if not folder:
        b = db.business(r["business_id"])
        if not b:
            return None
        folder = b["folder"]
    p = pathlib.Path(folder) / r["path"]
    with contextlib.suppress(OSError):
        if stat.S_ISREG(os.lstat(p).st_mode) and stat.S_ISDIR(os.lstat(p.parent).st_mode) and \
                stat.S_ISDIR(os.lstat(p.parent.parent).st_mode):
            return p
    return None


_sums: dict[str, tuple] = {}


def _sum(p: pathlib.Path, st: os.stat_result) -> str:
    mark = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    known = _sums.get(str(p))
    if known is None or known[0] != mark:
        known = (mark, hashlib.sha256(p.read_bytes()).hexdigest())
        _keep(_sums, str(p), known, SUMS_MAX)
    return known[1]


def file_fault(r: dict, folder: str = "") -> str:
    p = file_of(r, folder)
    if p is None:
        return "file"
    try:
        st = os.lstat(p)
        if st.st_size != r["size"]:
            return "changed"
        touched = max(st.st_mtime, st.st_ctime) > r["created_at"]
        return "changed" if touched and _sum(p, st) != r["sha256"] else ""
    except OSError:
        return "file"


def content(r: dict) -> bytes:
    if fault := file_fault(r):
        raise Refused(WORDS["why"][fault])
    return file_of(r).read_bytes()


def without_notes(raw: bytes) -> bytes:
    """The picture, to the pixel, without what a camera wrote into its file: as the exit kit sends it to a marketplace (data/exit_kit/hcb_images.py), for the one the member puts there by hand."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("hcb_images_app", KIT_SRC)
    kit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kit)
    try:
        return kit.without_notes(raw)
    except (struct.error, LookupError, ValueError):
        raise Refused(WORDS["err"]["notes"]) from None


def link(image_id: int, bid: str, *, parent_id: int | None = None, grant_id: int | None = None, page_url: str = "",
         source_url: str = "") -> bool:
    """One row of where a picture comes from; False when it is there already."""
    with db._write_lock:
        if db.q1("SELECT 1 FROM image_links WHERE image_id=? AND parent_id IS ? AND grant_id IS ? AND page_url=? AND "
                 "source_url=?", (image_id, parent_id, grant_id, page_url, source_url)):
            return False
        db.insert("image_links", {"business_id": bid, "image_id": image_id, "parent_id": parent_id,
                                  "grant_id": grant_id, "page_url": page_url, "source_url": source_url,
                                  "created_at": time.time()})
    return True


def save(b: dict, raw: bytes, *, kind: str, how: str, by: str = "", run_id: str | None = None, page_url: str = "",
         source_url: str = "", parents: Iterable[int] = (), origin: str = "", real: str = "", edited: int = 0,
         unit: str = "", alt: str = "", model: str = "", prompt: str = "", cost: float | None = None,
         mark: str = "", edits: Iterable[str] | None = None) -> tuple[dict, bool]:
    """Keep a picture: (its row, whether it is new)."""
    err, parents = WORDS["err"], [int(x) for x in parents]
    if kind not in KINDS:
        raise ValueError(kind)
    if edits is None:
        edits = ("background" if how == "cutout" else "ai_edit",) if parents and kind == "made" else ()
    edits = rights.edit_list(edits)
    if len(raw) > SIZE_MAX:
        raise Invalid(err["big"])
    known = sniff(raw)
    if not known:
        raise Invalid(err["type"])
    ext, mime, w, h = known
    if not library() and _moving(raw, ext):
        raise Invalid(err["moving"])
    if w * h > PIXELS_MAX:
        raise Invalid(err["pixels"])
    if mark and not ai_mark(raw):
        raw = with_ai_mark(raw, mark)
    sha, dhash = hashlib.sha256(raw).hexdigest(), ""
    old = db.q1("SELECT * FROM image_files WHERE business_id=? AND sha256=?", (b["id"], sha))
    if old is None or file_fault(old):
        if not room_for(len(raw)):
            raise Refused(err["room"])
        d = folder_of(b, SUBDIRS[old["kind"] if old else kind])
        if library():
            tmp = _write(d, f".look-{sha[:16]}-{uuid.uuid4().hex[:6]}", raw)
            try:
                got = child({"op": "look", "path": str(tmp)})
            finally:
                with contextlib.suppress(OSError):
                    tmp.unlink()
            ext, mime, w, h, dhash = got["ext"], got["mime"], got["w"], got["h"], got["dhash"]
        elif not w or not h:
            raise Invalid(err["type_more"])
        p = _write(d, f"{sha}.{ext}", raw)
        rel = p.relative_to(b["folder"]).as_posix()
        with db._write_lock:
            old = db.q1("SELECT * FROM image_files WHERE business_id=? AND sha256=?", (b["id"], sha))
            if old:
                db.update("image_files", "id", old["id"], {"path": rel, "size": len(raw)})
            elif not db.q1("SELECT 1 FROM businesses WHERE id=?", (b["id"],)):
                raise Refused(WORDS["job"]["gone"])
    new = old is None
    page_url, source_url = _address(page_url, b["id"]), _address(source_url, b["id"])
    if new:
        with db._write_lock:
            now = time.time()
            iid = db.insert("image_files", {
                "business_id": b["id"], "sha256": sha, "dhash": dhash, "kind": kind, "path": rel, "mime": mime,
                "width": w, "height": h, "size": len(raw), "how": how, "model": model, "prompt": prompt, "cost": cost,
                "unit": unit, "real": real, "edited": int(bool(edited)), "edits": db.jdump(edits), "state": "held",
                "alt": _line(alt, 500),
                "origin": origin, "origin_by": by if origin else "", "origin_at": now if origin else None,
                "ai": ai_mark(raw) or (mark if mark in AI_MARKS else ""), "created_by": by, "run_id": run_id, "created_at": now})
    else:
        iid = old["id"]
        if kind in ("source", "shot") and old["kind"] == "upload":
            db.update("image_files", "id", iid, {"kind": kind, "how": how, "origin": ""})
            _is_real(iid, "")
            _no_copy(iid)
            for x in db.q("SELECT id, grant_id FROM image_links WHERE image_id=? AND grant_id IS NOT NULL AND page_url='' "
                          "AND source_url=''", (iid,)):
                g = rights.get(b, x["grant_id"])
                if not g or not _of(g, page_url, source_url):
                    db.x("DELETE FROM image_links WHERE id=?", (x["id"],))
        elif kind in ("source", "shot") and old["kind"] in ("made", "listing"):
            page_url = source_url = ""
        elif edits and (more := rights.edit_list({*db.jload(old["edits"], []), *edits})) != db.jload(old["edits"], []):
            db.update("image_files", "id", iid, {"edits": db.jdump(more)})
    for pid in dict.fromkeys(parents):
        if pid != iid:
            link(iid, b["id"], parent_id=pid)
    if page_url or source_url:
        ids = rights.allows(b, page_url=page_url, asset_url=source_url, kind="photos")[2]
        for gid in ids or [None]:
            link(iid, b["id"], grant_id=gid, page_url=page_url, source_url=source_url)
    refresh(b, [iid])
    return row(iid), new


def _of(g: dict, page_url: str, source_url: str) -> bool:
    """A permission names the site of this page (of the file, when nobody knows the page)."""
    host = rights.host_of(page_url) or rights.host_of(source_url)
    return any(rights.covers(s, host) for s in (g["sites"] if page_url else (*g["sites"], *g["asset_hosts"])))


def _address(url: str, bid: str) -> str:
    from . import browser
    u = str(url or "").split("#", 1)[0].strip()[:2000]
    if not u:
        return ""
    said = browser._masked(u, bid)
    return said if rights.host_of(said) == rights.host_of(u) else f"https://{rights.host_of(u)}/"



class Book:
    """A business's pictures, their links and its confirmed permissions, read once for many questions about them."""

    def __init__(self, bid: str, whole: bool = False):
        self.bid, self.grants = bid, rights.rows(bid, ("active",))
        self.folder = (db.business(bid) or {}).get("folder") or ""
        self.sites = {g["id"]: g["sites"] for g in rights.rows(bid)}
        self._rows: dict[int, dict | None] = {}
        self._links: dict[int, list[dict]] = {}
        self._memo: dict[tuple, tuple[bool, str, tuple]] = {}
        self.whole = whole
        if whole:
            self._rows = {r["id"]: r for r in db.q("SELECT * FROM image_files WHERE business_id=?", (bid,))}
            for x in db.q("SELECT * FROM image_links WHERE business_id=? ORDER BY id", (bid,)):
                self._links.setdefault(x["image_id"], []).append(x)

    def row(self, iid: int) -> dict | None:
        if iid not in self._rows and not self.whole:
            self._rows[iid] = row(iid, self.bid)
        return self._rows.get(iid)

    def links(self, iid: int) -> list[dict]:
        if iid not in self._links and not self.whole:
            self._links[iid] = db.q("SELECT * FROM image_links WHERE image_id=? ORDER BY id", (iid,))
        return self._links.get(iid) or []

    def usable(self, iid: int, ask: dict, seen: tuple[int, ...] = ()) -> tuple[bool, str, tuple]:
        """(may it be used, why not, the permissions it stands on)."""
        key = (iid, tuple(sorted(ask.items())))
        if key not in self._memo:
            self._memo[key] = self._judge(iid, ask, seen)
        return self._memo[key]

    def _judge(self, iid: int, ask: dict, seen: tuple[int, ...]) -> tuple[bool, str, tuple]:
        W, r = WORDS["why"], self.row(iid)
        if not r or iid in seen:
            return False, W["gone"], ()
        if r["state"] == "rejected":
            return False, W["rejected_note"].format(note=r["check_note"]) if r["check_note"] else W["rejected"], ()
        if fault := file_fault(r, self.folder) if self.folder else "file":
            return False, W[fault], ()
        links = self.links(iid)
        parents = [x["parent_id"] for x in links if x["parent_id"]]
        did = tuple(rights.edit_list({*ask.get("edit", ()), *db.jload(r["edits"], [])}))
        down = {**ask, "edit": did} if did else ask
        if parents:
            stand: tuple = ()
            for pid in dict.fromkeys(parents):
                ok, why, ids = self.usable(pid, down, (*seen, iid))
                if not ok:
                    return False, W["parent"].format(id=pid, why=why), ()
                stand += ids
            return True, "", tuple(dict.fromkeys(stand))
        if r["origin"] == "member":
            return True, "", ()
        if r["kind"] in ("made", "listing"):
            return (False, W["parents"], ()) if r["edited"] or r["kind"] == "listing" else (True, "", ())
        why, ids = "", []
        for x in links:
            page = x["page_url"] or (self.sites.get(x["grant_id"]) or [""])[0]
            ok, no, got = rights.allows(self.bid, page_url=page, asset_url=x["source_url"], grants=self.grants,
                                        **{"kind": "photos", **down})
            ids += got
            why = why or no
        return (True, "", tuple(dict.fromkeys(ids))) if ids else (False, why or W["unknown"], ())

    def bottom(self, iid: int) -> list[int]:
        """The pictures at the start of its chain: itself, when it was made from none."""
        out, seen = [iid], {iid}
        for i in out:
            up = [x["parent_id"] for x in self.links(i) if x["parent_id"] and x["parent_id"] not in seen]
            seen.update(up)
            out += dict.fromkeys(up)
        return [i for i in out if not any(x["parent_id"] for x in self.links(i))]


def _ask(use: str, edit: str | Iterable[str], provider: str, trains: bool, at: float | None, kind: str = "") -> dict:
    return {k: v for k, v in (("use", use), ("edit", tuple(rights.edit_list(edit))), ("provider", provider),
                              ("trains", bool(trains)), ("at", at), ("kind", kind)) if v}


def usable(image_id: int, *, use: str = "", edit: str | Iterable[str] = "", provider: str = "", trains: bool = False,
           at: float | None = None, kind: str = "photos") -> tuple[bool, str]:
    """May this picture be used now?"""
    r = row(image_id)
    if not r:
        return False, WORDS["why"]["gone"]
    ok, why, _ids = Book(r["business_id"]).usable(r["id"], _ask(use, edit, provider, trains, at, kind))
    return ok, why


def usable_many(b: Any, ids: Iterable[int], *, use: str = "", edit: str | Iterable[str] = "", provider: str = "",
                trains: bool = False, at: float | None = None) -> dict[int, tuple[bool, str]]:
    """The same for many pictures of one business at once: {id: (yes, why not)}."""
    ids = list(ids)
    book, ask = Book(rights._bid(b), whole=len(ids) > 20), _ask(use, edit, provider, trains, at)
    return {i: book.usable(i, ask)[:2] for i in ids}


def grants_under(image_id: int) -> list[int]:
    """The confirmed permissions a picture stands on now, down to the pictures it was made from."""
    r = row(image_id)
    return list(Book(r["business_id"]).usable(r["id"], {})[2]) if r else []


_at_change: list[Callable[[dict, list[int] | None], None]] = []


def on_change(fn: Callable[[dict, list[int] | None], None]) -> None:
    if fn not in _at_change:
        _at_change.append(fn)


_at_text: list[Callable[[dict, int], None]] = []


def on_text(fn: Callable[[dict, int], None]) -> None:
    if fn not in _at_text:
        _at_text.append(fn)


def tell(b: dict, ids: list[int] | None) -> None:
    for fn in list(_at_change):
        try:
            fn(b, ids)
        except Exception as e:
            events.emit("error", f"what uses these pictures could not be checked: {type(e).__name__}: {str(e)[:200]}",
                        business_id=b["id"])


def refresh(b: dict, ids: Iterable[int] | None = None) -> int:
    """Write `usable()`'s answer down for the lists, and a link for every permission that covers a picture now (a renewed one takes over from the old)."""
    bid = b["id"]
    book = Book(bid, whole=ids is None)
    if ids is None:
        todo = list(book._rows)
    else:
        todo, seen = list(ids), set(ids)
        for i in todo:
            for x in db.q("SELECT DISTINCT image_id FROM image_links WHERE parent_id=?", (i,)):
                if x["image_id"] not in seen:
                    seen.add(x["image_id"])
                    todo.append(x["image_id"])
    changed = []
    for i in todo:
        r = book.row(i)
        if not r or r["state"] == "rejected":
            continue
        ok, why, got = book.usable(i, {})
        links = book.links(i)
        have = {x["grant_id"] for x in links}
        if got and not any(x["parent_id"] for x in links):
            src = next((x for x in links if x["page_url"] or x["source_url"]), None)
            for gid in got:
                if gid not in have:
                    link(i, bid, grant_id=gid, **({"page_url": src["page_url"], "source_url": src["source_url"]}
                                                  if src else {}))
        state = "usable" if ok else "held"
        if (state, "" if ok else why) != (r["state"], r["held_why"]):
            changed.append((state, "" if ok else why, i))
    if changed:
        with db._write_lock:
            conn = db.connect()
            conn.executemany("UPDATE image_files SET state=?, held_why=? WHERE id=? AND state!='rejected'", changed)
            conn.commit()
    if changed or ids is None:
        sync_task(b)
        events.state(bid, SIGNAL)
    tell(b, None if ids is None else todo)
    return len(changed)



def _plain_hash(dhash: str) -> bool:
    """A hash of an almost empty picture (a white square): close to every other one like it, so it says nothing."""
    n = int(dhash, 16).bit_count() if dhash else 0
    return not 4 <= n <= 60


def near(a: str, b: str) -> bool:
    return bool(a and b) and (int(a, 16) ^ int(b, 16)).bit_count() <= NEAR_BITS


_THEIRS = "kind IN ('source','shot')"
_DRAWN = "kind='made' AND how<>'cutout'"


def same_as(sha: str, dhash: str, but: int = 0, bid: str = "", what: str = _THEIRS) -> tuple[dict | None, bool]:
    """(a picture of a source that is this one, is it the very same file)."""
    r = db.q1(f"SELECT * FROM image_files WHERE sha256=? AND {what} AND id<>? ORDER BY business_id<>?, id LIMIT 1",
              (sha, but, bid))
    if r:
        return r, True
    if not dhash or _plain_hash(dhash):
        return None, False
    for x in db.q(f"SELECT id, dhash FROM image_files WHERE {what} AND dhash<>'' AND id<>? ORDER BY business_id<>?, id",
                  (but, bid)):
        if near(dhash, x["dhash"]):
            return row(x["id"]), False
    return None, False


def _source_of(iid: int) -> dict:
    """The page and the address a picture was taken from ({} when it is not known)."""
    return db.q1("SELECT page_url, source_url FROM image_links WHERE image_id=? AND parent_id IS NULL AND (page_url<>'' "
                 "OR source_url<>'') ORDER BY id LIMIT 1", (iid,)) or {}


def site_of(iid: int) -> str:
    """The site a picture is from: of the page it was seen on, else of the permission the member named for it."""
    s = _source_of(iid)
    if s:
        return rights.host_of(s.get("page_url") or s.get("source_url") or "").removeprefix("www.")
    r = db.q1("SELECT g.sites FROM image_links l JOIN content_grants g ON g.id=l.grant_id WHERE l.image_id=? ORDER BY l.id "
              "DESC LIMIT 1", (iid,))
    return next(iter(db.jload(r["sites"], [])), "") if r else ""


def sites_under(iid: int) -> list[str]:
    """The sites a picture is from, down to the pictures it was made from ([]: nobody else's)."""
    r = row(iid)
    return list(dict.fromkeys(s for i in Book(r["business_id"]).bottom(iid) if (s := site_of(i)))) if r else []


def _source_elsewhere(r: dict, g: dict) -> tuple[str, bool]:
    same = [s for x in db.q("SELECT id FROM image_files WHERE sha256=? AND kind IN ('source','shot') AND id<>?",
                            (r["sha256"], r["id"])) if (s := _source_of(x["id"]))]
    twin = None if same else same_as(r["sha256"], r["dhash"], r["id"])[0]
    for srcs, sure in ((same, True), ([_source_of(r["id"]), _source_of(twin["id"]) if twin else {}], False)):
        srcs = [s for s in srcs if s]
        if srcs:
            if any(_of(g, s["page_url"], s["source_url"]) for s in srcs):
                return "", False
            return rights.host_of(srcs[0]["page_url"] or srcs[0]["source_url"]).removeprefix("www."), sure
    return "", False


CHANGED = ("crop", "background", "ai_edit")


def _match(b: dict, r: dict) -> tuple[str, int | None]:
    """A picture added from a file that is a source's: it gets that source's links, and with them its rights."""
    if r["kind"] != "upload" or r["origin"]:
        return "", None
    twin, same = same_as(r["sha256"], r["dhash"], r["id"], b["id"])
    src = _source_of(twin["id"]) if twin else {}
    if not src:
        twin, same = same_as(r["sha256"], r["dhash"], r["id"], b["id"], _DRAWN)
        if not twin or twin["business_id"] != b["id"]:
            return "", None
    ours = twin["business_id"] == b["id"]
    if not same:
        db.update("image_files", "id", r["id"], {"edits": db.jdump(rights.edit_list(CHANGED)), "edited": 1,
                                                 "check_state": "not_checked"})
        if ours:
            link(r["id"], b["id"], parent_id=twin["id"])
    if src:
        for gid in rights.allows(b, page_url=src["page_url"], asset_url=src["source_url"], kind="photos")[2] or [None]:
            link(r["id"], b["id"], grant_id=gid, page_url=src["page_url"], source_url=src["source_url"])
    refresh(b, [r["id"]])
    return site_of(r["id"]), twin["id"] if ours and not same else None


def _made_of(iid: int) -> str:
    """The ids of what was made from a picture, for an IN (…)."""
    ids = [iid]
    for i in ids:
        ids += [x["image_id"] for x in db.q("SELECT DISTINCT image_id FROM image_links WHERE parent_id=?", (i,))
                if x["image_id"] not in ids]
    return ",".join(map(str, ids))


def _copy_of(iid: int) -> int | None:
    """The picture that this file looked like when it was added (_match)."""
    r = db.q1("SELECT parent_id FROM image_links WHERE image_id=? AND parent_id IS NOT NULL ORDER BY id LIMIT 1", (iid,))
    return r["parent_id"] if r else None


def _no_copy(iid: int) -> None:
    """It is no changed copy of another picture: the member says so, or the source's page shows this very file."""
    db.x("DELETE FROM image_links WHERE image_id=? AND parent_id IS NOT NULL", (iid,))
    db.update("image_files", "id", iid, {"edits": "[]", "edited": 0, "check_state": "", "check_note": ""})


def add(b: dict, raw: bytes, *, by: str, real: str = "", unit: str = "", alt: str = "", run_id: str | None = None) -> dict:
    """A picture a robot, a script or an agent found as a file: on hold until the member says where it is from."""
    r, new = save(b, raw, kind="upload", how="add", by=by, real=real, unit=unit, alt=alt, run_id=run_id)
    site, copy = _match(b, r) if new else (site_of(r["id"]), _copy_of(r["id"]) if r["kind"] == "upload" else None)
    return {"row": row(r["id"]), "new": new, "site": site, "copy": copy}


def add_photos(b: dict, files: list[tuple[str, bytes]], by: str, *, own: bool, this_item: bool = False,
               grant_id: Any = None, unit: str = "", shows: str = "") -> dict:
    member = caller.is_member(by)
    ids, left = [], []
    for name, raw in files:
        try:
            r, new = save(b, raw, kind="upload", how="member" if member else "add", by=by, unit=unit, alt=_line(shows or name, 200))
            if new:
                _match(b, r)
            ids.append(r["id"])
        except (Invalid, Refused) as e:
            left.append({"name": _line(name, 120), "why": str(e)})
    if ids and member and (own or grant_id not in (None, "")):
        got = set_origin(b, ids, by, own=own, this_item=this_item, grant_id=grant_id, unit=unit, shows=shows)
        left += got["left"]
    return {"ids": ids, "left": left}


def _is_real(iid: int, real: str) -> None:
    ids = [iid]
    for i in ids:
        ids += [x["id"] for x in db.q("SELECT f.id FROM image_links l JOIN image_files f ON f.id=l.image_id WHERE "
                                      "l.parent_id=? AND (f.how='cutout' OR f.kind='listing')", (i,)) if x["id"] not in ids]
        db.x("UPDATE image_files SET real=? WHERE id=?", (real, i))


def set_origin(b: dict, ids: Iterable[int], by: str, *, own: bool = False, this_item: bool = False,
               grant_id: Any = None, sure: bool = False, unit: str = "", shows: str = "") -> dict:
    err = WORDS["err"]
    if not caller.is_member(by):
        raise Refused(err["agent"])
    g = rights.get(b, grant_id) if grant_id not in (None, "") else None
    if own == (grant_id not in (None, "")):
        raise Invalid(err["origin"])
    if not own and (not g or g["status"] != "active"):
        raise Refused(err["grant"])
    done, left = [], []
    for i in _ids(b, ids):
        r = row(i, b)
        if r["state"] == "rejected":
            left.append({"id": i, "why": err["rejected"]})
            continue
        if r["kind"] != "upload":
            site = site_of(i)
            left.append({"id": i, "why": err["origin_kind"].format(site=site) if site else err["origin_known"]})
            continue
        if own:
            twin, same = same_as(r["sha256"], r["dhash"], i)
            if twin and (same or not sure):
                left.append({"id": i, "near": not same, "why": err["origin_kind" if same else "origin_near"].format(
                    site=site_of(twin["id"]) or "another site")})
                continue
            if not sure and (twin := same_as(r["sha256"], r["dhash"], i, b["id"], f"{_DRAWN} AND id NOT IN ({_made_of(i)})")[0]):
                left.append({"id": i, "near": True, "why": err["origin_made"].format(id=twin["id"])})
                continue
            _no_copy(i)
            db.x("DELETE FROM image_links WHERE image_id=? AND grant_id IS NOT NULL AND page_url='' AND source_url=''", (i,))
            db.update("image_files", "id", i, {"origin": "member", "origin_by": by, "origin_at": time.time()})
            if this_item:
                _is_real(i, "member")
        else:
            site, same = _source_elsewhere(r, g)
            if site and (same or not sure):
                left.append({"id": i, "near": not same, "why": err["origin_kind" if same else "origin_near_grant"].format(
                    site=site)})
                continue
            if not sure and (twin := _copy_of(i)):
                left.append({"id": i, "near": True, "why": err["origin_changed"].format(id=twin, site=site_of(twin)) if
                             site_of(twin) else err["origin_made"].format(id=twin)})
                continue
            _no_copy(i)
            db.x("DELETE FROM image_links WHERE image_id=? AND grant_id IS NOT NULL AND grant_id<>? AND page_url='' AND "
                 "source_url=''", (i, g["id"]))
            db.update("image_files", "id", i, {"origin": "", "origin_by": by, "origin_at": time.time()})
            _is_real(i, "member" if this_item else "")
            link(i, b["id"], grant_id=g["id"])
        if unit:
            db.update("image_files", "id", i, {"unit": unit, **({"alt": shows} if shows else {})})
        done.append(i)
    if done:
        refresh(b, done)
    return {"done": done, "left": left}


def say_item(b: dict, ids: Iterable[int], by: str, unit: str, shows: str, this_item: bool | None = None) -> list[int]:
    if not caller.is_member(by):
        raise Refused(WORDS["err"]["agent"])
    ids = _ids(b, ids)
    for i in ids:
        r = row(i, b)
        db.update("image_files", "id", i, {"unit": unit, **({"alt": shows} if shows and r["kind"] == "upload" else {})})
        if this_item is not None and r["kind"] == "upload":
            _is_real(i, "member" if this_item else "")
    refresh(b, ids)
    events.state(b["id"], SIGNAL)
    return ids


def reject(b: dict, ids: Iterable[int], by: str, why: str) -> list[int]:
    """Not to be used: with everything made from it."""
    why = _line(why, 500)
    if not why:
        raise Invalid(WORDS["err"]["why"])
    ids = _ids(b, ids)
    for i in ids:
        db.update("image_files", "id", i, {"state": "rejected", "held_why": "", "check_note": why})
    refresh(b, ids)
    sync_task(b)
    events.state(b["id"], SIGNAL)
    return ids


def restore(b: dict, ids: Iterable[int], by: str) -> list[int]:
    """The member's: it is not to be rejected after all."""
    if not caller.is_member(by):
        raise Refused(rights.WORDS["err"]["agent"])
    ids = _ids(b, ids)
    for i in ids:
        db.x("UPDATE image_files SET state='held', check_note='', check_state='' WHERE id=? AND state='rejected'", (i,))
    refresh(b, ids)
    sync_task(b)
    events.state(b["id"], SIGNAL)
    return ids


def _ids(b: dict, ids: Any, what: str = "id", table: str = "image_files") -> list[int]:
    err = WORDS["err"]
    ids = list(dict.fromkeys(ids if isinstance(ids, (list, tuple, set)) else [ids] if ids not in (None, "") else []))
    if not ids:
        raise Invalid(err["none"].format(what=err["what"][what]))
    if len(ids) > BATCH_MAX:
        raise Invalid(err["many"].format(n=BATCH_MAX, what=f"{err['what'][what]}s"))
    good = [int(x) for x in ids if isinstance(x, int) and not isinstance(x, bool) or isinstance(x, str) and x.isdigit()]
    have = {r["id"] for r in db.q(f"SELECT id FROM {table} WHERE business_id=? AND id IN ({','.join('?' * len(good))})",
                                  (b["id"], *good))}
    bad = [x for x in ids if not (str(x).isdigit() and int(x) in have)]
    if bad:
        raise Invalid([err[what].format(id=_line(x, 20)) for x in bad[:20]])
    return good


def unknown(bid: str) -> int:
    """How many pictures wait for the member to say where they are from."""
    return db.q1("SELECT COUNT(*) n FROM image_files f WHERE business_id=? AND state='held' AND kind='upload' AND "
                 "origin='' AND NOT EXISTS (SELECT 1 FROM image_links l WHERE l.image_id=f.id)", (bid,))["n"]


def sync_task(b: dict) -> None:
    """The one task for them, rewritten in place."""
    T, bid = WORDS["task"], b["id"]
    n = unknown(bid)
    if not n:
        member_tasks.close(CATEGORY, ORIGIN_REF, bid, T["over"], done=True)
        return
    last = db.q1("SELECT MAX(id) m FROM image_files WHERE business_id=? AND state='held' AND kind='upload' AND "
                 "origin=''", (bid,))["m"]
    t = member_tasks.find(CATEGORY, ORIGIN_REF, bid)
    member_tasks.put(CATEGORY, ORIGIN_REF, T["origin"].format(n=count(n, T["pictures"])), T["origin_body"], bid=bid,
                     checklist=True, about=f"to:{last}", links=[{"title": T["open"], "url":
                                                                 f"#/b/{bid}/pictures?show=unknown"}],
                     bell="" if t else T["bell"].format(n=count(n, T["pictures"])))


def _task_refuse(t: dict, op: str, answer: str) -> str | None:
    b = db.business(t["business_id"])
    if b and unknown(b["id"]):
        return WORDS["task"]["done"] if op == "done" else None
    if b:
        sync_task(b)
    return None if op == "dismiss" else member_tasks.WORDS["over"]


member_tasks.register(CATEGORY, refuse=_task_refuse, page=True, away=True)



def _venue(v: Any, need: bool = True) -> str:
    if not need and not str(v or "").strip():
        return ""
    from . import listing_content
    if not (key := listing_content.venue_at(v)):
        raise Invalid(WORDS["err"]["venue"].format(known=", ".join(PRESETS)))
    return key


def _asks(v: str, given: dict | None) -> dict[str, Any]:
    """What a marketplace is sent: its row of PRESETS, made stricter by the numbers the robot read there (SITE_FLAGS) and never looser; for another site those numbers alone."""
    E, given = WORDS["err"], {k: x for k in SITE_FLAGS if (x := (given or {}).get(k)) not in (None, "")}
    errs, out = [], {}
    for k, x in given.items():
        low, high = SITE_FLAGS[k]
        try:
            n = float(x) if not isinstance(x, bool) else 0
        except (TypeError, ValueError):
            n = 0
        if not low <= n <= high:
            errs.append(E["flag"].format(flag=f"--{k.replace('_', '-')}", low=low, high=high))
        else:
            out[k] = n if k == "max_mb" else int(n)
    if "side" in out and "square" in out:
        errs.append(E["flag_both"])
    if errs:
        raise Invalid(errs)
    if v in PRESETS:
        return _stricter(PRESETS[v], out)
    if square := out.pop("square", 0):
        return {**out, "canvas": square, "fill": 1.0}
    return {**({} if "side" in out else ANY), **out, **({} if given else {"guess": True})}


def _stricter(p: dict, given: dict) -> dict:
    """A row of PRESETS with the numbers that ask for less room, more pixels or a smaller file than it does."""
    p, low = dict(p), p.get("min", 0)
    p.update({"min": max(low, given["min"])} if "min" in given else {},
             **({"max_mb": min(p.get("max_mb") or given["max_mb"], given["max_mb"])} if "max_mb" in given else {}))
    if side := max(given.get("side", 0), low if "side" in given else 0):
        for k in ("side", "canvas"):
            if k in p:
                p[k] = min(p[k], side)
        if "box" in p:
            p["box"] = [min(x, side) for x in p["box"]]
    if square := max(given.get("square", 0), low if "square" in given else 0):
        most = min(p.pop("side", square), p.get("canvas", square), *p.pop("box", [square]))
        p.update(canvas=min(square, most), fill=p.get("fill", 1.0))
    return p


def _site_name(v: str) -> str:
    return "the site" if v == "other" else rights.venue_name(v)


def check(b: dict, image_id: Any, venue: str = "", given: dict | None = None) -> dict:
    """What stands against a picture, for a marketplace when one is named: {id, ok, usable, problems, notes}."""
    W = WORDS["check"]
    i = _ids(b, [image_id])[0]
    r, v = row(i), _venue(venue, need=False)
    ok, why = usable(i, use=v)
    problems, notes = [] if ok else [why], []
    if v:
        p, name, side = _asks(v, given), _site_name(v), max(r["width"], r["height"])
        want = 0 if v not in PRESETS else p.get("side") or p.get("canvas") or max(p.get("box") or [0])
        if p.get("guess"):
            notes.append(W["any"].format(venue=name))
        if p.get("max_mb") and r["size"] > p["max_mb"] * 1_000_000:
            problems.append(W["heavy"].format(mb=round(r["size"] / 1e6, 2), max=p["max_mb"]))
        if side < p.get("min", 0):
            problems.append(W["small"].format(w=r["width"], h=r["height"], venue=name, min=p["min"]))
        elif side < want:
            notes.append(W["smaller"].format(w=r["width"], h=r["height"], side=want, venue=name))
        if v in PRESETS and r["mime"] not in ("image/jpeg", "image/png", *(("image/webp",) if v == "shopify" else ())):
            problems.append(W["type"].format(venue=name, ext=r["path"].rsplit(".", 1)[-1].upper()))
    return {"id": i, "ok": not problems, "usable": ok, "problems": problems, "notes": notes,
            **({"venue": v} if v else {}),
            "said": " ".join(problems) or (W["ok"].format(venue=_site_name(v)) if v else W["usable"])}


def prepare(b: dict, image_id: Any, venue: str, given: dict | None = None, *, by: str = "", run_id: str | None = None) -> dict:
    """The picture as a marketplace takes it, as a new picture made from this one: {row, notes}."""
    i, v = _ids(b, [image_id])[0], _venue(venue)
    r = row(i)
    ok, why = usable(i, use=v)
    if not ok:
        raise Refused(why)
    if not library():
        raise Refused(WORDS["err"]["library"])
    src = file_of(r)
    if src is None:
        raise Refused(WORDS["why"]["file"])
    p, W, notes = _asks(v, given), WORDS["check"], []
    trim = bool(p.get("trim"))
    if trim and not usable(i, use=v, edit=("crop",))[0]:
        trim = False
        notes.append(W["no_crop"])
    d = folder_of(b, SUBDIRS["listing"])
    out = d / f".prepare-{uuid.uuid4().hex[:12]}.part"
    try:
        got = child({"op": "prepare", "path": str(src), "out": str(out), "trim": trim,
                     **{k: p[k] for k in ("side", "box", "canvas", "fill", "alpha", "max_mb") if k in p}})
        raw = out.read_bytes()
    finally:
        with contextlib.suppress(OSError):
            out.unlink()
    made = r["kind"] == "made" and r["how"] != "cutout"
    mark = r["ai"] or (AI_MARKS[1] if made and r["edited"] else AI_MARKS[0] if made else "")
    new, _is = save(b, raw, kind="listing", how=f"prepare:{v}", by=by, run_id=run_id, parents=[i], real=r["real"],
                    edited=1, unit=r["unit"], alt=r["alt"], mark=mark, edits=("crop",) if trim else ())
    if p.get("white") and not got["white"]:
        notes.append(W["white"].format(venue=rights.venue_name(v)))
    found = check(b, new["id"], v, given)
    return {"row": new, "notes": [*notes, *found["problems"], *found["notes"]]}


def small(r: dict) -> tuple[bytes, str]:
    """(a small JPEG of it, its media type) — the file itself where no library can make one."""
    if not library():
        return content(r), r["mime"]
    b = db.business(r["business_id"])
    if fault := file_fault(r):
        raise Refused(WORDS["why"][fault])
    src = file_of(r)
    p = folder_of(b, THUMB_DIR) / f"{r['sha256']}.jpg"
    if not p.is_file() or p.is_symlink():
        out = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.part")
        try:
            child({"op": "thumb", "path": str(src), "out": str(out), "side": THUMB_PX})
            os.replace(out, p)
        finally:
            with contextlib.suppress(OSError):
                out.unlink()
    return p.read_bytes(), "image/jpeg"



OPS: dict[str, dict[str, Any]] = {}
_threads: dict[str, list[threading.Thread]] = {}
_dirty: set[str] = set()
_alive: set[int] = set()
_jobs_lock = threading.RLock()
_queue: dict[str, Any] = {"told": 0.0, "swept": 0.0}


class Later(Exception):
    """The job goes back into the queue until `at`, with the words of what it waits for."""

    def __init__(self, at: float, words: str, park: bool = False, *, patient: bool = False, over: str = ""):
        self.at, self.words, self.park, self.patient, self.over = at, words, park, patient, over
        super().__init__(words)


def enabled() -> bool:
    """HCB_IMAGES=off: no worker thread (the tests run the jobs themselves: `run_due`)."""
    return os.environ.get("HCB_IMAGES", "on").strip().lower() not in ("off", "0", "false", "no")


def register_op(op: str, run: Callable[[dict, dict], dict], *, workers: Callable[[], int] | int = 1, group: str = "",
                lanes: int = 0, claim: Callable[[dict], dict | None] | None = None,
                lost: Callable[[dict], dict | None] | None = None) -> None:
    """A kind of job."""
    OPS[op] = {"run": run, "workers": workers, "group": group or op, "lanes": lanes, "claim": claim, "lost": lost}


def enqueue(b: dict, op: str, jobs: list[dict], *, by: str = "", run_id: str | None = None) -> list[int]:
    """New jobs, each {lane, …columns}; their ids."""
    now, ids = time.time(), []
    with db._write_lock:
        for j in jobs:
            ids.append(db.insert("image_jobs", {
                **{k: db.jdump(v) if isinstance(v, (list, dict)) else v for k, v in j.items()}, "op": op,
                "lane": j.get("lane") or op, "business_id": b["id"], "run_id": run_id, "created_by": by,
                "created_at": now, "status": j.get("status") or "queued",
                **({"ended_at": now} if j.get("status") not in (None, *UNFINISHED) else {})}))
    if ids:
        events.state(b["id"], SIGNAL)
        kick()
    return ids


def _recover() -> None:
    """Jobs that were running when an earlier process stopped: back into the queue, or as their op says."""
    for r in db.q("SELECT id FROM image_jobs WHERE status='running'"):
        with db._write_lock:
            j = db.q1("SELECT * FROM image_jobs WHERE id=? AND status='running'", (r["id"],))
            if not j or j["id"] in _alive:
                continue
            fn = (OPS.get(j["op"]) or {}).get("lost")
            out = (fn(j) if fn else None) or {"status": "queued", "not_before": 0}
            if out.get("status") not in UNFINISHED:
                out = {**out, "ended_at": time.time()}
            db.update("image_jobs", "id", j["id"], out)


def kick() -> int:
    """Workers for what is due, as many as each lane and its group may have."""
    from . import codex_runner, safety
    if not enabled() or codex_runner.SHUTTING_DOWN.is_set() or not safety.setting("robots_enabled"):
        return 0
    n = 0
    with _jobs_lock:
        for r in db.q("SELECT j.lane, j.op, COUNT(*) n FROM image_jobs j JOIN businesses b ON b.id=j.business_id WHERE "
                      "j.status='queued' AND j.not_before<=? AND b.status NOT IN ('paused','archived') GROUP BY j.lane "
                      "ORDER BY MIN(j.id)", (time.time(),)):
            lane, op = r["lane"], OPS.get(r["op"])
            if op is None:
                continue
            busy = _threads.get(lane) or []
            if busy:
                _dirty.add(lane)
            elif op["lanes"] and sum(1 for ts in _threads.values() if ts and getattr(
                    ts[0], "group", "") == op["group"]) >= op["lanes"]:
                continue
            most = op["workers"]() if callable(op["workers"]) else op["workers"]
            for _ in range(min(int(most), r["n"]) - len(busy)):
                t = threading.Thread(target=_work, args=(lane,), daemon=True, name=f"pictures-{lane[:40]}")
                t.group = op["group"]
                _threads.setdefault(lane, []).append(t)
                t.start()
                n += 1
    return n


def _leave(lane: str) -> None:
    ts = [t for t in _threads.get(lane) or [] if t is not threading.current_thread()]
    if ts:
        _threads[lane] = ts
    else:
        _threads.pop(lane, None)


def _too_many(lane: str) -> bool:
    """This worker is one more than the lane may have now (the member lowered the setting while it was busy): it left."""
    me = threading.current_thread()
    op = next((o for o in OPS.values() if o["group"] == getattr(me, "group", None)), None)
    if op is None:
        return False
    most = op["workers"]() if callable(op["workers"]) else op["workers"]
    with _jobs_lock:
        if len(_threads.get(lane) or []) <= max(1, int(most)):
            return False
        _leave(lane)
        return True


def _work(lane: str) -> None:
    """A worker: the lane's jobs, one after the other, until none is due."""
    from . import codex_runner
    try:
        while not codex_runner.SHUTTING_DOWN.is_set():
            if _too_many(lane):
                return
            _dirty.discard(lane)
            j = _claim(lane)
            if j is not None:
                _do(j)
                continue
            with _jobs_lock:
                if lane not in _dirty:
                    _leave(lane)
                    break
    except Exception as e:
        events.emit("error", f"the picture queue stopped for a moment: {type(e).__name__}: {str(e)[:200]}")
        with _jobs_lock:
            _leave(lane)
        return
    with _jobs_lock:
        _leave(lane)
    kick()


def _due(lane: str, now: float) -> Iterable[dict]:
    """The lane's due jobs in their order: the businesses take turns, the one served longest ago first, each with its oldest job — so a long order of one keeps no other waiting."""
    turns = db.q("SELECT j.business_id bid, MIN(j.id) first, (SELECT MAX(x.started_at) FROM image_jobs x WHERE "
                 "x.business_id=j.business_id AND x.lane=j.lane) last FROM image_jobs j JOIN businesses b ON "
                 "b.id=j.business_id WHERE j.status='queued' AND j.lane=? AND j.not_before<=? AND b.status NOT IN "
                 "('paused','archived') GROUP BY j.business_id ORDER BY COALESCE(last, 0), first", (lane, now))
    for t in turns:
        after, skip = 0, False
        while not skip and (j := db.q1("SELECT * FROM image_jobs WHERE status='queued' AND lane=? AND not_before<=? AND "
                                       "business_id=? AND id>? ORDER BY id LIMIT 1", (lane, now, t["bid"], after))):
            after = j["id"]
            skip = yield j


def _claim(lane: str, now: float | None = None) -> dict | None:
    """The lane's next job, marked as running under the same lock."""
    from . import safety
    now = time.time() if now is None else now
    if not safety.setting("robots_enabled"):
        return None
    with db._write_lock:
        due, skip = _due(lane, now), None
        while True:
            try:
                j = due.send(skip)
            except StopIteration:
                return None
            skip = False
            op = OPS.get(j["op"])
            if op is None:
                continue
            more = op["claim"](j) if op["claim"] else None
            if more and (more.get("aside") or more.get("next")):
                skip = bool(more.get("aside"))
                continue
            if more and more.get("error"):
                keep = {"status": "queued", **({} if more.get("status") else {"not_before": now + 60}), **more}
                if keep["status"] not in UNFINISHED:
                    keep["ended_at"] = now
                db.update("image_jobs", "id", j["id"], keep)
                continue
            new = {"status": "running", "started_at": now, "tries": j["tries"] + 1, "error": "", **(more or {})}
            _alive.add(j["id"])
            db.update("image_jobs", "id", j["id"], new)
            return {**j, **new}


def _do(j: dict) -> dict:
    """One claimed job, to its end or back into the queue."""
    W = WORDS["job"]
    b = db.business(j["business_id"])
    try:
        try:
            out: dict[str, Any] = {"status": "done", **(OPS[j["op"]]["run"](b, j) or {})} if b else \
                {"status": "failed", "error": W["gone"]}
        except Later as e:
            if e.park and j["parked"] >= PARKS_MAX:
                out = {"status": "failed", "error": e.over or W["parked"].format(n=j["parked"])}
            else:
                out = {"status": "queued", "not_before": e.at, "error": e.words,
                       "tries": j["tries"] - int(e.park or e.patient), "parked": j["parked"] + int(e.park)}
        except Decoder as e:
            out = {"status": "failed", "error": str(e)} if j["tries"] >= TRIES else {
                "status": "queued", "not_before": time.time() + 30 * 4 ** (j["tries"] - 1), "error": str(e)}
        except (Refused, Invalid) as e:
            out = {"status": "refused" if isinstance(e, Refused) else "failed", "error": str(e)}
        except Exception as e:
            why = W["fault"].format(why=type(e).__name__)
            out = {"status": "failed", "error": why} if j["tries"] >= TRIES else {
                "status": "queued", "not_before": time.time() + 30 * 4 ** (j["tries"] - 1), "error": why}
            events.emit("error", f"picture job #{j['id']} ({j['op']}): {type(e).__name__}: {str(e)[:300]}",
                        business_id=j["business_id"])
        if out["status"] not in UNFINISHED:
            out["ended_at"] = time.time()
        db.update("image_jobs", "id", j["id"], out)
    finally:
        _alive.discard(j["id"])
    events.state(j["business_id"], SIGNAL)
    return out


def run_due(now: float | None = None, most: int = 1000) -> int:
    """Every job that is due, in this thread, lane by lane."""
    _recover()
    n = 0
    while n < most:
        at = time.time() if now is None else now
        ran = 0
        for r in db.q("SELECT DISTINCT lane FROM image_jobs WHERE status='queued' AND not_before<=?", (at,)):
            j = _claim(r["lane"], at)
            if j:
                _do(j)
                ran += 1
        if not ran:
            break
        n += ran
    return n


def tick() -> None:
    """The app's clock (ops.tick): what an earlier process left, workers for what is due, old jobs away."""
    now = time.time()
    if not enabled() or now - _queue["told"] < 5:
        return
    _queue["told"] = now
    _recover()
    kick()
    if now - _queue["swept"] > DAY:
        _queue["swept"] = now
        db.x("DELETE FROM image_jobs WHERE op IN ('fetch','check') AND ended_at<?", (now - JOBS_KEEP_D * DAY,))


def job_view(j: dict) -> dict:
    out = {"id": j["id"], "op": j["op"], "status": j["status"], "image": j["image_id"], "url": j["url"] or None,
           "error": j["error"] or None, "cost": j["cost"]}
    if j["image_id"] and (r := row(j["image_id"])):
        out.update(image_state=r["state"], image_why=(r["check_note"] if r["state"] == "rejected" else r["held_why"]),
                   check=r["check_state"])
    if j["status"] == "queued" and j["not_before"] > time.time():
        out["not_before"] = site_limits.iso(j["not_before"])
    return {k: v for k, v in out.items() if v not in (None, "")}


def jobs_view(b: dict, ids: list[int]) -> dict:
    """{done, jobs, counts} of these jobs, with a `note` when all that is left waits for money or a key, not for work."""
    rows_ = db.q(f"SELECT * FROM image_jobs WHERE business_id=? AND id IN ({','.join('?' * len(ids))}) ORDER BY id",
                 (b["id"], *ids))
    n: dict[str, int] = {}
    for j in rows_:
        n[j["status"]] = n.get(j["status"], 0) + 1
    left = [j for j in rows_ if j["status"] in UNFINISHED]
    long = [j for j in left if j.get("waits") and (j["waits"] != "pause" or j["not_before"] > time.time() + LONG_WAIT_S)]
    return {"done": not left, "counts": n, "jobs": [job_view(j) for j in rows_],
            **({"note": left[0]["error"]} if left and len(long) == len(left) else {})}



_robots: dict[str, tuple[float, Any]] = {}
_last: dict[str, float] = {}
_shows: dict[tuple[str, str], tuple[float, tuple[str, ...]]] = {}


def _transport() -> httpx.BaseTransport:
    """Public addresses only, each hop connected to the very address that was checked (websearch._PinnedTransport)."""
    return websearch._PinnedTransport()


def _client() -> httpx.Client:
    return httpx.Client(transport=_transport(), timeout=30, follow_redirects=False,
                        headers={"User-Agent": websearch.BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})


def _keep(d: dict, k: Any, v: Any, most: int = ROBOTS_MAX) -> None:
    d.pop(k, None)
    d[k] = v
    while len(d) > most:
        d.pop(next(iter(d)), None)


def _pace(url: str, gap: float = 0.0) -> None:
    site = site_limits.site_of(url)
    wait = _last.get(site, 0) + max(PACE_S, gap) - time.time()
    if wait > 0:
        time.sleep(min(wait, 30))
    _keep(_last, site, time.time())


def _paused(url: str) -> None:
    h = site_limits.active(url)
    if h:
        raise Later(h["until"], WORDS["job"]["site"].format(when=site_limits.iso(h["until"]), site=h["site"]), park=True)


def _told_to_wait(r: httpx.Response, url: str, bid: str) -> None:
    if r.status_code in site_limits.STATUSES:
        site_limits.record(url, r.status_code, r.headers.get("retry-after"), business_id=bid)
        _paused(url)


def _read(r: httpx.Response, most: int) -> bytes:
    out, end = bytearray(), time.time() + READ_S
    for chunk in r.iter_bytes():
        out += chunk
        if len(out) > most:
            raise Invalid(WORDS["err"]["big"])
        if time.time() > end:
            raise httpx.ReadTimeout("the file arrives too slowly")
    return bytes(out)


def _hop(r: httpx.Response, url: str) -> str:
    if r.status_code not in (301, 302, 303, 307, 308) or not r.headers.get("location"):
        return ""
    to = _web(urllib.parse.urljoin(url, r.headers["location"]).replace(" ", "%20"))
    if not to:
        raise Refused(WORDS["job"]["address"])
    return to


def _rules(c: httpx.Client, url: str, bid: str) -> Any:
    """The site's robots.txt as rules, None when it has none (kept a day)."""
    u = urllib.parse.urlsplit(url)
    root = f"{u.scheme}://{u.netloc}"
    at, rules = _robots.get(root) or (0.0, None)
    if time.time() - at < ROBOTS_TTL_S:
        return rules
    to = f"{root}/robots.txt"
    for _ in range(HOPS + 1):
        _pace(to)
        with c.stream("GET", to) as r:
            _told_to_wait(r, to, bid)
            nxt = _hop(r, to)
            if nxt:
                to = nxt
                continue
            if r.status_code >= 500:
                raise httpx.HTTPError(WORDS["job"]["robots_unread"])
            rules = None
            if r.status_code < 400:
                rules = urllib.robotparser.RobotFileParser()
                rules.parse(websearch._read(r, 512 * 1024)[0].splitlines())
            break
    else:
        rules = None
    _keep(_robots, root, (time.time(), rules))
    return rules


def _fetch(b: dict, j: dict) -> dict:
    """The job: rights, storage, the site's pause and robots.txt before every request, then the file."""
    W, url, page = WORDS["job"], j["url"], j["page_url"]
    if not room_for(1024 * 1024):
        raise Later(time.time() + ROOM_WAIT_S, W["room"], patient=True)
    free = rights.auto_download(b, page)
    try:
        with _client() as c:
            for hop in range(HOPS + 1):
                ok, why, _ids_ = rights.allows(b, page_url=page, asset_url=url, kind="photos")
                if not hop:
                    _seen_there(b, c, page, url, free, ok, why)
                if not ok:
                    raise Refused(_ask_host(b, page, url) or why)
                _paused(url)
                _pace(url, _by_the_rules(c, url, b["id"], free))
                with c.stream("GET", url, headers={"Accept": "image/*,*/*;q=0.5", "Referer": page}) as r:
                    _told_to_wait(r, url, b["id"])
                    to = _hop(r, url)
                    if to:
                        url = to
                        continue
                    if r.status_code >= 500 or r.status_code == 408:
                        raise httpx.HTTPError(W["status"].format(status=r.status_code))
                    if r.status_code >= 400:
                        return {"status": "failed", "error": W["status"].format(status=r.status_code)}
                    raw = _read(r, SIZE_MAX)
                    kind = (r.headers.get("content-type") or "").lower()
                break
            else:
                return {"status": "failed", "error": W["hops"]}
    except websearch.PrivateAddress as e:
        raise Refused(W["private"].format(why=e)) from None
    except websearch.NoSuchHost as e:
        return {"status": "failed", "error": str(e)}
    except httpx.HTTPError as e:
        why = str(e) if type(e) is httpx.HTTPError else W["network"].format(why=type(e).__name__)
        if j["tries"] >= TRIES:
            return {"status": "failed", "error": why}
        at = time.time() + 60 * 5 ** (j["tries"] - 1)
        raise Later(at, W["again"].format(why=why, when=site_limits.iso(at))) from None
    if not sniff(raw) and ("html" in kind or raw[:200].lstrip().lower().startswith((b"<!doctype", b"<html"))):
        return {"status": "failed", "error": W["html"]}
    r_, _new = save(b, raw, kind="source", how="fetch", by=j["created_by"], run_id=j["run_id"], page_url=page,
                    source_url=j["url"])
    return {"image_id": r_["id"]}


register_op("fetch", _fetch, lanes=FETCH_LANES)


def _by_the_rules(c: httpx.Client, url: str, bid: str, free: bool) -> float:
    """Refused when the site's robots.txt does not let software fetch this; else the seconds it wants between two requests."""
    rules = None if free else _rules(c, url, bid)
    if rules is None:
        return 0.0
    if not rules.can_fetch(AGENT, url):
        raise Refused(WORDS["job"]["robots"].format(path=_line(urllib.parse.urlsplit(url).path, 120)))
    return float(rules.crawl_delay(AGENT) or 0)


_SIZED = re.compile(r"(?:[_-](?:\d{2,4}x\d{0,4}|x\d{2,4})|\._[A-Z][A-Z0-9_,]*_)(?=\.\w{2,5}$)")


def _file_key(url: str) -> tuple[str, str]:
    """A file's host and path, the same for the sizes a shop keeps of one photo."""
    return rights.host_of(url), _SIZED.sub("", urllib.parse.unquote(urllib.parse.urlsplit(url).path))


def _shown(b: dict, c: httpx.Client, page: str, free: bool) -> tuple[str, ...]:
    """The addresses of the pictures a page shows, as the app itself read it (kept for some minutes)."""
    from .agent_api import Temporary
    at, urls = _shows.get((b["id"], page)) or (0.0, ())
    if time.time() - at < SHOWS_TTL_S:
        return urls
    _paused(page)
    _pace(page, _by_the_rules(c, page, b["id"], free))
    try:
        body, last = _page(b, page)
    except Temporary:
        _paused(page)
        raise
    urls = tuple(_pictures_of(body, last)) if rights.allows(b, page_url=last, kind="photos")[0] else ()
    _keep(_shows, (b["id"], page), (time.time(), urls))
    return urls


def _seen_there(b: dict, c: httpx.Client, page: str, url: str, free: bool, ok: bool, why: str) -> None:
    W, host = WORDS["job"], rights.host_of(url)
    if ok:
        if rights.shared(host) and site_limits.site_of(url) != site_limits.site_of(page) and \
                _file_key(url) not in {_file_key(u) for u in _shown(b, c, page, free)}:
            raise Refused(W["file_unseen"].format(host=host, page=page))
    elif rights.host_gap(b, page_url=page, asset_url=url, kind="photos"):
        if said := _host_words(b, page, url):
            raise Refused(said)
        if host not in {rights.host_of(u) for u in _shown(b, c, page, free)}:
            raise Refused(W["host_unseen"].format(why=why, page=page))


def _host_words(b: dict, page: str, url: str) -> str:
    gap = rights.host_gap(b, page_url=page, asset_url=url, kind="photos")
    g = rights.get(b, gap[0]) if gap else None
    if not g:
        return ""
    W, host, open_ = WORDS["job"], gap[1], rights.hosts_open(g)
    say = "host_asked" if host in open_ else "host_no" if host in g["hosts_asked"] else "host_none" if \
        not rights.file_host(host) else "host_many" if len(open_) >= rights.HOSTS_OPEN or \
        len(g["hosts_asked"]) >= rights.HOSTS_MAX else ""
    return W[say].format(why=rights.allows(b, page_url=page, asset_url=url, kind="photos")[1]) if say else ""


def _ask_host(b: dict, page: str, url: str) -> str:
    gap = rights.host_gap(b, page_url=page, asset_url=url, kind="photos")
    if not gap:
        return ""
    rights.ask_host(b, gap[0], gap[1], page_url=page, url=url)
    return _host_words(b, page, url)


def _web(url: Any) -> str:
    u = str(url or "").strip()
    if not re.match(r"https?://[^\s/]", u, re.I) or len(u) > 2000 or re.search(r"[\s\\\x00-\x1f]", u):
        return ""
    try:
        goes_to = psl.canon_host(httpx.URL(u).raw_host.decode())
    except (httpx.InvalidURL, ValueError):
        return ""
    return u if goes_to and goes_to == rights.host_of(u) else ""


def fetch(b: dict, items: list[dict], *, by: str = "", run_id: str | None = None) -> list[dict]:
    """Queue pictures ({url, page}): [{id, url, status, …}] at once."""
    err = WORDS["err"]
    if not items:
        raise Invalid(err["none"].format(what=err["what"]["url"]))
    if len(items) > BATCH_MAX:
        raise Invalid(err["many"].format(n=BATCH_MAX, what="addresses"))
    errs = [err["url"].format(url=_line(x.get("url"), 120)) for x in items if not _web(x.get("url"))]
    if any(not _web(x.get("page")) for x in items):
        errs.append(err["page"])
    if errs:
        raise Invalid(errs[:20])
    if not room_for(1024 * 1024):
        raise Refused(err["room"])
    pages = {}
    for page in dict.fromkeys(_web(x["page"]) for x in items):
        ok, why, _g = rights.allows(b, page_url=page, kind="photos")
        if not ok:
            pages[page] = why
    if pages and len(pages) == len({x["page"] for x in items}):
        raise Refused(next(iter(pages.values())))
    jobs, out = [], []
    for x in items:
        url, page = _web(x["url"]), _web(x["page"])
        j = {"lane": f"fetch:{site_limits.site_of(url)}", "url": url, "page_url": page,
             "key_sha": hashlib.sha256(f"fetch\n{url}\n{page}".encode()).hexdigest()}
        waiting = db.q1("SELECT id FROM image_jobs WHERE business_id=? AND key_sha=? AND status IN ('queued','running')",
                        (b["id"], j["key_sha"]))
        if waiting:
            out.append(waiting["id"])
            continue
        ok, why, _g = rights.allows(b, page_url=page, asset_url=url, kind="photos")
        have = db.q1("SELECT f.* FROM image_links l JOIN image_files f ON f.id=l.image_id WHERE l.business_id=? AND "
                     "l.source_url=? AND f.kind='source' ORDER BY f.id DESC LIMIT 1", (b["id"], _address(url, b["id"])))
        if not ok:
            said = "" if page in pages else _host_words(b, page, url)
            if said or page in pages or not rights.host_gap(b, page_url=page, asset_url=url, kind="photos"):
                j.update(status="refused", error=pages.get(page) or said or why)
            else:
                j.update(lane=f"fetch:{site_limits.site_of(page)}")
        elif have and not file_fault(have):
            j.update(status="done", image_id=have["id"])
        jobs.append(j)
        out.append(None)
    ids = iter(enqueue(b, "fetch", jobs, by=by, run_id=run_id))
    done = [x if x is not None else next(ids) for x in out]
    return [job_view(j) for i in done for j in db.q("SELECT * FROM image_jobs WHERE id=?", (i,))]



def _page(b: dict, url: Any) -> tuple[str, str]:
    """(a public page's HTML, its last address), read as `hcb web fetch` reads one — never through an unblocking service."""
    from .agent_api import Temporary
    err, u = WORDS["err"], _web(url)
    if not u:
        raise Invalid(err["url"].format(url=_line(url, 120)))
    if h := site_limits.active(u):
        raise Temporary(site_limits.refusal(h), retry_at=site_limits.iso(h["until"]))
    try:
        with _client() as c:
            for _ in range(HOPS + 1):
                with c.stream("GET", u, headers={"Accept": "text/html,*/*;q=0.5"}) as r:
                    if r.status_code in site_limits.STATUSES:
                        h = site_limits.record(u, r.status_code, r.headers.get("retry-after"), business_id=b["id"])
                        raise Temporary(site_limits.note([h]), retry_at=site_limits.iso(h["until"]))
                    to = _hop(r, u)
                    if to:
                        u = to
                        continue
                    if r.status_code >= 400:
                        raise Refused(err["page_read"].format(url=u, why=WORDS["job"]["status"].format(
                            status=r.status_code)))
                    return websearch._read(r, PAGE_MAX)[0], u
    except websearch.PrivateAddress as e:
        raise Refused(WORDS["job"]["private"].format(why=e)) from None
    except httpx.HTTPError as e:
        raise Refused(err["page_read"].format(url=u, why=str(e) if isinstance(e, websearch.NoSuchHost)
                                              else type(e).__name__)) from None
    raise Refused(err["page_read"].format(url=u, why=WORDS["job"]["hops"]))


class _Pictures(HTMLParser):
    """The pictures a page names: its img and picture elements, og:image, and the JSON-LD of its product."""

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.out, self._ld = base, {}, None

    def _put(self, url: Any, where: str, alt: str = "", width: int = 0) -> None:
        u = str(url or "").strip()
        if not u or u.startswith(("data:", "blob:", "#")):
            return
        u = urllib.parse.urljoin(self.base, u)
        if not _web(u):
            return
        x = self.out.setdefault(u, {"url": u, "alt": "", "width": 0, "from": where})
        x["alt"], x["width"] = x["alt"] or _line(alt, 200), max(x["width"], width)

    @staticmethod
    def largest(srcset: str) -> tuple[str, int]:
        """The largest picture of a srcset: (address, its width)."""
        best = ("", -1.0, 0)
        for m in re.finditer(r"\s*(\S+?)(?:\s+(\d+(?:\.\d+)?)([wx]))?\s*(?:,\s+|,?$)", srcset or ""):
            if not m[1]:
                continue
            n = float(m[2] or 1) * (1 if m[3] == "w" else 0.001)
            if n > best[1]:
                best = (m[1].rstrip(","), n, int(float(m[2])) if m[3] == "w" else 0)
        return best[0], best[2]

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "img":
            alt, w = a.get("alt", ""), int(a["width"]) if a.get("width", "").isdigit() else 0
            big, bw = self.largest(a.get("srcset") or a.get("data-srcset") or "")
            if big:
                self._put(big, "img", alt, bw)
            else:
                self._put(next((a[k] for k in ("data-zoom-image", "data-large_image", "data-src", "data-original",
                                               "src") if a.get(k) and not a[k].startswith("data:")), ""), "img", alt, w)
        elif tag == "source" and a.get("srcset") and not a.get("type", "").startswith("video"):
            big, bw = self.largest(a["srcset"])
            self._put(big, "img", "", bw)
        elif tag == "meta" and (a.get("property") or a.get("name", "")).lower() in ("og:image", "og:image:url",
                                                                                     "og:image:secure_url"):
            self._put(a.get("content"), "og:image")
        elif tag == "base" and a.get("href"):
            self.base = urllib.parse.urljoin(self.base, a["href"])
        elif tag == "script" and "ld+json" in a.get("type", "").lower():
            self._ld = []

    def handle_data(self, data: str) -> None:
        if self._ld is not None:
            self._ld.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._ld is not None:
            text, self._ld = "".join(self._ld), None
            with contextlib.suppress(ValueError, RecursionError):
                self._walk(json.loads(html.unescape(text) if "&quot;" in text else text))

    def _walk(self, x: Any) -> None:
        if isinstance(x, list):
            for y in x:
                self._walk(y)
        elif isinstance(x, dict):
            for k, v in x.items():
                if k in ("image", "contentUrl", "thumbnailUrl"):
                    for y in v if isinstance(v, list) else [v]:
                        self._put(y.get("url") or y.get("contentUrl") if isinstance(y, dict) else y, "json-ld")
                elif isinstance(v, (dict, list)):
                    self._walk(v)


def _pictures_of(body: str, at: str) -> dict[str, dict]:
    p = _Pictures(at)
    with contextlib.suppress(Exception):
        p.feed(body)
        p.close()
    return p.out


def pictures(b: dict, url: Any) -> dict:
    """What pictures a page shows, and whether a permission covers each."""
    body, at = _page(b, url)
    found = _pictures_of(body, at)
    out, asked = [], {}
    for x in list(found.values())[:LIST_MAX]:
        host = rights.host_of(x["url"])
        if host not in asked:
            asked[host] = rights.allows(b, page_url=at, asset_url=x["url"], kind="photos")
        ok, why, _g = asked[host]
        out.append({**{k: v for k, v in x.items() if v}, "allowed": ok, **({} if ok else {"why": why})})
    return {"page": at, "pictures": out, **({"more": len(found) - LIST_MAX} if len(found) > LIST_MAX else {})}


def source_text(b: dict, url: Any, *, by: str = "", run_id: str | None = None) -> dict:
    """A page's wording, saved to be used in a listing: only when a permission covers its texts."""
    from . import vault
    u = _web(url)
    if u:
        ok, why, _g = rights.allows(b, page_url=u, kind="texts")
        if not ok:
            raise Refused(why)
    body, at = _page(b, url)
    ok, why, ids = rights.allows(b, page_url=at, kind="texts")
    if not ok:
        raise Refused(why)
    text = websearch.html_to_text(body, TEXT_MAX)[0] if "<" in body[:2000] else body[:TEXT_MAX]
    text = vault.redact(text).strip()
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", body[:200_000])
    raw = text.encode()
    sha = hashlib.sha256(raw).hexdigest()
    if not room_for(len(raw)):
        raise Refused(WORDS["err"]["room"])
    p = _write(folder_of(b, TEXT_DIR), f"{sha}.txt", raw)
    page = _address(at, b["id"])
    with db._write_lock:
        old = db.q1("SELECT id FROM source_texts WHERE business_id=? AND page_url=? AND sha256=?", (b["id"], page, sha))
        if old:
            db.update("source_texts", "id", old["id"], {"grant_id": ids[0]})
        tid = old["id"] if old else db.insert("source_texts", {
            "business_id": b["id"], "sha256": sha, "page_url": page, "grant_id": ids[0],
            "path": p.relative_to(b["folder"]).as_posix(), "title": _line(html.unescape(m[1]) if m else "", 300),
            "chars": len(text), "created_by": by, "run_id": run_id, "created_at": time.time()})
    for fn in list(_at_text) if not old else ():
        try:
            fn(b, tid)
        except Exception as e:
            events.emit("error", f"a saved text could not be compared: {type(e).__name__}: {str(e)[:200]}", business_id=b["id"])
    out = text_view(db.q1("SELECT * FROM source_texts WHERE id=?", (tid,)))
    if websearch.js_rendered(body, text):
        out["note"] = WORDS["note"]["browser_text"]
    return {**out, "new": not old}


def text_usable(text_id: Any, *, use: str = "", edit: str | Iterable[str] = "", provider: str = "",
                trains: bool = False, at: float | None = None) -> tuple[bool, str, list[int]]:
    """May the wording of this saved page be used now?"""
    r = db.q1("SELECT * FROM source_texts WHERE id=?", (int(text_id),)) if str(text_id).isdigit() else None
    if not r:
        return False, WORDS["why"]["text"], []
    return rights.allows(r["business_id"], page_url=r["page_url"], kind="texts", **_ask(use, edit, provider, trains, at))


def text_view(r: dict) -> dict:
    return {"id": r["id"], "page": r["page_url"], "title": r["title"], "file": r["path"], "chars": r["chars"],
            "permission": r["grant_id"], "saved_on": rights.today(r["created_at"])}



def badge(r: dict, site: str = "") -> str:
    W = WORDS["badge"]
    if r["kind"] == "made":
        return W["cutout"] if r["how"] == "cutout" else W["edited"] if r["edited"] else W["made"]
    if r["kind"] == "listing":
        return W["listing"].format(venue=rights.venue_name(r["how"].partition(":")[2]))
    if r["origin"] == "member":
        return W["member"] if r["real"] == "member" else W["own"]
    return W["source"].format(site=site) if site else W["unknown"]


def card(r: dict, site: str | None = None) -> dict:
    """One picture for the page."""
    site = site_of(r["id"]) if site is None else site
    return {"id": r["id"], "url": f"api/images/{r['id']}", "thumb": f"api/images/{r['id']}?thumb=1", "kind": r["kind"],
            "badge": badge(r, site), "site": site, "state": r["state"], "state_label": WORDS["state"][r["state"]],
            "why": r["check_note"] if r["state"] == "rejected" else r["held_why"], "w": r["width"], "h": r["height"],
            "size": r["size"], "real": r["real"], "edited": bool(r["edited"]),
            "ai": bool(r["ai"] or r["kind"] == "made" and r["how"] != "cutout"),
            "unit": r["unit"], "alt": r["alt"], "check": r["check_state"], "note": r["check_note"],
            "added_by": r["created_by"], "added_on": rights.today(r["created_at"]),
            "unknown": r["kind"] == "upload" and not r["origin"] and not site and r["state"] == "held"}


def _sites(ids: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    for n in range(0, len(ids), 500):
        part = ids[n:n + 500]
        for x in db.q("SELECT image_id, page_url, source_url FROM image_links WHERE parent_id IS NULL AND (page_url<>'' OR "
                      f"source_url<>'') AND image_id IN ({','.join('?' * len(part))}) ORDER BY id DESC", part):
            out[x["image_id"]] = rights.host_of(x["page_url"] or x["source_url"]).removeprefix("www.")
        for x in db.q("SELECT l.image_id, g.sites FROM image_links l JOIN content_grants g ON g.id=l.grant_id WHERE "
                      f"l.page_url='' AND l.source_url='' AND l.image_id IN ({','.join('?' * len(part))}) ORDER BY l.id "
                      "DESC", part):
            if x["image_id"] not in out and (named := db.jload(x["sites"], [])):
                out[x["image_id"]] = named[0]
    return out


def listed(b: dict, *, state: str = "", kind: str = "", show: str = "", site: str = "", before: int = 0,
           n: int = 60) -> tuple[list[dict], int, int]:
    """(the newest pictures that match, how many match in all, the id to ask `before` for the next ones — 0: that is all)."""
    where, args = ["business_id=?"], [b["id"]]
    if state:
        where.append("state=?")
        args.append(state)
    if kind:
        where.append("kind=?")
        args.append(kind)
    if show == "unknown":
        where.append("state='held' AND kind='upload' AND origin='' AND NOT EXISTS (SELECT 1 FROM image_links l WHERE "
                     "l.image_id=image_files.id)")
    elif show == "unlooked":
        where.append("check_state='not_checked' AND state<>'rejected'")
    elif show == "web":
        where.append("kind IN ('source','shot')")
    if site:
        h = (rights.host_of(site) or "-").removeprefix("www.")
        named = [g["id"] for g in rights.rows(b) if g["sites"][:1] == [h]]
        where.append("EXISTS (SELECT 1 FROM image_links l WHERE l.image_id=image_files.id AND (l.page_url LIKE ? OR "
                     f"l.page_url LIKE ? OR l.page_url='' AND l.grant_id IN ({','.join(map(str, named)) or 'NULL'})))")
        args += [f"%://{h}/%", f"%://www.{h}/%"]
    total = db.q1(f"SELECT COUNT(*) n FROM image_files WHERE {' AND '.join(where)}", args)["n"]
    if before:
        where.append("id<?")
        args.append(before)
    n = max(1, min(int(n), LIST_MAX))
    got = db.q(f"SELECT * FROM image_files WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?", (*args, n + 1))
    return got[:n], total, got[n - 1]["id"] if len(got) > n else 0


def view(b: dict, *, member: bool = False, **q: Any) -> dict:
    """GET …/images."""
    rows_, total, more = listed(b, **q)
    sites = _sites([r["id"] for r in rows_])
    counts = {r["state"]: r["n"] for r in db.q("SELECT state, COUNT(*) n FROM image_files WHERE business_id=? GROUP BY "
                                               "state", (b["id"],))}
    jobs = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM image_jobs WHERE business_id=? AND op<>'check' "
                                              "AND status IN ('queued','running') GROUP BY status", (b["id"],))}
    return {"images": [card(r, sites.get(r["id"], "")) for r in rows_], "total": total,
            "more": more,
            "counts": {**{s: counts.get(s, 0) for s in STATES}, "unknown": unknown(b["id"])}, "jobs": jobs,
            "library": library(), "member": member, "words": {**WORDS["page"], "state": WORDS["state"]}}


def robot_view(r: dict, *, whole: bool = False) -> dict:
    """A picture as a robot reads it; `file` lies in the business's folder and can be opened there."""
    site = site_of(r["id"])
    out = {"id": r["id"], "kind": r["kind"], "state": r["state"], "why": r["check_note"] if r["state"] == "rejected"
           else r["held_why"], "file": r["path"], "px": f"{r['width']}x{r['height']}", "bytes": r["size"], "site": site,
           "real": r["real"], "edited": bool(r["edited"]), "alt": r["alt"], "unit": r["unit"], "how": r["how"],
           "check": r["check_state"], "saw": r["check_note"] if r["state"] != "rejected" else "",
           "suppliers_mark": (r.get("logo") or "") == "yes"}
    if whole:
        links = db.q("SELECT parent_id, grant_id, page_url, source_url FROM image_links WHERE image_id=? ORDER BY id",
                     (r["id"],))
        out.update(mime=r["mime"], sha256=r["sha256"], model=r["model"], ai=r["ai"],
                   made_from=[x["parent_id"] for x in links if x["parent_id"]],
                   permissions=grants_under(r["id"]),
                   pages=list(dict.fromkeys(x["page_url"] for x in links if x["page_url"])),
                   urls=list(dict.fromkeys(x["source_url"] for x in links if x["source_url"])),
                   may_go_on=[v for v in PRESETS if usable(r["id"], use=v)[0]])
    return {k: v for k, v in out.items() if v not in ("", None, [], False)}



def review(b: dict, now: float, apply: bool) -> list[dict]:
    """What a crash, a restore or a hand in the folder left: [{check, problem, evidence, fix, applied}]."""
    out: list[dict] = []
    bid = b["id"]

    def found(check_: str, problem: str, evidence: str, fix: str, do: Callable[[], Any] | None = None) -> None:
        if apply and do:
            do()
        out.append({"check": check_, "problem": problem, "evidence": evidence, "fix": fix, "applied": bool(apply and do)})

    rows_ = db.q("SELECT * FROM image_files WHERE business_id=? AND state<>'rejected'", (bid,))
    book, folder = Book(bid, whole=True), b["folder"]
    off = [r for r in rows_ if (r["state"] == "usable") != book.usable(r["id"], {})[0]]
    fault = {r["id"]: file_fault(r, folder) for r in off}
    for key, problem in (("file", "have no file any more"), ("changed", "are not the files that were saved")):
        if gone := [i for i, x in fault.items() if x == key]:
            found(f"images_{key}", f"{count(len(gone))} {problem}", f"ids {gone[:20]}",
                  "put them on hold, so that no listing uses them", lambda gone=gone: refresh(b, gone))
    off = [r["id"] for r in off if not fault[r["id"]]]
    if off:
        found("images_state", f"the state of {count(len(off))} does not follow their permissions", f"ids {off[:20]}",
              "work it out again", lambda: refresh(b))
    stuck = [j for j in db.q("SELECT id, started_at FROM image_jobs WHERE business_id=? AND status='running' AND "
                             "started_at<?", (bid, now - 3600)) if j["id"] not in _alive]
    if stuck:
        found("images_jobs", f"{len(stuck)} picture jobs say they are running and nothing works on them",
              f"jobs {[j['id'] for j in stuck][:20]}", "put them back into the queue", _recover)
    lost = db.q1("SELECT COUNT(*) n FROM image_links l WHERE l.business_id=? AND NOT EXISTS (SELECT 1 FROM image_files f "
                 "WHERE f.id=l.image_id)", (bid,))["n"]
    if lost:
        found("images_links", f"{lost} links belong to no picture", "image_links without their picture", "delete them",
              lambda: db.x("DELETE FROM image_links WHERE business_id=? AND image_id NOT IN (SELECT id FROM image_files)",
                           (bid,)))
    root, parts = pathlib.Path(folder) / FOLDER, []
    for sub in {*SUBDIRS.values(), TEXT_DIR, THUMB_DIR}:
        d = root / sub
        if d.is_symlink() or root.is_symlink() or not d.is_dir():
            continue
        for p in d.glob(".*"):
            with contextlib.suppress(OSError):
                if now - os.lstat(p).st_mtime > DAY:
                    parts.append(p)
    if parts:
        found("images_parts", f"{len(parts)} unfinished files were left in the picture folder",
              ", ".join(p.name for p in parts[:5]), "delete them", lambda: [_unlink(p) for p in parts])
    return out


def _unlink(p: pathlib.Path) -> None:
    with contextlib.suppress(OSError):
        p.unlink()



def _member(request: Request) -> str:
    who = caller.label(request)
    if not caller.is_member(who):
        raise HTTPException(403, WORDS["err"]["agent"])
    if rights.guest(request):
        raise HTTPException(403, WORDS["err"]["guest"])
    return who


@router.get("/api/images/{iid}")
def get_image(iid: int, request: Request, thumb: int = 0, clean: int = 0):
    """A picture itself, as what it is and as nothing else (appstore.IMAGE_HEADERS)."""
    from .appstore import IMAGE_HEADERS
    if rights.guest(request):
        raise HTTPException(403, WORDS["page"]["guest"])
    r = row(iid)
    if not r:
        raise HTTPException(404, WORDS["why"]["gone"])
    try:
        raw, mime = small(r) if thumb else (without_notes(content(r)) if clean else content(r), r["mime"])
    except (Refused, Invalid) as e:
        raise HTTPException(404, str(e)) from None
    return Response(raw, media_type=mime, headers=IMAGE_HEADERS)


@router.get("/api/businesses/{bid}/images")
def get_images(bid: str, request: Request, state: str = "", kind: str = "", show: str = "", site: str = "",
               before: int = 0, n: int = 60):
    b, guest = rights.business_of(bid), rights.guest(request)
    member = caller.is_member(caller.label(request)) and not guest
    got = view(b, member=member, state=state if state in STATES else "", kind=kind if kind in KINDS else "", show=show,
               site=site, before=before, n=n)
    return {**got, "images": [], "more": 0, "jobs": {}} if guest else got


@router.post("/api/businesses/{bid}/images")
def post_images(bid: str, request: Request, body: dict = Body(default={})):
    who, b = rights.writer_of(request), rights.business_of(bid, write=True)
    files = body.get("files") if isinstance(body.get("files"), list) else []
    if not files:
        raise HTTPException(422, {"errors": [WORDS["err"]["files"]]})
    raws = [(str(f.get("name") or ""), rights.decoded(f.get("data"), SIZE_MAX, WORDS["err"]["big"], WORDS["err"]["type"]))
            for f in files[:50] if isinstance(f, dict)]
    got = rights.say(lambda: add_photos(b, raws, who, own=body.get("own") is True, this_item=body.get("this_item") is
                                        True, grant_id=body.get("grant_id"), unit=_line(body.get("unit"), 100),
                                        shows=_line(body.get("shows"), 200)))
    S, held_ = WORDS["said"], got["left"]
    if not got["ids"]:
        raise HTTPException(422, {"errors": [f"{x.get('name') or ''}: {x['why']}".lstrip(": ") for x in held_]})
    said = S["added"].format(n=count(len(got["ids"])))
    if held_:
        said += " " + S["added_left"].format(n=len(held_), why=held_[0]["why"])
    elif unknown(b["id"]):
        said += " " + S["added_unknown"]
    return {"ok": True, "said": said, "images": [card(row(i)) for i in got["ids"]], "left": held_}


@router.post("/api/businesses/{bid}/images/origin")
def post_origin(bid: str, request: Request, body: dict = Body(default={})):
    """{ids, own: true, this_item} or {ids, grant_id}: the member's word for a batch."""
    who, b = _member(request), rights.business_of(bid, write=True)
    got = rights.say(lambda: set_origin(b, body.get("ids"), who, own=body.get("own") is True, this_item=body.get(
        "this_item") is True, grant_id=body.get("grant_id"), sure=body.get("sure") is True, unit=_line(body.get("unit"), 100),
        shows=_line(body.get("shows"), 200)))
    S, n = WORDS["said"], count(len(got["done"]))
    return {"ok": True, **got, "said": S["origin_left"].format(n=n, left=len(got["left"]), why=got["left"][0]["why"])
            if got["left"] else S["origin"].format(n=n)}


@router.post("/api/businesses/{bid}/images/shows")
def post_shows(bid: str, request: Request, body: dict = Body(default={})):
    """{ids, unit, shows, this_item}: which item they show."""
    who, b, real = _member(request), rights.business_of(bid, write=True), body.get("this_item")
    ids = rights.say(lambda: say_item(b, body.get("ids"), who, _line(body.get("unit"), 100), _line(body.get("shows"), 200),
                                      real if isinstance(real, bool) else None))
    return {"ok": True, "ids": ids, "said": WORDS["said"]["shows"].format(n=count(len(ids)))}


@router.post("/api/businesses/{bid}/images/reject")
def post_reject(bid: str, request: Request, body: dict = Body(default={})):
    who, b = rights.writer_of(request), rights.business_of(bid, write=True)
    ids = rights.say(lambda: reject(b, body.get("ids"), who, body.get("why") or WORDS["page"]["reject"]))
    return {"ok": True, "ids": ids, "said": WORDS["said"]["rejected"]}


@router.post("/api/businesses/{bid}/images/restore")
def post_restore(bid: str, request: Request, body: dict = Body(default={})):
    who, b = _member(request), rights.business_of(bid, write=True)
    return {"ok": True, "ids": rights.say(lambda: restore(b, body.get("ids"), who)), "said": WORDS["said"]["restored"]}


@router.get("/api/businesses/{bid}/image-jobs")
def get_jobs(bid: str, request: Request, ids: str = ""):
    b = rights.business_of(bid)
    if rights.guest(request):
        return {"done": True, "counts": {}, "jobs": []}
    want = [int(x) for x in ids.split(",") if x.strip().isdigit()][:BATCH_MAX] or [
        r["id"] for r in db.q("SELECT id FROM image_jobs WHERE business_id=? ORDER BY id DESC LIMIT 100", (b["id"],))]
    return jobs_view(b, want) if want else {"done": True, "counts": {}, "jobs": []}



class JobsWaiting(HTTPException):

    def __init__(self, got: dict):
        n = sum(got["counts"].get(s, 0) for s in UNFINISHED)
        why = WORDS["waiting"].format(n=n, total=len(got["jobs"]))
        super().__init__(status_code=503, headers={"Retry-After": str(WAIT_POLL_S)}, detail={
            "error": "images_waiting", "deferred": True, "retry_after_s": WAIT_POLL_S, "waiting": "images",
            "position": n, "errors": [why]})


def save_from_browser(ctx: dict, args: dict) -> dict:
    """`hcb browser save-image SELECTOR`: the file of a picture the open page has loaded already — for pages behind a login."""
    import base64

    from . import agent_api, autopay, browser, cloud_browser, registration_run
    from .agent_api import Bad
    b, err = agent_api._b(ctx), WORDS["err"]
    bid, sel = b["id"], _line(args.get("selector"), 500)
    if not sel:
        raise Bad(err["selector"])
    if autopay.pay_robot_of(ctx) is not None:
        raise Bad(err["pay"])
    if why := agent_api.role_refusal("image_fetch", {}, ctx):
        raise Bad(why)
    ok, why = browser.robot_may("save-image", bid)
    if not ok:
        raise agent_api.Locked(why, browser.control(bid))
    if browser.on_member(bid) or browser.link_needed(bid, "save-image", None):
        raise Bad(err["member_computer"])
    lock = autopay.browser_lock(bid, ctx.get("run_id")) or registration_run.browser_lock(bid, ctx.get("run_id"))
    if lock:
        raise agent_api.Locked(lock, browser.control(bid))
    if not room_for(1024 * 1024):
        raise Bad(err["room"])
    agent_api._browser_lease(ctx, bid, "save-image", None, False)
    cls = cloud_browser.lease_class(bid, "robot", pay=False, script=bool(ctx.get("script")))

    def ask(want: str = "") -> dict:
        try:
            return browser.call("save_image", business_id=bid, run_id=ctx.get("run_id"), actor="robot", selector=sel,
                                want=want, most=SIZE_MAX, _robot_cmd="save-image", _lease_class=cls, timeout=60)
        except browser.HumanInControl as e:
            raise agent_api.Locked(agent_api._browser_words(e), browser.control(bid)) from None
        except browser.Temporary as e:
            raise agent_api.BrowserTemporary(agent_api._browser_words(e)) from None
        except Exception as e:
            raise Bad(f"browser save-image failed: {agent_api._browser_words(str(e) or type(e).__name__)}") from None

    seen = ask()
    page, src = seen["url"], seen["src"]
    asset = "" if re.match(r"(?i)(data|blob):", src) else src
    if asset and not rights.host_of(asset):
        raise Bad(err["src"])
    ok, why, _g = rights.allows(b, page_url=page, asset_url=asset, kind="photos")
    if not ok:
        raise Bad((_ask_host(b, page, asset) if asset else "") or why)
    raw = base64.b64decode(ask(src)["data"])
    r, new = rights.robot_say(lambda: save(b, raw, kind="shot", how="browser", by=rights._robot(ctx),
                                           run_id=ctx.get("run_id"), page_url=page, source_url=asset,
                                           alt=seen.get("alt") or ""))
    agent_api._emit(ctx, "tool", f"hcb browser save-image: picture #{r['id']} from {rights.host_of(page)}")
    return {"ok": True, "new": new, "image": robot_view(r)}


def register_agent_commands() -> None:
    """`hcb image …` and `hcb source text`."""
    from .agent_api import Bad, _b, _emit, handler
    handler = rights.robots_words(handler)
    say = rights.robot_say

    def who(ctx: dict) -> dict:
        return {"by": rights._robot(ctx), "run_id": ctx.get("run_id")}

    @handler("image_fetch")
    def image_fetch(ctx, body):
        b, page = _b(ctx), body.get("page")
        items = [{"url": x.get("url"), "page": x.get("page") or page} if isinstance(x, dict) else {"url": x, "page": page}
                 for x in (body.get("urls") if isinstance(body.get("urls"), list) else [])]
        jobs = say(lambda: fetch(b, items, **who(ctx)))
        ids = [j["id"] for j in jobs]
        _emit(ctx, "tool", f"hcb image fetch: {len(ids)} from {rights.host_of(items[0]['page'])}")
        left = [str(j["id"]) for j in jobs if j["status"] in UNFINISHED]
        out = {"jobs": jobs}
        if left:
            some = " ".join(left[:20]) + (" …" if len(left) > 20 else "")
            out["note"] = WORDS["note"]["fetch"].format(ids=some)
        return out

    @handler("image_status")
    def image_status(ctx, body):
        b = _b(ctx)
        return jobs_view(b, say(lambda: _ids(b, body.get("ids"), "job", "image_jobs")))

    @handler("image_wait")
    def image_wait(ctx, body):
        b = _b(ctx)
        got = jobs_view(b, say(lambda: _ids(b, body.get("ids"), "job", "image_jobs")))
        if not got["done"] and not got.get("note"):
            raise JobsWaiting(got)
        return got

    @handler("image_pictures")
    def image_pictures(ctx, body):
        b = _b(ctx)
        return say(lambda: pictures(b, body.get("url")))

    @handler("source_text")
    def source_text_(ctx, body):
        b = _b(ctx)
        got = say(lambda: source_text(b, body.get("url"), **who(ctx)))
        _emit(ctx, "tool", f"hcb source text: #{got['id']} {rights.host_of(got['page'])}")
        return got

    @handler("image_add")
    def image_add(ctx, body):
        b, E = _b(ctx), WORDS["err"]
        paths = body.get("paths") if isinstance(body.get("paths"), list) else []
        if not paths or len(paths) > LIST_MAX:
            raise Bad(E["many"].format(n=LIST_MAX, what="files") if paths else E["none"].format(what=E["what"]["path"]))
        out, errs, sites, copies = [], [], set(), []
        for p in paths:
            try:
                got = add(b, read_inside(b, p, SIZE_MAX), real="robot" if body.get("real") else "",
                          unit=_line(body.get("unit"), 100), alt=_line(body.get("alt"), 500), **who(ctx))
            except (Invalid, Refused) as e:
                errs.append(f"{_line(p, 120)}: {e}" if _line(p, 120) not in str(e) else str(e))
                continue
            out.append(robot_view(got["row"]))
            if got["site"]:
                sites.add(got["site"])
            if got["copy"]:
                copies.append((got["row"]["id"], got["copy"]))
        if not out:
            raise Bad(errs)
        N = WORDS["note"]
        notes = [N["matched"].format(site=s) for s in sorted(sites)] + [N["copy"].format(id=i, twin=t) for i, t in copies[:20]]
        if any(x["state"] == "held" and not x.get("site") for x in out):
            notes.append(N["held"])
        if not library():
            notes.append(N["no_library"])
        _emit(ctx, "tool", f"hcb image add: {count(len(out))}")
        return {"images": out, **({"errors": errs} if errs else {}), **({"note": " ".join(notes)} if notes else {})}

    @handler("image_list")
    def image_list(ctx, body):
        b, E = _b(ctx), WORDS["err"]
        state, kind = str(body.get("state") or ""), str(body.get("kind") or "")
        if state and state not in STATES or kind and kind not in KINDS:
            raise Bad(E["state"].format(known=", ".join((*STATES, *KINDS))))
        n, before = (int(v) if str(v or "").isdigit() else 0 for v in (body.get("n"), body.get("before")))
        rows_, total, more = listed(b, state=state, kind=kind, site=str(body.get("site") or ""), before=before,
                                    n=n or 50)
        return {"images": [robot_view(r) for r in rows_], "total": total, **({"before": more} if more else {})}

    @handler("image_show")
    def image_show(ctx, body):
        b = _b(ctx)
        return {"image": robot_view(row(say(lambda: _ids(b, [body.get("id")]))[0]), whole=True)}

    @handler("image_check")
    def image_check(ctx, body):
        b = _b(ctx)
        ids = say(lambda: _ids(b, body.get("ids")))
        return {"checks": [say(lambda i=i: check(b, i, body.get("venue") or "", body)) for i in ids]}

    @handler("image_reject")
    def image_reject(ctx, body):
        b = _b(ctx)
        ids = say(lambda: reject(b, body.get("ids"), rights._robot(ctx), body.get("why") or ""))
        _emit(ctx, "tool", f"hcb image reject: {count(len(ids))}")
        return {"ok": True, "ids": ids}

    @handler("image_prepare")
    def image_prepare(ctx, body):
        b, out, errs = _b(ctx), [], []
        for i in say(lambda: _ids(b, body.get("ids"))):
            try:
                got = prepare(b, i, body.get("venue") or "", body, **who(ctx))
                out.append({"from": i, "image": robot_view(got["row"]), **({"notes": got["notes"]} if got["notes"]
                                                                           else {})})
            except (Invalid, Refused) as e:
                errs.append(f"#{i}: {e}")
        if not out:
            raise Bad(errs)
        return {"prepared": out, **({"errors": errs} if errs else {})}
