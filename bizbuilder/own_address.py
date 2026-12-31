from __future__ import annotations

import hashlib
import json
import os
import re
import time

from fastapi import Request

from . import config, db

DOMAIN = os.environ.get("HCB_BUILDER_DOMAIN", "builder.hyperc.com")
BACK_PATH = "/connect/callback"
AGAIN_S = 86400.0

db.register_schema("""
CREATE TABLE IF NOT EXISTS registration_address (
  label TEXT PRIMARY KEY,
  link_sha TEXT NOT NULL,
  seen_at REAL NOT NULL
);
""")

_last: dict[str, tuple[str, str, float]] = {}


def _sha(link: str) -> str:
    return hashlib.sha256(link.encode()).hexdigest()


def label_of(host: str) -> str:
    m = re.fullmatch(r"([a-z0-9]{12})\." + re.escape(DOMAIN), (host or "").strip().lower().split(":")[0])
    return m[1] if m else ""


def note(request: Request, link: str) -> None:
    """Called for every request under a valid workspace link (app.gate)."""
    try:
        label = label_of(request.headers.get("host") or "")
        if not label:
            return
        from . import app_access, connections
        from .bot import api as edge
        sha, now = _sha(link), time.time()
        was = _last.get("at")
        if was and was[:2] == (label, sha) and now - was[2] < AGAIN_S:
            return
        who, owner = app_access.header_viewer(request), app_access.known_owner()
        if not connections.offered() or edge.edge_refusal(request) is not None or not who or not owner or who["id"] != owner["id"]:
            return
        db.x("INSERT INTO registration_address (label, link_sha, seen_at) VALUES (?,?,?) ON CONFLICT(label) DO UPDATE SET "
             "link_sha=excluded.link_sha, seen_at=excluded.seen_at", (label, sha, now))
        _last["at"] = (label, sha, now)
    except Exception as e:
        print(f"[own_address] not noted: {type(e).__name__}", flush=True)


def _links() -> set[str]:
    """The hashes of the workspace links that are valid now."""
    try:
        data = json.loads(config.GATEWAY_STATE.read_text())
    except (OSError, ValueError):
        return set()
    now = time.time()
    return {_sha(t) for s in data.get("sessions", []) if not s.get("revoked") and float(s.get("expires") or 0) > now
            for t in (s.get("sid"), *(s.get("aliases") or [])) if t}


def current() -> str:
    from . import connections
    if not connections.offered():
        return ""
    live = _links()
    for r in db.q("SELECT label, link_sha FROM registration_address ORDER BY seen_at DESC"):
        if r["link_sha"] in live:
            return f"https://{r['label']}.{DOMAIN}"
    return ""


def back() -> str:
    at = current()
    return at + BACK_PATH if at else ""
