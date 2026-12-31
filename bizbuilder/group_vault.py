from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Body, HTTPException, Request

from . import account, caller, config, db, events, hub_store, vault

router = APIRouter()

PASS_S = 120
REGISTER_RETRY_S = 1800
GROUPS_TTL_S = 300
SEALED_MAX = 16_384
COPIES_PER_PUT = 200
FORMAT = 0x01
INFO = b"hyperc-group-vault-v1|"
KINDS = ("login", "api_key", "note", "totp")
UGS_CLOUD_DEFAULT = "http://10.11.0.4:8139"
REG_SETTING = "group_vault_registration"
_CID = re.compile(r"gcr_[A-Za-z0-9]{1,40}")
_CNF = re.compile(r"cnf_[A-Za-z0-9]{4,40}")
_GID = re.compile(r"grp_[A-Za-z0-9]{1,40}")
_INSTALL = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")

db.register_schema("""
CREATE TABLE IF NOT EXISTS group_vault_out (
  credential_id TEXT PRIMARY KEY,

  local_entry TEXT NOT NULL,
  group_id TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  plaintext_sha TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  share_name TEXT NOT NULL DEFAULT '',
  group_name TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',
  confirm_id TEXT,
  confirm_url TEXT,
  confirm_expires_at REAL,
  sealed_at REAL,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS group_vault_pins (
  account_id INTEGER NOT NULL,
  install_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  first_seen REAL NOT NULL,
  accepted_at REAL,
  username TEXT NOT NULL DEFAULT '',
  x25519_public TEXT NOT NULL DEFAULT '',
  ed25519_public TEXT NOT NULL DEFAULT '',
  pending_fingerprint TEXT,
  pending_x25519 TEXT,
  pending_ed25519 TEXT,
  pending_seen REAL,
  PRIMARY KEY (account_id, install_id)
);
CREATE TABLE IF NOT EXISTS group_vault_in (
  credential_id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  group_name TEXT NOT NULL DEFAULT '',
  owner_account INTEGER,
  owner_username TEXT NOT NULL DEFAULT '',
  owner_install TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT '',
  hub_version INTEGER,
  version INTEGER,
  local_name TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  problem TEXT NOT NULL DEFAULT '',
  opened_at REAL,
  updated_at REAL NOT NULL
);
""")

WORDS = {
    "agent": "Sharing passwords with a group is the member's — ask them (Passwords & Keys → “Share with a group…”).",
    "guest": "Sharing this Business Builder's passwords is its owner's (@{owner}) — ask them.",
    "guest_unknown": "Sharing this Business Builder's passwords is its owner's — ask them.",
    "no_key": "Group passwords need a registered HyperC account — log in with your P34 key.",
    "hub_old": "Group passwords aren't available from HyperC's hub yet — try again after its next update.",
    "hub_down": "HyperC's hub can't be reached right now — try again in a few minutes.",
    "key_file": "This Business Builder's group key file can't be read — group passwords are paused here. Write to "
                "support@hyperc.com.",
    "owner_unknown": "HyperC hasn't said which account this Business Builder belongs to yet — try again in a minute.",
    "title": "Shared with groups",
    "intro": "Share a password with one of your HyperC groups: each member's Business Builder receives it encrypted "
             "for that Business Builder alone — their robots can use it, nobody sees it on screen, and HyperC can't "
             "read it.",
    "fingerprint_label": "This Business Builder's fingerprint",
    "fingerprint_tip": "Members who share passwords with you see this fingerprint on their Vault page — compare it "
                       "with them to be sure their passwords come to this Business Builder",
    "settings_title": "Group passwords",
    "settings_link": "Shared with groups — on Passwords & Keys →",
    "settings_link_tip": "Share passwords with your groups, see what they share with you and the Business Builders "
                         "you trust",
    "reg": {"container": "Registered — passwords your groups share come to this Business Builder.",
            "web": "Registered (confirmed on HyperC) — passwords your groups share come to this Business Builder.",
            "pending": "Waiting for you to confirm this Business Builder's key on HyperC — passwords your groups "
                       "share come here once you do.",
            "none": "This Business Builder isn't registered for group passwords yet — register it to receive what "
                    "your groups share."},
    "register": "Register this Business Builder",
    "register_tip": "Register this Business Builder's key with HyperC — you confirm it on HyperC's page (a new tab)",
    "open_confirm": "Confirm on HyperC ↗",
    "confirm_tip": "Open HyperC's confirm page (a new tab), signed in to your HyperC account",
    "registered_said": "This Business Builder is registered — passwords your groups share come here.",
    "register_confirm_said": "Confirm this Business Builder's key on HyperC's page (a new tab) — passwords your "
                             "groups share come here once you do.",
    "register_failed": "HyperC didn't take this Business Builder's key: {why}",
    "sync": "Sync now",
    "sync_tip": "Send and receive group passwords now instead of waiting for the next sync (every 2 minutes)",
    "synced_said": "Synced.",
    "share": "Share with a group…",
    "share_tip": "Share this entry with one of your HyperC groups — every member's robots can use it",
    "share_title": "Share “{name}” with a group",
    "share_group": "Group",
    "share_name": "Name the group sees",
    "share_name_hint": "Letters, digits, spaces and . _ - (at most 64). Members find it as “<group>.<name>” in their "
                       "Passwords & Keys.",
    "share_warning": "Every member of the group — and whoever joins it later — receives it in their own Business "
                     "Builder. Their robots can use it; nobody sees it on screen. Unsharing later can't take back "
                     "what they had: you would change the password.",
    "share_go": "Share",
    "share_cancel": "Cancel",
    "share_none": "You can share only into a group where you may publish and that people can't join freely — none "
                  "of your groups is one right now.",
    "group_open": "anyone can join it — passwords are never shared there",
    "group_no_publish": "only its owner and admins share there",
    "shared_said": "Shared with “{group}” — its members' Business Builders receive it at their next sync.",
    "shared_confirm": "Confirm the share on HyperC's page (a new tab) — nothing is shared until you do.",
    "out_head": "Shared by you",
    "out_none": "You haven't shared a password with a group.",
    "out_line": "“{entry}” → {group} as “{name}”",
    "status": {"confirm": "waiting for your confirmation on HyperC", "active": "shared",
               "orphaned": "this Business Builder no longer holds it — share it again from your current Business "
                           "Builder", "revoked": "unshared"},
    "received": "received by {n} of {m}",
    "waiting_for": "waiting for: {names}",
    "unlinked": "not linked to an entry here — unshare it and share it again from this Business Builder",
    "elsewhere": "shared from another of your Business Builders — it sends the copies",
    "unshare": "Unshare",
    "unshare_tip": "Stop sharing it with the group — the members' copies are deleted",
    "unshare_title": "Unshare “{name}”?",
    "unshare_text": "The group's members lose it from their Business Builders. People who had it may have seen it or "
                    "used it — change the password if that matters.",
    "unshared_said": "Unshared. People who had it may have seen it — change the password.",
    "in_head": "Shared with you",
    "in_line": "“{local}” from @{owner} via {group}",
    "in_state": {"open": "read-only — your robots use it", "pending": "waiting for @{owner}'s Business Builder to "
                 "send it", "problem": "couldn't be opened: {why}", "key_changed": "@{owner}'s Business Builder has a "
                 "new key — accept it below to receive this"},
    "not_registered": "Register this Business Builder (above) to receive it.",
    "badge": "read-only · from @{owner} via {group}",
    "badge_tip": "Shared with you by @{owner} through the group “{group}”: your robots use it; only @{owner} changes "
                 "it, and nobody sees it on screen",
    "keys_head": "Business Builders you trust",
    "keys_intro": "The first time a Business Builder sends or receives a group password here, its fingerprint is "
                  "remembered. A changed one is used only after you accept it — check it with its owner first.",
    "key_line": "@{user} · {fp}",
    "key_line_signing": "@{user} · signing key {fp} (its full fingerprint, as on @{user}'s Settings, shows once you "
                        "share a password with them)",
    "key_changed": "@{user}'s Business Builder shows a NEW key: {new} (it was {old}). Accept it only after checking "
                   "with @{user} — until then nothing is sent to it or opened from it.",
    "accept": "Accept the new key",
    "accept_tip": "Trust this new key: passwords go to (and come from) it from the next sync",
    "accepted_said": "Accepted — the new key is used from the next sync.",
    "bad_entry": "That entry isn't in your Vault.",
    "internal": "That is one of the app's own entries — it can't be shared.",
    "code": "A checkout code is never shared.",
    "mailbox": "A mailbox or sign-in steps are never shared (each member keeps their own).",
    "phone": "A phone number is never shared (each member keeps their own).",
    "connection": "An access the app keeps is never shared: its key changes by itself.",
    "shared_in": "That password was shared with you — only its owner shares it.",
    "no_secret": "That entry has no password / key / secret to share.",
    "bad_group": "Choose one of your groups.",
    "open_refused": "Anyone can join “{group}” — passwords are never shared there.",
    "publish_refused": "Only the owner and admins of “{group}” share there.",
    "bad_name": "Name: letters, digits, spaces and . _ - (at most 64, starting with a letter or a digit).",
    "already": "“{entry}” is shared with “{group}” already.",
    "bad_share": "That share is not there any more.",
    "bad_key": "There is no new key to accept for that Business Builder.",
    "groups_down": "Your groups can't be read from HyperC's hub right now — try again in a few minutes.",
    "problem": {"format": "it isn't in a form this Business Builder reads", "decrypt": "it doesn't open with this "
                "Business Builder's key", "signature": "its signature doesn't match its owner's key — it was not "
                "used", "plaintext": "what it holds doesn't match its share — it was not used", "owner": "it now "
                "comes from another Business Builder than before — it was not used", "name": "its name is taken by "
                "an entry of yours", "kind": "it holds something this Business Builder doesn't take"},
    "event_shared": "the member shared the Vault entry “{entry}” with the group “{group}”",
    "event_unshared": "the member stopped sharing “{entry}” with the group “{group}”",
    "event_gone": "the Vault entry “{entry}” was deleted here, so its share with “{group}” was ended",
    "event_in": "@{owner} shared “{local}” with you via {group} (read-only in Passwords & Keys)",
    "event_out": "“{local}” is no longer shared with you (via {group}) — it was removed from Passwords & Keys",
    "notify_in": "@{owner} shared “{local}” with you via {group} — it is in Passwords & Keys (read-only)",
    "notify_register": "@{owner} shared a password with you via {group} — register this Business Builder on "
                       "Passwords & Keys (“Shared with groups”) to receive it.",
    "notify_key": "@{user}'s Business Builder has a new key — group passwords to and from it wait until you accept it "
                  "on Passwords & Keys",
    "robot_pending": "“{name}” was shared with you by @{owner} via {group} but hasn't arrived yet: it waits for "
                     "@{owner}'s Business Builder to send it (it does when that Business Builder is running). Work "
                     "on without it meanwhile, or try again later — `hcb vault list` marks it pending until it is "
                     "here.",
    "robot_key": "“{name}” was shared with you by @{owner} via {group} but waits for the member to accept @{owner}'s "
                 "new key on Passwords & Keys — ask them (`hcb ask`), never for the password itself.",
    "robot_problem": "“{name}” was shared with you by @{owner} via {group} but couldn't be opened here ({why}) — "
                     "tell the member; never ask for the password itself.",
}

HUB_WORDS = {
    "open_group": "Anyone can join that group — passwords are never shared there.",
    "publish_not_allowed": "Only the group's owner and admins share there.",
    "unknown_group": "That group is not there any more (or you are not a member).",
    "unknown_credential": "That share is not there any more.",
    "too_many_credentials": "That group holds as many shared passwords as HyperC allows — unshare one first.",
    "too_many_keys": "Your account has as many Business Builders registered for group passwords as HyperC allows.",
    "too_many_confirmations": "Too many confirmations are waiting on HyperC — confirm or cancel those first.",
    "invalid": "HyperC refused it: some details are not valid.",
    "not_owner": "Only the share's owner (or the group's owner and admins) can do that.",
    "_sign_in": "That needs a registered HyperC account — log in with your P34 key.",
    "_other": "HyperC's hub refused it ({code}).",
}


class Unsealable(ValueError):

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason



def b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def unb64(v: Any, n: int | None = None) -> bytes | None:
    if not isinstance(v, str) or not v.strip() or len(v) > 64_000:
        return None
    s = v.strip()
    s += "=" * (-len(s) % 4)
    try:
        raw = base64.b64decode(s, altchars=b"-_", validate=True) if ("-" in s or "_" in s) else \
            base64.b64decode(s, validate=True)
    except ValueError:
        return None
    return raw if n is None or len(raw) == n else None


def fingerprint(x25519_public: bytes, ed25519_public: bytes) -> str:
    h = hashlib.sha256((x25519_public or b"") + ed25519_public).hexdigest()
    return " ".join(h[i:i + 4] for i in range(0, 64, 4))


def _raw_pub(k: X25519PublicKey | Ed25519PublicKey) -> bytes:
    return k.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _raw_priv(k: X25519PrivateKey | Ed25519PrivateKey) -> bytes:
    return k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())



def aad_of(credential_id: str, version: int, recipient_install: str) -> bytes:
    return f"{credential_id}|{int(version)}|{recipient_install}".encode()


def plaintext_bytes(pt: dict) -> bytes:
    return json.dumps(pt, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def usable_x25519(pub: bytes) -> bool:
    try:
        X25519PrivateKey.generate().exchange(X25519PublicKey.from_public_bytes(pub))
        return True
    except ValueError:
        return False


def seal(pt: dict, *, signer: Ed25519PrivateKey, recipient_x25519: bytes, credential_id: str, version: int,
         recipient_install: str) -> str:
    aad = aad_of(credential_id, version, recipient_install)
    p = plaintext_bytes(pt)
    sig = signer.sign(INFO + aad + b"|" + p)
    payload = json.dumps({"p": p.decode("utf-8"), "sig": b64(sig)}, separators=(",", ":")).encode("utf-8")
    eph = X25519PrivateKey.generate()
    shared = eph.exchange(X25519PublicKey.from_public_bytes(recipient_x25519))
    k = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=INFO + aad).derive(shared)
    nonce = os.urandom(12)
    ct = ChaCha20Poly1305(k).encrypt(nonce, payload, aad)
    return b64(bytes([FORMAT]) + _raw_pub(eph.public_key()) + nonce + ct)


def open_sealed(sealed: str, *, recipient: X25519PrivateKey, owner_ed25519: bytes, credential_id: str, version: int,
                recipient_install: str) -> dict:
    raw = unb64(sealed)
    if raw is None or len(raw) < 1 + 32 + 12 + 16 or raw[0] != FORMAT:
        raise Unsealable("format")
    aad = aad_of(credential_id, version, recipient_install)
    try:
        shared = recipient.exchange(X25519PublicKey.from_public_bytes(raw[1:33]))
        k = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=INFO + aad).derive(shared)
        payload = ChaCha20Poly1305(k).decrypt(raw[33:45], raw[45:], aad)
    except (InvalidTag, ValueError):
        raise Unsealable("decrypt") from None
    try:
        doc = json.loads(payload.decode("utf-8"))
        p, sig = doc["p"], unb64(doc["sig"], 64)
        if not isinstance(p, str) or sig is None:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise Unsealable("format") from None
    try:
        Ed25519PublicKey.from_public_bytes(owner_ed25519).verify(sig, INFO + aad + b"|" + p.encode("utf-8"))
    except (InvalidSignature, ValueError):
        raise Unsealable("signature") from None
    try:
        pt = json.loads(p)
    except ValueError:
        raise Unsealable("plaintext") from None
    if not isinstance(pt, dict) or pt.get("credential_id") != credential_id or pt.get("version") != int(version):
        raise Unsealable("plaintext")
    return pt



class Keys:
    def __init__(self, x: X25519PrivateKey, ed: Ed25519PrivateKey):
        self.x, self.ed = x, ed
        self.x_pub, self.ed_pub = _raw_pub(x.public_key()), _raw_pub(ed.public_key())
        self.fingerprint = fingerprint(self.x_pub, self.ed_pub)

    def public(self) -> dict:
        return {"x25519_public": b64(self.x_pub), "ed25519_public": b64(self.ed_pub)}


class KeyFileError(RuntimeError):
    """The key file is there but cannot be read: never overwritten (the pass stops; the page says so)."""


_keys: dict[str, Any] = {"path": None, "keys": None}
_keys_lock = threading.Lock()


def key_file():
    return config.HOME / "group_vault.key"


def _read_keys(path) -> Keys:
    try:
        doc = json.loads(path.read_text())
        x = X25519PrivateKey.from_private_bytes(unb64(doc["x25519"], 32))
        ed = Ed25519PrivateKey.from_private_bytes(unb64(doc["ed25519"], 32))
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise KeyFileError(f"{type(e).__name__}") from None
    return Keys(x, ed)


def keys(create: bool = True) -> Keys | None:
    path = key_file()
    with _keys_lock:
        if _keys["path"] == str(path) and _keys["keys"] is not None and path.exists():
            return _keys["keys"]
        if not path.exists():
            if not create:
                return None
            x, ed = X25519PrivateKey.generate(), Ed25519PrivateKey.generate()
            doc = {"v": 1, "alg": "x25519+ed25519", "x25519": b64(_raw_priv(x)), "ed25519": b64(_raw_priv(ed)),
                   "created_at": time.time()}
            try:
                fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "w") as fh:
                    fh.write(json.dumps(doc))
        k = _read_keys(path)
        _keys.update(path=str(path), keys=k)
        return k


def install_id() -> str:
    from . import markets
    return markets.install_id()



def available() -> bool:
    """A registered key and a hub that has group passwords."""
    return bool(hub_store.key()) and hub_store.has("group_credentials")


def _enabled() -> bool:
    return os.environ.get("HCB_GROUP_VAULT", "on").strip().lower() != "off"


def hub_words(e: Exception) -> str:
    if isinstance(e, hub_store.HubError):
        if e.status == 401:
            return HUB_WORDS["_sign_in"]
        said = hub_store.said(e, 300)
        w = HUB_WORDS.get(e.code) if e.code and not e.code.startswith("_") else None
        return w or said or HUB_WORDS["_other"].format(code=e.code or e.status)
    return WORDS["hub_old"] if getattr(e, "missing", False) else WORDS["hub_down"]


def _hub(method: str, path: str, **kw) -> dict:
    return hub_store.json_of(hub_store.call(method, path, timeout=kw.pop("timeout", 20), **kw))


def _refusal(e: Exception) -> HTTPException:
    if isinstance(e, hub_store.HubError):
        status = 409 if e.status == 401 else e.status if 400 <= e.status < 500 else 502
        return HTTPException(status, {"errors": [hub_words(e)], "code": e.code or str(e.status)})
    return HTTPException(503, {"errors": [hub_words(e)], "code": "hub_old" if getattr(e, "missing", False)
                               else "hub_down"})


def ugs_url() -> str:
    u = os.environ.get("P34_WS_UGS_URL") or os.environ.get("HCB_UGS_URL") or ""
    if not u:
        u = str(getattr(config, "UGS_URL", "") or "").rstrip("/")
        if u == f"{config.PUBLIC_BASE_URL}/ugs":
            u = ""
    return str(u or (UGS_CLOUD_DEFAULT if config.EDITION == "cloud" else "")).rstrip("/")


_gw: dict[str, Any] = {"client": None, "transport": None}


def set_gateway_transport(transport: httpx.BaseTransport | None) -> None:
    """Tests: the gateway's calls go to `transport` (httpx.MockTransport) — None restores the network."""
    if _gw["client"] is not None:
        _gw["client"].close()
    _gw.update(client=None, transport=transport)


def _gateway() -> httpx.Client:
    if _gw["client"] is None:
        _gw["client"] = httpx.Client(timeout=httpx.Timeout(10, connect=4), transport=_gw["transport"],
                                     follow_redirects=False)
    return _gw["client"]


def confirm_link(url: Any) -> str | None:
    if not isinstance(url, str) or len(url) > 600 or not url.startswith("https://") or re.search(r"[\s\"<>\\]", url):
        return None
    try:
        u, base = urlsplit(url), urlsplit(config.HUB_PUBLIC_URL or "")
        u.port, base.port
    except ValueError:
        return None
    if not base.hostname or u.username or u.password or u.query or u.fragment or base.scheme != "https":
        return None
    if (u.hostname or "").lower() != base.hostname.lower() or u.port != base.port:
        return None
    prefix = base.path.rstrip("/") + "/confirm/"
    if not u.path.startswith(prefix) or not _CNF.fullmatch(u.path[len(prefix):]):
        return None
    return config.hub_signin(url)


def _confirm_of(data: dict) -> dict | None:
    if not isinstance(data, dict) or data.get("status") != "confirm":
        return None
    raw = data.get("confirm_url") if isinstance(data.get("confirm_url"), str) else ""
    cid = raw.rstrip("/").rsplit("/", 1)[-1] if raw else ""
    exp = data.get("expires_at")
    if isinstance(exp, str):
        from . import app_access
        exp = app_access._ts(exp)
    return {"id": cid if _CNF.fullmatch(cid) else None, "url": confirm_link(raw),
            "expires_at": float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None}


def confirm_state(confirm_id: str) -> tuple[str, dict]:
    try:
        d = _hub("GET", f"/v1/confirm/{quote(confirm_id, safe='')}", timeout=10)
    except hub_store.HubError as e:
        return ("expired", {}) if e.status in (404, 410) else ("", {})
    except hub_store.HubDown:
        return "", {}
    out = str(d.get("outcome") or d.get("state") or d.get("status") or "")
    out = {"confirm": "pending", "open": "pending", "applied": "applied", "refused": "refused", "expired": "expired",
           "cancelled": "cancelled", "canceled": "cancelled", "pending": "pending"}.get(out, out)
    res = d.get("result") if isinstance(d.get("result"), dict) else {}
    if not res and isinstance(d.get("result_json"), str):
        res = db.jload(d["result_json"], {}) or {}
    return out, res if isinstance(res, dict) else {}



def registration() -> dict:
    """{state: container | web | pending | none, confirm_url?, confirm_id?, expires_at?, tried_at?, why?} for THIS key (a new key file starts over)."""
    d = db.get_setting(REG_SETTING) or {}
    try:
        k = keys(create=False)
    except KeyFileError:
        return {"state": "none"}
    if not isinstance(d, dict) or not k or d.get("fingerprint") != k.fingerprint:
        return {"state": "none"}
    return d


def _set_registration(k: Keys, **kw) -> dict:
    d = {"fingerprint": k.fingerprint, "at": time.time(), **kw}
    db.set_setting(REG_SETTING, d)
    return d


def _gateway_register(k: Keys) -> str | None:
    base = ugs_url()
    if not base:
        return None
    h = {"User-Agent": config.USER_AGENT}
    key = account.p34_key()
    if key:
        h["Authorization"] = f"Bearer {key}"
    try:
        r = _gateway().put(f"{base}/v1/vault-key", json={"install_id": install_id(), **k.public()}, headers=h)
    except httpx.HTTPError:
        return None
    if r.status_code >= 300:
        return None
    try:
        d = r.json()
    except ValueError:
        d = {}
    via = d.get("bound_via") if isinstance(d, dict) else None
    return "container" if via in (None, "container") else None


def register(*, member: bool = False) -> dict:
    k = keys(create=True)
    if _gateway_register(k) == "container":
        return _set_registration(k, state="container")
    prev = registration()
    if not member:
        kept = {x: prev[x] for x in ("confirm_url", "confirm_id", "expires_at") if prev.get(x)}
        state = prev.get("state") if prev.get("state") in ("web", "pending") else "none"
        return _set_registration(k, **kept, state=state, tried_at=time.time())
    data = _hub("PUT", f"/v1/vault-keys/{quote(install_id(), safe='')}", json=k.public())
    c = _confirm_of(data)
    if c is not None:
        return _set_registration(k, state="pending", confirm_id=c["id"], confirm_url=c["url"],
                                 expires_at=c["expires_at"], tried_at=time.time())
    inner = data.get("key") if isinstance(data.get("key"), dict) else {}
    via = data.get("bound_via") or inner.get("bound_via")
    return _set_registration(k, state=via if via in ("container", "web") else "pending", tried_at=time.time())


def _registration_pass(now: float) -> dict:
    """The pass's part: a confirmation followed; the gateway tried again when this install is not bound."""
    k = keys(create=True)
    reg = registration()
    st = reg.get("state")
    if st == "pending" and reg.get("confirm_id"):
        out, _ = confirm_state(reg["confirm_id"])
        if out == "applied":
            return _set_registration(k, state="web")
        if out in ("refused", "expired", "cancelled"):
            reg = _set_registration(k, state="none", why=out)
            st = "none"
    if st not in ("container", "web") and now - float(reg.get("tried_at") or 0) >= REGISTER_RETRY_S:
        return register(member=False)
    return reg



_groups: dict[str, Any] = {"at": 0.0, "value": None}


def _flag(v: Any) -> bool | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(v)


def groups(force: bool = False) -> list[dict] | None:
    now = time.time()
    ttl = GROUPS_TTL_S if _groups["value"] is not None else 60
    if not force and now - _groups["at"] < ttl:
        return _groups["value"]
    value = None
    if hub_store.key():
        try:
            rows = _hub("GET", "/v1/lib/groups", timeout=10).get("groups")
            value = []
            for g in rows if isinstance(rows, list) else []:
                if not isinstance(g, dict) or not isinstance(g.get("id"), str) or not _GID.fullmatch(g["id"]):
                    continue
                s = g.get("settings") if isinstance(g.get("settings"), dict) else {}
                role = g.get("role") if g.get("role") in ("owner", "admin", "member") else "member"
                can = _flag(g.get("can_publish"))
                if can is None:
                    can = _flag((g.get("viewer") or {}).get("can_publish")) if isinstance(g.get("viewer"), dict) \
                        else None
                if can is None:
                    mp = _flag(s.get("member_publish") if "member_publish" in s else g.get("member_publish"))
                    can = role in ("owner", "admin") or mp is not False
                open_ = (s.get("join_policy") or g.get("join_policy")) == "open"
                why = WORDS["group_open"] if open_ else None if can else WORDS["group_no_publish"]
                value.append({"id": g["id"], "name": " ".join(str(g.get("name") or g["id"]).split())[:80],
                              "role": role, "members": g.get("members") if isinstance(g.get("members"), int) else None,
                              "shareable": bool(can) and not open_, "open": open_, "why": why})
        except (hub_store.HubDown, hub_store.HubError):
            value = None
    _groups.update(at=now, value=value)
    return value


def forget_groups() -> None:
    _groups.update(at=0.0, value=None)


def group_options(gs: list[dict] | None) -> list[dict]:
    """The pickers' options: {value, label, disabled, why}."""
    return [{"value": g["id"], "label": g["name"] + (f" — {g['why']}" if g["why"] else ""),
             "disabled": not g["shareable"], "why": g["why"]} for g in gs or []]



def _member_only(request: Any) -> None:
    from . import app_access
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    who = app_access.viewer(request)
    if who["guest"]:
        raise HTTPException(403, WORDS["guest"].format(owner=who["owner_username"]) if who["owner_username"]
                            else WORDS["guest_unknown"])


def _owner() -> dict | None:
    from . import app_access
    return app_access.owner()



def _slug(s: str, n: int) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", str(s or "").lower()).strip("-._")
    return re.sub(r"[-._]+$", "", s[:n])


def share_name_of(entry: str) -> str:
    """The name a group sees for a local entry: its own when it fits the hub's rule, else slugged."""
    e = " ".join(str(entry or "").split())[:64]
    return e if _NAME.fullmatch(e) else (_slug(entry, 64) or "password")


def _content(row: dict, share_name: str) -> dict:
    secret = vault.secret(row["name"])
    return {"name": share_name, "kind": row["kind"], "url": row.get("url") or "", "username": row.get("username") or "",
            "secret": secret}


def content_sha(c: dict) -> str:
    return hashlib.sha256(json.dumps(c, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _entry_refusal(row: dict | None, name: str) -> str | None:
    if not row:
        return WORDS["bad_entry"]
    if name.startswith("__"):
        return WORDS["internal"]
    if vault.is_shared(row) or row.get("readonly"):
        return WORDS["shared_in"]
    if row["kind"] == "code":
        return WORDS["code"]
    if row["kind"] in ("mailbox", "signin", "phone"):
        return WORDS["phone" if row["kind"] == "phone" else "mailbox"]
    if row["kind"] in vault.APP_KINDS:
        return WORDS["connection"]
    if row["kind"] not in KINDS:
        return WORDS["bad_entry"]
    if not row.get("secret"):
        return WORDS["no_secret"]
    return None



def share(request: Any, body: dict) -> dict:
    _member_only(request)
    if not hub_store.key():
        raise HTTPException(409, {"errors": [WORDS["no_key"]], "code": "no_key"})
    if not hub_store.has("group_credentials"):
        raise HTTPException(503, {"errors": [WORDS["hub_old"]], "code": "hub_old"})
    name = str(body.get("name") or "").strip()
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,)) if name else None
    errs = [w] if (w := _entry_refusal(row, name)) else []
    gid = str(body.get("group_id") or "")
    gs = groups(force=True)
    if gs is None and not errs:
        raise HTTPException(503, {"errors": [WORDS["groups_down"]], "code": "hub_down"})
    g = next((x for x in gs or [] if x["id"] == gid), None)
    if gs is None:
        errs.append(WORDS["groups_down"])
    elif not g:
        errs.append(WORDS["bad_group"])
    elif g["open"]:
        errs.append(WORDS["open_refused"].format(group=g["name"]))
    elif not g["shareable"]:
        errs.append(WORDS["publish_refused"].format(group=g["name"]))
    share_name = " ".join(str(body.get("share_name") or "").split()) or (share_name_of(name) if row else "")
    if not _NAME.fullmatch(share_name):
        errs.append(WORDS["bad_name"])
    if row and g and db.q1("SELECT 1 FROM group_vault_out WHERE local_entry=? AND group_id=?", (name, gid)):
        errs.append(WORDS["already"].format(entry=name, group=g["name"]))
    if errs:
        raise HTTPException(422, {"errors": errs})
    try:
        keys(create=True)
    except KeyFileError:
        raise HTTPException(503, {"errors": [WORDS["key_file"]], "code": "key_file"}) from None
    try:
        data = _hub("POST", "/v1/group-credentials", json={"group_id": gid, "name": share_name, "kind": row["kind"],
                                                           "url": row.get("url") or "", "notes": "",
                                                           "install_id": install_id()}, timeout=30)
    except (hub_store.HubError, hub_store.HubDown) as e:
        raise _refusal(e) from None
    cred = data.get("credential") if isinstance(data.get("credential"), dict) else data
    cid = cred.get("id") if isinstance(cred.get("id"), str) and _CID.fullmatch(cred["id"]) else None
    version = cred.get("version") if isinstance(cred.get("version"), int) and cred["version"] >= 1 else 1
    c = _confirm_of(data)
    now = time.time()
    sha = content_sha(_content(row, share_name))
    key = cid or (c or {}).get("id")
    if not key:
        raise HTTPException(502, {"errors": [HUB_WORDS["_other"].format(code="no_id")], "code": "no_id"})
    db.x("INSERT OR REPLACE INTO group_vault_out(credential_id, local_entry, group_id, version, plaintext_sha, "
         "created_at, share_name, group_name, status, confirm_id, confirm_url, confirm_expires_at, updated_at) "
         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (key, name, gid, version, sha, now, share_name, g["name"], "confirm" if c else "active",
          (c or {}).get("id"), (c or {}).get("url"), (c or {}).get("expires_at"), now))
    events.emit("user", WORDS["event_shared"].format(entry=name, group=g["name"]))
    if not c:
        wake()
    confirm = {"url": c["url"], "label": WORDS["open_confirm"], "tip": WORDS["confirm_tip"]} if c and c["url"] else None
    said = WORDS["shared_confirm"] if c else WORDS["shared_said"].format(group=g["name"])
    return {"ok": True, "said": said, "confirm": confirm, **view(request)}


def unshare(request: Any, credential_id: str) -> dict:
    """DELETE /api/group-vault/shares/{id}: the hub revokes it and deletes every copy; the words say that whoever had it may have seen it."""
    _member_only(request)
    if not (_CID.fullmatch(credential_id or "") or _CNF.fullmatch(credential_id or "")):
        raise HTTPException(404, {"errors": [WORDS["bad_share"]], "code": "unknown_credential"})
    if not hub_store.key():
        raise HTTPException(409, {"errors": [WORDS["no_key"]], "code": "no_key"})
    row = db.q1("SELECT * FROM group_vault_out WHERE credential_id=?", (credential_id,))
    if _CID.fullmatch(credential_id):
        try:
            _hub("DELETE", f"/v1/group-credentials/{quote(credential_id, safe='')}", timeout=20)
        except hub_store.HubError as e:
            if e.status not in (404, 410) or not row:
                raise _refusal(e) from None
        except hub_store.HubDown as e:
            raise _refusal(e) from None
    elif not row:
        raise HTTPException(404, {"errors": [WORDS["bad_share"]], "code": "unknown_credential"})
    cnf = (row or {}).get("confirm_id") or (credential_id if _CNF.fullmatch(credential_id) else None)
    if row and row["status"] == "confirm" and cnf:
        try:
            _hub("POST", f"/v1/confirm/{quote(cnf, safe='')}/cancel", json={}, timeout=10)
        except (hub_store.HubError, hub_store.HubDown):
            pass
    if row:
        db.x("DELETE FROM group_vault_out WHERE credential_id=?", (credential_id,))
        events.emit("user", WORDS["event_unshared"].format(entry=row["local_entry"], group=row["group_name"] or
                                                           row["group_id"]))
    return {"ok": True, "said": WORDS["unshared_said"], **view(request)}


def accept_key(request: Any, body: dict) -> dict:
    """POST /api/group-vault/keys/accept {account_id, install_id}: the member trusts a CHANGED key."""
    _member_only(request)
    try:
        aid = int(body.get("account_id"))
    except (TypeError, ValueError):
        aid = -1
    iid = str(body.get("install_id") or "")
    row = db.q1("SELECT * FROM group_vault_pins WHERE account_id=? AND install_id=?", (aid, iid))
    if not row or not row.get("pending_ed25519"):
        raise HTTPException(404, {"errors": [WORDS["bad_key"]], "code": "no_change"})
    db.x("UPDATE group_vault_pins SET fingerprint=?, x25519_public=?, ed25519_public=?, accepted_at=?, "
         "pending_fingerprint=NULL, pending_x25519=NULL, pending_ed25519=NULL, pending_seen=NULL "
         "WHERE account_id=? AND install_id=?",
         (row["pending_fingerprint"], row["pending_x25519"] or "", row["pending_ed25519"], time.time(), aid, iid))
    from . import member_asks
    member_asks._guard("a key", member_asks.vault_key, aid)
    events.emit("user", f"the member accepted @{row['username'] or aid}'s new Business Builder key for group passwords")
    wake()
    return {"ok": True, "said": WORDS["accepted_said"], **view(request)}


def member_register(request: Any) -> dict:
    """POST /api/group-vault/register: the gateway, else the hub's confirmation (its page opens in a new tab)."""
    _member_only(request)
    if not available():
        raise HTTPException(409 if not hub_store.key() else 503,
                            {"errors": [WORDS["no_key"] if not hub_store.key() else WORDS["hub_old"]]})
    try:
        reg = register(member=True)
    except KeyFileError:
        raise HTTPException(503, {"errors": [WORDS["key_file"]], "code": "key_file"}) from None
    except (hub_store.HubError, hub_store.HubDown) as e:
        raise _refusal(e) from None
    pending = reg.get("state") == "pending"
    confirm = {"url": reg["confirm_url"], "label": WORDS["open_confirm"], "tip": WORDS["confirm_tip"]} \
        if pending and reg.get("confirm_url") else None
    return {"ok": True, "said": WORDS["register_confirm_said"] if pending else WORDS["registered_said"],
            "confirm": confirm, **view(request)}



def pin(account_id: int, install: str, *, x25519: bytes | None, ed25519: bytes, username: str = "") -> str:
    row = db.q1("SELECT * FROM group_vault_pins WHERE account_id=? AND install_id=?", (account_id, install))
    xb, eb = b64(x25519) if x25519 else "", b64(ed25519)
    fp = fingerprint(x25519 or b"", ed25519)
    now = time.time()
    if not row:
        db.x("INSERT OR IGNORE INTO group_vault_pins(account_id, install_id, fingerprint, first_seen, accepted_at, "
             "username, x25519_public, ed25519_public) VALUES (?,?,?,?,?,?,?,?)",
             (account_id, install, fp, now, now, username or "", xb, eb))
        return "new"
    same_ed = row["ed25519_public"] == eb
    same_x = not xb or not row["x25519_public"] or row["x25519_public"] == xb
    if same_ed and same_x:
        fields = {"username": username or row["username"]}
        if xb and not row["x25519_public"]:
            fields.update(x25519_public=xb, fingerprint=fp)
        if row.get("pending_ed25519"):
            fields.update(pending_fingerprint=None, pending_x25519=None, pending_ed25519=None, pending_seen=None)
        sets = ", ".join(f"{k}=?" for k in fields)
        db.x(f"UPDATE group_vault_pins SET {sets} WHERE account_id=? AND install_id=?",
             [*fields.values(), account_id, install])
        return "ok"
    if row.get("pending_ed25519") != eb or (xb and (row.get("pending_x25519") or "") != xb):
        db.x("UPDATE group_vault_pins SET pending_fingerprint=?, pending_x25519=?, pending_ed25519=?, pending_seen=?, "
             "username=? WHERE account_id=? AND install_id=?",
             (fp, xb or row["x25519_public"] or "", eb, now, username or row["username"], account_id, install))
        from . import member_asks
        db.notify(None, "warn", WORDS["notify_key"].format(user=username or row["username"] or account_id),
                  task_id=member_asks._guard("a key", member_asks.vault_key, account_id))
    return "changed"



_pass_lock = threading.Lock()
_bg: dict[str, Any] = {"thread": None, "last": 0.0, "last_result": None}


LISTS = ("shared_by_me", "shared_with_me", "revoked", "to_seal")


def fetch() -> dict:
    d = _hub("GET", "/v1/group-credentials", params={"install_id": install_id()}, timeout=20)
    out: dict[str, Any] = {k: [x for x in d[k] if isinstance(x, (dict, str))] if isinstance(d.get(k), list) else []
                           for k in LISTS}
    out["complete"] = all(isinstance(d.get(k), list) for k in LISTS)
    return out


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _settle_outbox(data: dict, now: float) -> dict:
    """Confirmations followed, shares gone at the hub forgotten, local edits bumped, deleted entries unshared."""
    mine = {c["id"]: c for c in data["shared_by_me"] if isinstance(c, dict) and isinstance(c.get("id"), str)}
    by_confirm = {c["confirm_id"]: c for c in mine.values() if isinstance(c.get("confirm_id"), str)
                  and _CNF.fullmatch(c["confirm_id"]) and _CID.fullmatch(c["id"])}
    revoked = {x for x in data["revoked"] if isinstance(x, str)}
    out = {"activated": 0, "dropped": 0, "bumped": 0, "unshared": 0}
    for row in db.q("SELECT * FROM group_vault_out ORDER BY created_at"):
        cid = row["credential_id"]
        cred = mine.get(cid)
        if cred is None and row["status"] == "confirm" and _CNF.fullmatch(cid) and \
                (by_confirm.get(cid) or by_confirm.get(row["confirm_id"] or "")):
            real = by_confirm.get(cid) or by_confirm[row["confirm_id"]]
            if real.get("group_id") == row["group_id"] and \
                    not db.q1("SELECT 1 FROM group_vault_out WHERE credential_id=?", (real["id"],)):
                db.x("UPDATE group_vault_out SET credential_id=?, version=?, updated_at=? WHERE credential_id=?",
                     (real["id"], _int(real.get("version")) or row["version"], now, cid))
                row = db.q1("SELECT * FROM group_vault_out WHERE credential_id=?", (real["id"],))
                cid, cred = real["id"], real
        if row["status"] == "confirm":
            if cred and cred.get("status") == "active":
                db.x("UPDATE group_vault_out SET status='active', version=?, updated_at=? WHERE credential_id=?",
                     (_int(cred.get("version")) or row["version"], now, cid))
                out["activated"] += 1
                continue
            if cred and cred.get("status") == "confirm":
                continue
            outcome, res = confirm_state(row["confirm_id"]) if row["confirm_id"] else ("", {})
            if outcome == "applied":
                c2 = res.get("credential") if isinstance(res.get("credential"), dict) else res
                real = c2.get("id") if isinstance(c2.get("id"), str) and _CID.fullmatch(c2["id"]) else None
                real = real or (cid if _CID.fullmatch(cid) else None)
                if real:
                    ver = _int(c2.get("version")) or row["version"]
                    with db._write_lock:
                        db.x("DELETE FROM group_vault_out WHERE credential_id=?", (cid,))
                        db.x("INSERT OR REPLACE INTO group_vault_out(credential_id, local_entry, group_id, version, "
                             "plaintext_sha, created_at, share_name, group_name, status, updated_at) VALUES "
                             "(?,?,?,?,?,?,?,?,'active',?)", (real, row["local_entry"], row["group_id"], ver,
                                                             row["plaintext_sha"], row["created_at"],
                                                             row["share_name"], row["group_name"], now))
                    out["activated"] += 1
                    continue
            if outcome in ("refused", "expired", "cancelled") or \
                    (not outcome and (row["confirm_expires_at"] or now + 1) < now - 3600 and not cred):
                db.x("DELETE FROM group_vault_out WHERE credential_id=?", (cid,))
                out["dropped"] += 1
            continue
        if cid in revoked or (cred is None and data.get("complete")) or (cred or {}).get("status") == "revoked":
            db.x("DELETE FROM group_vault_out WHERE credential_id=?", (cid,))
            out["dropped"] += 1
            continue
        if cred is None:
            continue
        entry = db.q1("SELECT * FROM vault WHERE name=?", (row["local_entry"],))
        why = _entry_refusal(entry, row["local_entry"])
        if why in (WORDS["bad_entry"], WORDS["shared_in"], WORDS["code"], WORDS["mailbox"], WORDS["phone"], WORDS["connection"]):
            try:
                _hub("DELETE", f"/v1/group-credentials/{quote(cid, safe='')}", timeout=20)
            except hub_store.HubError as e:
                if e.status not in (404, 410):
                    continue
            except hub_store.HubDown:
                continue
            db.x("DELETE FROM group_vault_out WHERE credential_id=?", (cid,))
            events.emit("user", WORDS["event_gone"].format(entry=row["local_entry"], group=row["group_name"]))
            out["unshared"] += 1
            continue
        hub_v = _int(cred.get("version")) or row["version"]
        if hub_v > row["version"]:
            db.x("UPDATE group_vault_out SET version=? WHERE credential_id=?", (hub_v, cid))
        if why:
            continue
        sha = content_sha(_content(entry, row["share_name"] or share_name_of(row["local_entry"])))
        if sha != row["plaintext_sha"] and cred.get("status") == "active":
            try:
                d = _hub("PATCH", f"/v1/group-credentials/{quote(cid, safe='')}", json={"bump_version": True},
                         timeout=20)
            except (hub_store.HubError, hub_store.HubDown):
                continue
            c2 = d.get("credential") if isinstance(d.get("credential"), dict) else d
            ver = _int(c2.get("version")) or max(hub_v, row["version"]) + 1
            db.x("UPDATE group_vault_out SET version=?, plaintext_sha=?, updated_at=? WHERE credential_id=?",
                 (ver, sha, now, cid))
            out["bumped"] += 1
    return out


def _seal_pass(data: dict, k: Keys, install: str, me: dict) -> dict:
    mine = {c["id"]: c for c in data["shared_by_me"] if isinstance(c, dict) and isinstance(c.get("id"), str)}
    by_cred: dict[str, list[dict]] = {}
    for it in data["to_seal"]:
        if isinstance(it, dict) and isinstance(it.get("credential_id"), str):
            by_cred.setdefault(it["credential_id"], []).append(it)
    out = {"sealed": 0, "skipped": 0, "not_ours": 0, "held": 0}
    for cid, items in by_cred.items():
        row = db.q1("SELECT * FROM group_vault_out WHERE credential_id=? AND status='active'", (cid,))
        if not row:
            out["not_ours"] += len(items)
            continue
        cred = mine.get(cid)
        if not cred or cred.get("group_id") != row["group_id"] or cred.get("status") != "active":
            out["skipped"] += len(items)
            continue
        entry = db.q1("SELECT * FROM vault WHERE name=?", (row["local_entry"],))
        if _entry_refusal(entry, row["local_entry"]):
            out["skipped"] += len(items)
            continue
        version = row["version"]
        todo = []
        for it in items:
            rx, red = unb64(it.get("x25519_public"), 32), unb64(it.get("ed25519_public"), 32)
            rinst, racct = it.get("recipient_install"), _int(it.get("recipient_account"))
            if _int(it.get("version")) != version or it.get("bound_via") not in ("container", "web") or not rx \
                    or not red or not isinstance(rinst, str) or not _INSTALL.fullmatch(rinst) or racct is None \
                    or (racct == me["id"] and rinst == install):
                out["skipped"] += 1
                continue
            if not usable_x25519(rx):
                out["skipped"] += 1
                out.setdefault("bad_keys", []).append(f"{racct}:{rinst}"[:120])
                continue
            user = str(it.get("recipient") or "").lstrip("@")
            if pin(racct, rinst, x25519=rx, ed25519=red, username=user if _USERNAME.fullmatch(user) else "") \
                    == "changed":
                out["held"] += 1
                continue
            todo.append((rinst, rx))
        if not todo:
            continue
        got = vault.get(row["local_entry"], action="group_share")
        secret = vault.secret(row["local_entry"]) if entry["kind"] == "totp" else (got or {}).get("secret", "")
        pt = {"credential_id": cid, "version": version, "group_id": row["group_id"], "owner_account": me["id"],
              "owner_install": install, "name": row["share_name"] or share_name_of(row["local_entry"]),
              "kind": entry["kind"], "url": entry.get("url") or "", "username": entry.get("username") or "",
              "secret": secret}
        copies = []
        for rinst, rx in todo:
            try:
                s = seal(pt, signer=k.ed, recipient_x25519=rx, credential_id=cid, version=version,
                         recipient_install=rinst)
            except ValueError:
                out["skipped"] += 1
                continue
            if len(s) > SEALED_MAX:
                out["skipped"] += 1
                continue
            copies.append({"recipient_install": rinst, "sealed": s})
        for i in range(0, len(copies), COPIES_PER_PUT):
            part = copies[i:i + COPIES_PER_PUT]
            try:
                _hub("PUT", f"/v1/group-credentials/{quote(cid, safe='')}/copies",
                     json={"version": version, "copies": part}, timeout=30)
                out["sealed"] += len(part)
            except (hub_store.HubError, hub_store.HubDown):
                out["skipped"] += len(part)
        db.x("UPDATE group_vault_out SET sealed_at=? WHERE credential_id=?", (time.time(), cid))
    return out


def local_name_for(group_name: str, gid: str, name: str, cid: str) -> str:
    """`<group short>.<name>` (slugged) — with a suffix while another entry has it."""
    base = f"{_slug(group_name, 24) or gid[4:].lower()[:12]}.{_slug(name, 64) or cid}"
    cand, i = base, 2
    while True:
        r = db.q1("SELECT origin FROM vault WHERE name=?", (cand,))
        if not r or (vault.is_shared(r) and r["origin"].split(":")[2:3] == [cid]):
            return cand
        cand, i = f"{base}-{i}", i + 1


def _text(pt: dict, field: str, n: int = 8000) -> str:
    v = pt.get(field)
    return v[:n] if isinstance(v, str) else ""


def _in_row(cid: str) -> dict | None:
    return db.q1("SELECT * FROM group_vault_in WHERE credential_id=?", (cid,))


def _put_in(cid: str, **fields) -> None:
    cur = _in_row(cid)
    fields["updated_at"] = time.time()
    if cur:
        sets = ", ".join(f"{k}=?" for k in fields)
        db.x(f"UPDATE group_vault_in SET {sets} WHERE credential_id=?", [*fields.values(), cid])
    else:
        fields.setdefault("state", "pending")
        fields.setdefault("group_id", "")
        db.insert("group_vault_in", {"credential_id": cid, **fields})


def _open_pass(data: dict, k: Keys, install: str, registered: bool = True) -> dict:
    out = {"opened": 0, "pending": 0, "problems": 0, "removed": 0}
    seen: set[str] = set()
    for it in data["shared_with_me"]:
        if not isinstance(it, dict):
            continue
        cid, gid = it.get("id"), it.get("group_id")
        if not isinstance(cid, str) or not _CID.fullmatch(cid) or not isinstance(gid, str) or not _GID.fullmatch(gid):
            continue
        seen.add(cid)
        version = _int(it.get("version")) or 0
        owner = str(it.get("owner") or "").lstrip("@")
        owner = owner if _USERNAME.fullmatch(owner) else ""
        gname = " ".join(str(it.get("group") or "").split())[:80] or gid
        oinst = it.get("owner_install") if isinstance(it.get("owner_install"), str) and \
            _INSTALL.fullmatch(it["owner_install"]) else ""
        cur = _in_row(cid)
        base = {"group_id": gid, "group_name": gname, "owner_username": owner, "hub_version": version}
        sealed = it.get("sealed")
        if not isinstance(sealed, str) or not sealed:
            if not cur or cur["state"] != "open":
                hub_name = it.get("name") if isinstance(it.get("name"), str) and _NAME.fullmatch(it["name"]) else ""
                _put_in(cid, **base, state="pending", owner_install=oinst, name=(cur or {}).get("name") or hub_name,
                        local_name=(cur or {}).get("local_name") or (local_name_for(gname, gid, hub_name, cid)
                                                                     if hub_name else ""))
                out["pending"] += 1
                if not cur and not registered:
                    db.notify(None, "info", WORDS["notify_register"].format(owner=owner or "a member", group=gname))
            else:
                _put_in(cid, **base)
            continue
        if cur and cur["state"] == "open" and cur["version"] == version and \
                db.q1("SELECT 1 FROM vault WHERE name=? AND origin=?", (cur["local_name"], f"group:{gid}:{cid}:{version}")):
            _put_in(cid, **base)
            continue
        oed = unb64(it.get("owner_ed25519"), 32)
        if not oed or not oinst:
            _put_in(cid, **base, state="problem", problem="format")
            out["problems"] += 1
            continue
        try:
            pt = open_sealed(sealed, recipient=k.x, owner_ed25519=oed, credential_id=cid, version=version,
                             recipient_install=install)
        except Unsealable as e:
            _put_in(cid, **base, state="problem", problem=e.reason)
            out["problems"] += 1
            continue
        oacct = _int(pt.get("owner_account"))
        hub_oacct = _int(it.get("owner_account"))
        if pt.get("group_id") != gid or pt.get("owner_install") != oinst or oacct is None or \
                (hub_oacct is not None and hub_oacct != oacct):
            _put_in(cid, **base, state="problem", problem="plaintext")
            out["problems"] += 1
            continue
        if cur and cur["owner_install"] and cur["state"] == "open" and cur["owner_install"] != oinst:
            _put_in(cid, **base, state="problem", problem="owner")
            out["problems"] += 1
            continue
        if pin(oacct, oinst, x25519=unb64(it.get("owner_x25519"), 32), ed25519=oed, username=owner) == "changed":
            _put_in(cid, **base, state="key_changed", owner_account=oacct, owner_install=oinst)
            out["problems"] += 1
            continue
        name, kind = pt.get("name"), pt.get("kind")
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            _put_in(cid, **base, state="problem", problem="plaintext")
            out["problems"] += 1
            continue
        if kind not in KINDS:
            _put_in(cid, **base, state="problem", problem="kind")
            out["problems"] += 1
            continue
        mine = db.q1("SELECT name FROM vault WHERE origin LIKE ?", (f"group:%:{cid}:%",))
        local = mine["name"] if mine else local_name_for(gname, gid, name, cid)
        try:
            vault.put_shared(local, kind=kind, username=_text(pt, "username"), secret=_text(pt, "secret"),
                             url=_text(pt, "url"),
                             notes=f"Shared with you by @{owner or 'a member'} via {gname} (read-only).",
                             origin=f"group:{gid}:{cid}:{version}", shared_by=owner, group_name=gname)
        except ValueError:
            _put_in(cid, **base, state="problem", problem="name")
            out["problems"] += 1
            continue
        first = not cur or cur["state"] != "open"
        _put_in(cid, **base, state="open", problem="", owner_account=oacct, owner_install=oinst, name=name,
                kind=kind, version=version, local_name=local, opened_at=time.time())
        out["opened"] += 1
        if first:
            events.emit("user", WORDS["event_in"].format(owner=owner or "a member", local=local, group=gname))
            db.notify(None, "info", WORDS["notify_in"].format(owner=owner or "a member", local=local, group=gname))
        try:
            _hub("POST", f"/v1/group-credentials/{quote(cid, safe='')}/fetched",
                 json={"version": version, "install_id": install}, timeout=10)
        except (hub_store.HubError, hub_store.HubDown):
            pass
    revoked = {x for x in data["revoked"] if isinstance(x, str)}
    for r in db.q("SELECT name, origin, group_name FROM vault WHERE origin LIKE 'group:%'"):
        parts = r["origin"].split(":")
        cid = parts[2] if len(parts) >= 4 else ""
        if cid in revoked or (cid not in seen and data.get("complete")):
            vault.delete_shared(r["name"])
            events.emit("user", WORDS["event_out"].format(local=r["name"], group=r["group_name"] or "a group"))
            out["removed"] += 1
    for r in db.q("SELECT credential_id FROM group_vault_in"):
        if r["credential_id"] in revoked or (r["credential_id"] not in seen and data.get("complete")):
            db.x("DELETE FROM group_vault_in WHERE credential_id=?", (r["credential_id"],))
    if out["opened"] or out["removed"]:
        events.state(None, "vault")
        from . import autopay
        autopay.vault_changed()
        from . import signin
        signin.vault_changed()
    return out


def run_pass(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    if not hub_store.key():
        return {"ran": False, "why": "no key"}
    if not hub_store.has("group_credentials"):
        return {"ran": False, "why": "hub"}
    with _pass_lock:
        try:
            k = keys(create=True)
        except KeyFileError:
            return {"ran": False, "why": "key file"}
        out: dict[str, Any] = {"ran": True}
        try:
            out["registration"] = _registration_pass(now).get("state")
        except (hub_store.HubError, hub_store.HubDown):
            out["registration"] = registration().get("state")
        try:
            data = fetch()
        except (hub_store.HubError, hub_store.HubDown) as e:
            return {**out, "ran": False, "why": f"hub: {type(e).__name__}"}
        install = install_id()
        out["outbox"] = _settle_outbox(data, now)
        if out["outbox"]["bumped"] or out["outbox"]["activated"] or out["outbox"]["unshared"]:
            try:
                data = fetch()
            except (hub_store.HubError, hub_store.HubDown):
                pass
        me = _owner()
        try:
            out["seal"] = _seal_pass(data, k, install, me) if me and me.get("id") is not None else {"why": "owner"}
        except Exception as e:
            out["seal"] = {"why": f"{type(e).__name__}: {str(e)[:200]}"}
            events.emit("error", f"group vault: sealing failed: {type(e).__name__}: {str(e)[:300]}")
        out["open"] = _open_pass(data, k, install, out.get("registration") in ("container", "web"))
        _bg["last_result"] = {"at": now, **out}
        return out


def wake() -> None:
    """The next tick runs a pass (a share was just made, a key accepted)."""
    _bg["last"] = 0.0


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"group vault pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: a pass in a background thread at most every PASS_S (sooner after a share) — never in the supervisor's thread (the hub may be slow)."""
    if not _enabled():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["last"] < PASS_S:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="group-vault-pass")
    _bg["thread"].start()



def pending_words(name: str) -> str | None:
    name = str(name or "").strip()
    if not name:
        return None
    try:
        r = db.q1("SELECT * FROM group_vault_in WHERE local_name=? AND state!='open'", (name,))
    except Exception:
        return None
    return _robot_words(r, name) if r else None


def _robot_words(r: dict, name: str) -> str:
    args = {"name": name, "owner": r["owner_username"] or "a member", "group": f"“{r['group_name'] or r['group_id']}”"}
    if r["state"] == "key_changed":
        return WORDS["robot_key"].format(**args)
    if r["state"] == "problem":
        return WORDS["robot_problem"].format(**args, why=WORDS["problem"].get(r["problem"], r["problem"] or "?"))
    return WORDS["robot_pending"].format(**args)


def robot_pending(listed: set[str] | frozenset[str] = frozenset()) -> list[dict]:
    try:
        rows = db.q("SELECT * FROM group_vault_in WHERE state!='open' AND local_name!='' "
                    "ORDER BY group_name, local_name")
    except Exception:
        return []
    out = []
    for r in rows:
        name = r["local_name"]
        if name in listed:
            continue
        out.append({"name": name, "kind": r["kind"] or "", "username": "", "url": "",
                    "notes": _robot_words(r, name), "has_secret": False, "pending": True, "state": r["state"],
                    "shared_by": f"@{r['owner_username']}" if r["owner_username"] else "",
                    "group": r["group_name"] or r["group_id"]})
    return out



UI_KEYS = ("title", "intro", "fingerprint_label", "fingerprint_tip", "settings_title", "settings_link",
           "settings_link_tip", "register", "register_tip", "open_confirm",
           "confirm_tip", "sync", "sync_tip", "share", "share_tip", "share_title", "share_group", "share_name",
           "share_name_hint", "share_warning", "share_go", "share_cancel", "share_none", "out_head", "out_none",
           "unshare", "unshare_tip", "unshare_title", "unshare_text", "in_head", "keys_head", "keys_intro", "accept",
           "accept_tip", "badge", "badge_tip")


def _out_view(data: dict | None) -> list[dict]:
    mine = {c["id"]: c for c in (data or {}).get("shared_by_me", []) if isinstance(c, dict)
            and isinstance(c.get("id"), str)}
    rows = {r["credential_id"]: r for r in db.q("SELECT * FROM group_vault_out ORDER BY created_at")}
    out = []
    for cid in list(rows) + [c for c in mine if c not in rows]:
        r, c = rows.get(cid), mine.get(cid) or {}
        st = c.get("status") if c.get("status") in WORDS["status"] else (r["status"] if r else "active")
        name = (r or {}).get("share_name") or (c.get("name") if isinstance(c.get("name"), str) else "") or cid
        group = (r or {}).get("group_name") or " ".join(str(c.get("group") or "").split())[:80] or \
            (r or c).get("group_id") or ""
        parts = [WORDS["status"][st]]
        recips, sealed_for = c.get("recipients"), c.get("sealed_for")
        if isinstance(recips, list) and st == "active":
            names = [("@" + str(x.get("username") if isinstance(x, dict) else x).lstrip("@")) for x in recips
                     if (isinstance(x, (str, dict)))]
            done = len(sealed_for) if isinstance(sealed_for, list) else _int(sealed_for)
            if done is not None:
                parts.append(WORDS["received"].format(n=done, m=len(recips)))
            waiting = [n for x, n in zip(recips, names) if isinstance(x, dict) and x.get("pending")]
            if waiting:
                parts.append(WORDS["waiting_for"].format(names=", ".join(waiting[:10])))
        if not r:
            other = isinstance(c.get("owner_install"), str) and c["owner_install"] != install_id()
            parts.append(WORDS["elsewhere"] if other else WORDS["unlinked"])
        out.append({"id": cid, "entry": (r or {}).get("local_entry"), "group": group, "name": name,
                    "line": WORDS["out_line"].format(entry=(r or {}).get("local_entry") or "—", group=f"“{group}”",
                                                     name=name), "status": st, "state": " · ".join(parts),
                    "confirm": {"url": r["confirm_url"], "label": WORDS["open_confirm"], "tip": WORDS["confirm_tip"]}
                    if r and r["status"] == "confirm" and r.get("confirm_url") else None,
                    "unshare": {"label": WORDS["unshare"], "tip": WORDS["unshare_tip"],
                                "title": WORDS["unshare_title"].format(name=name), "text": WORDS["unshare_text"]}
                    if st != "revoked" else None})
    return out


def _in_view(registered: bool) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM group_vault_in ORDER BY group_name, name"):
        owner = r["owner_username"] or "a member"
        group = f"“{r['group_name'] or r['group_id']}”"
        st = r["state"] if r["state"] in WORDS["in_state"] else "pending"
        line = WORDS["in_state"][st].format(owner=owner, why=WORDS["problem"].get(r["problem"], r["problem"] or "?"))
        if st == "pending" and not registered:
            line += " — " + WORDS["not_registered"]
        out.append({"id": r["credential_id"], "local": r["local_name"] or r["name"] or r["credential_id"],
                    "line": WORDS["in_line"].format(local=r["local_name"] or r["name"] or "?", owner=owner,
                                                    group=group), "state": st, "state_line": line})
    return out


def _keys_view() -> tuple[list[dict], list[dict]]:
    trusted, changes = [], []
    for r in db.q("SELECT * FROM group_vault_pins ORDER BY username, install_id"):
        user = r["username"] or str(r["account_id"])
        trusted.append({"line": WORDS["key_line" if r["x25519_public"] else "key_line_signing"].format(
                            user=user, fp=r["fingerprint"]),
                        "account_id": r["account_id"], "install_id": r["install_id"]})
        if r.get("pending_ed25519"):
            changes.append({"account_id": r["account_id"], "install_id": r["install_id"], "user": user,
                            "line": WORDS["key_changed"].format(user=user, new=r["pending_fingerprint"],
                                                                old=r["fingerprint"]),
                            "accept": {"label": WORDS["accept"], "tip": WORDS["accept_tip"]}})
    return trusted, changes


def view(request: Any = None) -> dict:
    from . import app_access
    who = app_access.viewer(request)
    out: dict[str, Any] = {"words": {k: WORDS[k] for k in UI_KEYS}, "available": False, "line": None,
                           "guest": bool(who["guest"]), "me": None, "share": None, "out": [], "in": [],
                           "keys": [], "key_changes": [], "offered": False}
    if who["guest"]:
        out["line"] = WORDS["guest"].format(owner=who["owner_username"]) if who["owner_username"] \
            else WORDS["guest_unknown"]
        return out
    if not hub_store.key():
        out["line"] = WORDS["no_key"]
        return out
    out["in"] = _in_view(True)
    if not hub_store.has("group_credentials"):
        out["line"] = WORDS["hub_old"] if not out["in"] else None
        return out
    try:
        k = keys(create=True)
    except KeyFileError:
        out["line"] = WORDS["key_file"]
        return out
    reg = registration()
    st = reg.get("state") if reg.get("state") in WORDS["reg"] else "none"
    out["me"] = {"fingerprint": k.fingerprint, "state": st, "line": WORDS["reg"][st],
                 "register": {"label": WORDS["register"], "tip": WORDS["register_tip"]}
                 if st in ("none", "pending") else None,
                 "confirm": {"url": reg["confirm_url"], "label": WORDS["open_confirm"], "tip": WORDS["confirm_tip"]}
                 if st == "pending" and reg.get("confirm_url") else None,
                 "sync": {"label": WORDS["sync"], "tip": WORDS["sync_tip"]}}
    out["available"] = out["offered"] = True
    data = None
    try:
        data = fetch()
    except (hub_store.HubError, hub_store.HubDown) as e:
        out["line"] = hub_words(e)
    gs = groups()
    opts = group_options(gs)
    out["share"] = {"available": any(not o["disabled"] for o in opts), "options": opts,
                    "line": None if gs is not None else WORDS["groups_down"],
                    "none": WORDS["share_none"] if gs is not None and not any(not o["disabled"] for o in opts)
                    else None}
    out["out"] = _out_view(data)
    out["in"] = _in_view(st in ("container", "web"))
    out["keys"], out["key_changes"] = _keys_view()
    return out



@router.get("/api/group-vault")
def get_group_vault(request: Request):
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    return view(request)


@router.post("/api/group-vault/register")
def post_register(request: Request):
    return member_register(request)


@router.post("/api/group-vault/shares")
def post_share(request: Request, body: dict = Body(default={})):
    return share(request, body if isinstance(body, dict) else {})


@router.delete("/api/group-vault/shares/{credential_id}")
def delete_share(credential_id: str, request: Request):
    return unshare(request, credential_id)


@router.post("/api/group-vault/keys/accept")
def post_accept(request: Request, body: dict = Body(default={})):
    return accept_key(request, body if isinstance(body, dict) else {})


@router.post("/api/group-vault/sync")
def post_sync(request: Request):
    _member_only(request)
    r = run_pass()
    return {"ok": True, "said": WORDS["synced_said"] if r.get("ran") else WORDS["hub_down"], "pass": {
        k: v for k, v in r.items() if k in ("ran", "why")}, **view(request)}
