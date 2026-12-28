from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from . import caller, events, hub_store

router = APIRouter()

NOTE_MAX = 500
INVITES_MAX = 200
STATES = ("live", "accepted", "off")
_ID = re.compile(r"[0-9]{1,12}")
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
_USERNAME = re.compile(r"@?([A-Za-z0-9][A-Za-z0-9_.-]{0,39})")
_AT_NAME = re.compile(r"@[a-z0-9][a-z0-9_-]{2,23}")
_URL = re.compile(r"(?:https://[A-Za-z0-9.-]{1,253}|http://(?:127\.0\.0\.1|localhost))(?::\d{1,5})?"
                  r"(?:/[A-Za-z0-9._~-]{1,64}){0,4}/i/[A-Za-z0-9_-]{16,64}")

WORDS = {
    "pill": {0: "No invites left", 1: "1 invite left", "n": "{n} invites left"},
    "pill_tip": ("Invite a friend to their own Business Builder. Your invitation type determines whether they get "
                 "free-tier access or a limited trial. Click to make an invite or copy its link."),
    "wait": "Your invites arrive when your Business Builder starts.",
    "old_hub": "Business Builder invites show once HyperC's hub is updated.",
    "hub_down": "HyperC's hub can't be reached right now — try again in a few minutes.",
    "no_key": "Business Builder invites need a registered HyperC account — log in with your P34 key.",
    "agent": ("Inviting people to Business Builder is the member's — ask them (the “invites left” button at the top "
              "of the app)."),
    "guest": "Business Builder invites are @{owner}'s — ask them.",
    "guest_unknown": "Business Builder invites are this app's owner's — ask them.",
    "bad_email": "“{email}” is not an e-mail address or a @username.",
    "no_email": "Enter the e-mail address or @username to send it to.",
    "bad_note": f"The note is at most {NOTE_MAX} characters.",
    "bad_invite": "That invite is not there any more.",
    "made": "Invite made — copy its link and send it to whoever you invite.",
    "off_confirm": "Turn this invite off? Its link stops working; an invite nobody accepted comes back to you.",
    "off_cancel": "Keep it",
    "copy_failed": "Your browser did not allow copying — the link is selected: copy it yourself.",
    "close": "Close",
    "event_made": "a Business Builder invite was made by the member",
    "event_mailed": "a Business Builder invite was e-mailed by the member",
    "event_off": "a Business Builder invite was turned off by the member",
}

DIALOG = {
    "title": "Invite a friend to Business Builder",
    "type_label": "Invitation type",
    "help": "An invite gives one person Business Builder access. Its type determines whether access is free or a limited trial.",
    "wait": WORDS["wait"],
    "make": "Make an invite",
    "copy": "Copy link",
    "copied": "Link copied",
    "email": "Send by e-mail",
    "email_label": "Their e-mail address or @username",
    "note_label": "A note for them (optional)",
    "send": "Send",
    "revoke": "Turn off",
    "states": {"live": "Not used yet", "accepted": "Accepted by {who}", "off": "Turned off"},
    "someone": "someone",
    "mailed": "E-mailed to {email}.",
    "not_mailed": "Not e-mailed: {why}",
    "mail_failed": "the mail could not be sent — copy the link and send it yourself",
    "returned": "Turned off — the invite is yours to give again.",
    "off_done": "Turned off.",
}

HUB_WORDS = {
    "invites_off": "Business Builder invitations are not open yet.",
    "not_a_member": "Invitations are for Business Builder members.",
    "no_invites_left": "You have no invites left. Turn off an unused one to get it back.",
    "invalid": "HyperC refused it: the address or the note is not valid.",
    "unknown_invite": "That is not one of your Business Builder invitations.",
    "already_accepted": "This invitation was accepted — it stays with the person who took it.",
    "mail_limit": "That invite was e-mailed recently, or today's invitations are used up — try again later.",
    "_other": "HyperC's hub refused it ({code}).",
}
CODES = ("invites_off", "not_a_member", "no_invites_left", "invalid", "unknown_invite", "already_accepted",
         "mail_limit", "console_not_ready")



def left_words(n: int) -> str:
    """'No invites left' / '1 invite left' / 'N invites left' (the console's own counter words)."""
    w = WORDS["pill"]
    n = max(0, int(n))
    return w[n] if n in w else w["n"].format(n=n)


def hub_has_them() -> bool:
    f = hub_store.features(ask=False)
    if not f:
        return True
    v = f.get("builder_invites")
    if isinstance(v, str):
        return v.strip().lower() not in ("", "off", "0", "false", "no", "none")
    return bool(v)


def pill() -> dict | None:
    from . import tier
    bi = tier.view().get("builder_invites")
    if not bi or not bi.get("enabled") or not hub_has_them():
        return None
    n = int(bi.get("left") or 0)
    if n <= 0 and bi.get("waiting_for_workspace"):
        return None
    return {"left": n, "label": left_words(n), "tip": WORDS["pill_tip"], "state": "ok" if n > 0 else "none"}


def settings_line(bi: dict) -> str:
    """Settings' line about the invites (tier.settings_words) when the pill does not stand in for it."""
    return WORDS["wait"] if bi.get("waiting_for_workspace") and not bi.get("left") else left_words(bi.get("left") or 0)



def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def _line(v: Any, n: int = 600) -> str:
    return " ".join(v.split())[:n] if isinstance(v, str) else ""


def _day(v: Any) -> str | None:
    """The day of an ISO time the hub sent (YYYY-MM-DD), or None."""
    from datetime import datetime, timezone
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%d")


def dialog_words(sent: Any) -> dict:
    """The dialog's words: the hub's (`words`, the console's left/wait/help among them) over DIALOG — every value a plain bounded text (`states` a dict of them); anything else the hub sent is dropped."""
    out: dict[str, Any] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DIALOG.items()}
    if isinstance(sent, dict):
        for k, v in sent.items():
            if not isinstance(k, str) or len(k) > 40:
                continue
            if k == "states" and isinstance(v, dict):
                out["states"].update({s: _line(w, 200) for s, w in v.items() if s in STATES and _line(w, 200)})
            elif isinstance(v, str) and _line(v):
                out[k] = _line(v)
    for k in ("copy_failed", "close", "off_confirm", "off_cancel"):
        out[k] = WORDS[k]
    return out


def _fmt(template: str, **kv: str) -> str:
    """A hub template's `{name}` places filled — by replacement, never str.format (the template is the hub's text)."""
    out = str(template)
    for k, v in kv.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def invite_view(i: dict, W: dict) -> dict | None:
    iid = i.get("id")
    iid = str(iid) if isinstance(iid, (int, str)) and not isinstance(iid, bool) else ""
    if not _ID.fullmatch(iid):
        return None
    st = i.get("state") if i.get("state") in STATES else "off"
    url = _line(i.get("url"), 400)
    email = _line(i.get("email"), 254).lower()
    email = email if _EMAIL.fullmatch(email) else None
    to = i.get("to")
    m = _USERNAME.fullmatch(to.strip()) if isinstance(to, str) else None
    email = email or ("@" + m.group(1) if m else None)
    who = i.get("accepted_by")
    m = _USERNAME.fullmatch(who.strip()) if isinstance(who, str) else None
    who = "@" + m.group(1) if m else W.get("someone") or DIALOG["someone"]
    kind = i.get("type") if i.get("type") in ("free", "trial") else None
    days = _int(i.get("trial_days"))
    label = (f"{days}-day trial" if kind == "trial" and days and 1 <= days <= 365
             else "Free tier" if kind == "free" else None)
    parts = ([label] if label else []) + [_fmt(W["states"].get(st) or DIALOG["states"][st], who=who)]
    day = _day(i.get("accepted_at") if st == "accepted" else i.get("created_at"))
    if day:
        parts.append(day)
    mailed = _fmt(W.get("mailed") or DIALOG["mailed"], email=email) if email and _day(i.get("mailed_at")) else None
    return {"id": iid, "url": url if st == "live" and _URL.fullmatch(url) else None, "email": email,
            "note": _line(i.get("note"), NOTE_MAX) or None, "state": st, "live": st == "live",
            "line": " · ".join(parts), "mailed": mailed, "type": kind, "trial_days": days,
            "off": {"label": W.get("revoke") or DIALOG["revoke"], "confirm": WORDS["off_confirm"],
                    "cancel": WORDS["off_cancel"]} if st == "live" else None}


def _guest(request: Any) -> str | None:
    from . import app_access
    who = app_access.viewer(request)
    if not who["guest"]:
        return None
    return WORDS["guest"].format(owner=who["owner_username"]) if who["owner_username"] else WORDS["guest_unknown"]


def _too_old(e: Exception) -> bool:
    if isinstance(e, hub_store.HubError):
        return e.status == 405 or e.code == "console_not_ready"
    return bool(getattr(e, "missing", False))


def refusal_words(e: Exception) -> str:
    if _too_old(e):
        return WORDS["old_hub"]
    if isinstance(e, hub_store.HubError):
        if e.status == 401:
            return WORDS["no_key"]
        data = e.data if isinstance(e.data, dict) else {}
        d = data.get("detail") if isinstance(data.get("detail"), dict) else {}
        errs = [_line(x, 300) for x in d.get("errors") or [] if _line(x, 300)] if isinstance(d.get("errors"), list) \
            else []
        said = errs[0] if errs else _line(e.message, 400)
        if said and e.code in CODES:
            return said
        return HUB_WORDS.get(e.code) or HUB_WORDS["_other"].format(code=e.code or e.status)
    return WORDS["hub_down"]


def view(request: Any = None) -> dict:
    out: dict[str, Any] = {"available": False, "reason": None, "enabled": False, "left": 0, "granted": 0, "used": 0,
                           "waiting": False, "count": None, "words": dialog_words(None), "invites": []}
    if (g := _guest(request)) is not None:
        out["reason"] = g
        return out
    if not hub_store.key():
        out["reason"] = WORDS["no_key"]
        return out
    try:
        data = hub_store.json_of(hub_store.call("GET", "/v1/builder-invites", timeout=15))
    except (hub_store.HubDown, hub_store.HubError) as e:
        out["reason"] = refusal_words(e)
        out["old"] = _too_old(e)
        return out
    W = dialog_words(data.get("words"))
    left, granted, used = (max(0, _int(data.get(k)) or 0) for k in ("left", "granted", "used"))
    enabled = data.get("enabled") is True
    waiting = bool(data.get("waiting_for_workspace"))
    rows = data.get("invites") if isinstance(data.get("invites"), list) else []
    invites = [x for x in (invite_view(i, W) for i in rows[:INVITES_MAX] if isinstance(i, dict)) if x]
    from . import tier
    tier.absorb_invites({"enabled": enabled, "left": left, "granted": granted, "used": used,
                         "waiting_for_workspace": waiting})
    count = W.get("left") if isinstance(data.get("words"), dict) and data["words"].get("left") else left_words(left)
    choices = data.get("types") if isinstance(data.get("types"), list) else []
    types = [{"type": o["type"], "label": _line(o.get("label"), 120)}
             for o in choices if isinstance(o, dict) and o.get("type") in ("free", "trial")]
    out.update(types=types, default_type=data.get("default_type"), available=enabled, enabled=enabled, left=left, granted=granted, used=used, waiting=waiting,
               count=count, words=W, invites=invites,
               reason=None if enabled else W.get("help") or HUB_WORDS["invites_off"])
    return out



def _member_only(request: Any) -> None:
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    if (g := _guest(request)) is not None:
        raise HTTPException(403, g)
    if not hub_store.key():
        raise HTTPException(409, {"errors": [WORDS["no_key"]], "code": "no_key"})


def _address(v: Any, errs: list[str], *, required: bool) -> str | None:
    s = _line(v, 300).strip("<>").lower() if isinstance(v, str) else ""
    if not s:
        if required:
            errs.append(WORDS["no_email"])
        return None
    if s.startswith("@") and _AT_NAME.fullmatch(s):
        return s
    if not _EMAIL.fullmatch(s):
        errs.append(WORDS["bad_email"].format(email=s[:80]))
        return None
    return s


def _note(v: Any, errs: list[str]) -> str:
    from . import secretscan
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > NOTE_MAX:
        errs.append(WORDS["bad_note"])
        return ""
    if v.strip():
        w = secretscan.refusal(v, "the note", values=secretscan.own_values())
        if w:
            errs.append(w)
    return " ".join(v.split())


def _hub(method: str, path: str, **kw) -> dict:
    try:
        return hub_store.json_of(hub_store.call(method, path, timeout=30, **kw))
    except hub_store.HubError as e:
        if _too_old(e):
            raise HTTPException(503, {"errors": [WORDS["old_hub"]], "code": "hub_old"}) from None
        status = 409 if e.status == 401 else e.status if 400 <= e.status < 500 else 502
        raise HTTPException(status, {"errors": [refusal_words(e)], "code": e.code or str(e.status)}) from None
    except hub_store.HubDown as e:
        old = bool(getattr(e, "missing", False))
        raise HTTPException(503, {"errors": [WORDS["old_hub" if old else "hub_down"]],
                                  "code": "hub_old" if old else "hub_down"}) from None


def _mail_said(mail: Any, W: dict, email: str | None) -> str | None:
    if not isinstance(mail, dict):
        return None
    if mail.get("mailed") is True:
        return _fmt(W.get("mailed") or DIALOG["mailed"], email=email or "")
    why = _line(mail.get("why"), 300) or W.get("mail_failed") or DIALOG["mail_failed"]
    return _fmt(W.get("not_mailed") or DIALOG["not_mailed"], why=why)


def _refresh_counts(left: Any) -> None:
    """A write's answer carries the count: the pill follows before the next read (tier.absorb_invites)."""
    from . import tier
    n = _int(left)
    bi = tier.view().get("builder_invites")
    if n is not None and bi:
        tier.absorb_invites({**bi, "left": max(0, n)})


def create(request: Any, body: dict) -> dict:
    """POST /api/builder-invites {email?, note?}: the hub makes one invite (a single-use link) — and mails it when an address is given."""
    _member_only(request)
    errs: list[str] = []
    email = _address(body.get("email"), errs, required=False)
    note = _note(body.get("note"), errs)
    invite_type = body.get("invite_type")
    if invite_type is not None and invite_type not in ("free", "trial"):
        errs.append("Choose a free-tier invite or a trial invite.")
    if errs:
        raise HTTPException(422, {"errors": errs})
    payload: dict[str, Any] = {}
    if invite_type is not None:
        payload["invite_type"] = invite_type
    if email:
        payload["email"] = email
    if note:
        payload["note"] = note
    data = _hub("POST", "/v1/builder-invites", json=payload)
    _refresh_counts(data.get("left"))
    events.emit("user", WORDS["event_mailed" if email else "event_made"])
    v = view(request)
    made = invite_view(data["invite"], v["words"]) if isinstance(data.get("invite"), dict) else None
    said = _mail_said(data.get("mail"), v["words"], email) if email else None
    return {"ok": True, "said": said or WORDS["made"], "invite": made, **v}


def email(request: Any, invite_id: str, body: dict) -> dict:
    _member_only(request)
    if not _ID.fullmatch(invite_id or ""):
        raise HTTPException(404, {"errors": [WORDS["bad_invite"]], "code": "unknown_invite"})
    errs: list[str] = []
    to = _address(body.get("email"), errs, required=True)
    note = _note(body.get("note"), errs)
    if errs:
        raise HTTPException(422, {"errors": errs})
    data = _hub("POST", f"/v1/builder-invites/{quote(invite_id, safe='')}/email",
                json={"email": to, **({"note": note} if note else {})})
    events.emit("user", WORDS["event_mailed"])
    v = view(request)
    return {"ok": True, "said": _mail_said(data.get("mail"), v["words"], to) or WORDS["made"], **v}


def turn_off(request: Any, invite_id: str) -> dict:
    """DELETE /api/builder-invites/{id}: Turn off — its link stops working; an unused invite comes back to the count (the hub's words say which)."""
    _member_only(request)
    if not _ID.fullmatch(invite_id or ""):
        raise HTTPException(404, {"errors": [WORDS["bad_invite"]], "code": "unknown_invite"})
    data = _hub("DELETE", f"/v1/builder-invites/{quote(invite_id, safe='')}")
    _refresh_counts(data.get("left"))
    events.emit("user", WORDS["event_off"])
    v = view(request)
    W = v["words"]
    said = _line(data.get("message"), 300) or (W.get("returned") if data.get("returned") else W.get("off_done"))
    return {"ok": True, "said": said, "returned": bool(data.get("returned")), **v}



def register_agent_commands() -> None:
    """No robot commands: inviting people is the member's."""


@router.get("/api/builder-invites")
def get_invites(request: Request):
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    if (g := _guest(request)) is not None:
        raise HTTPException(403, g)
    return view(request)


@router.post("/api/builder-invites")
def post_invite(request: Request, body: dict = Body(default={})):
    return JSONResponse(create(request, body if isinstance(body, dict) else {}), status_code=201)


@router.post("/api/builder-invites/{invite_id}/email")
def post_invite_email(invite_id: str, request: Request, body: dict = Body(default={})):
    return email(request, invite_id, body if isinstance(body, dict) else {})


@router.delete("/api/builder-invites/{invite_id}")
def delete_invite(invite_id: str, request: Request):
    return turn_off(request, invite_id)

