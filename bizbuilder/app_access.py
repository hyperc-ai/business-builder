from __future__ import annotations

import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, hub_store

router = APIRouter()

VIEWER_HEADER = "x-hyperc-viewer"
OWNER_TTL_S = 600
OWNER_RETRY_S = 60
PASS_S = 600
OLD_HUB_HOLD_S = 6 * 3600
SNAPSHOT_MAX = 100
EMAILS_MAX = 20
NOTE_MAX = 500
_VIEWER = re.compile(r"(\d{1,12}):([A-Za-z0-9][A-Za-z0-9_.-]{0,39})?")
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
_AT_NAME = re.compile(r"@[a-z0-9][a-z0-9_-]{2,23}")
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
_APP_URL = re.compile(r"https://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?/s/[A-Za-z0-9_-]{16,128}/app/?")
_BIZ_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SHARE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
_INVITE_URL = re.compile(r"(?:https://[A-Za-z0-9.-]{1,253}|http://(?:127\.0\.0\.1|localhost))(?::\d{1,5})?"
                         r"(?:/[A-Za-z0-9._~-]{1,64}){0,4}/i/[A-Za-z0-9_-]{20,64}")
INVITE_DAYS = (1, 7, 30, 0)
INVITE_DAYS_DEFAULT = 30
INVITE_USES = (0, 1, 5, 25, 100)
INVITE_STATES = ("live", "used_up", "expired", "revoked", "gone")
INVITE_NAMES_MAX = 10
DOTS = ("running", "paused", "needs_user", "waiting_data", "budget", "escalated", "limited")
TAKE_BACK = ("create a new workspace link in the HyperC console (“Create token & prompt”), then “Delete” the old one "
             "there")

WORDS = {
    "guest_banner": "You are viewing @{owner}'s Business Builder",
    "guest_banner_unknown": "You are viewing another member's Business Builder",
    "button": "Share",
    "button_tip": "Share this app by e-mail or with an invite link — whoever you share it with gets full access",
    "title": "Share this Business Builder",
    "intro": "HyperC mails each person an invitation with the link to this app — a HyperC member named by "
             "@username gets it at their own address (you never see it) and in their HyperC notifications; they sign "
             "in to HyperC (or create a free account) to open it.",
    "emails_label": "E-mail addresses or @usernames",
    "emails_placeholder": "friend@example.com, @partner",
    "emails_hint": f"One or more e-mail addresses or HyperC @usernames, separated by commas or spaces — at most "
                   f"{EMAILS_MAX} at a time.",
    "note_label": "A note for them (optional)",
    "note_placeholder": "e.g. Have a look at the pallets desk — tell me what you think",
    "warning_title": "Full access",
    "warning": "Anyone you share this app with gets FULL access: your markets, robots, spending from your wallet, "
               f"Vault entries, settings. The only way to take access back is to {TAKE_BACK}.",
    "understood": "I understand: everyone I share it with gets full access to this app",
    "send": "Send",
    "send_tip": "Share the app with these addresses — HyperC mails each an invitation",
    "close": "Close",
    "console": "Open the HyperC console",
    "shares_title": "Shared with",
    "shares_none": "Not shared with anyone yet.",
    "sent": "sent {day}",
    "opened": "opened {day}",
    "not_opened": "not opened yet",
    "link_gone": "its link was deleted",
    "note_line": "Your note: {note}",
    "remove": "Remove record",
    "remove_tip": f"Remove this record — the link still opens the app for them; to take access back, {TAKE_BACK}",
    "remove_confirm": "Remove the record of {email}? The link still opens the app for them: to take access back, "
                      + TAKE_BACK + ".",
    "remove_cancel": "Keep it",
    "visitors_title": "Who opened your app",
    "visitors_none": "Nobody else has opened it yet.",
    "visitor": "@{username} · first {first} · last {last} · {hits} visit{s}",
    "visitor_shared": " · you shared it with them",
    "invite_title": "Invite link",
    "invite_intro": "Anyone who opens this link signs in to HyperC — or creates a free account — and gets full access "
                    "to this Business Builder, like the app's own link. Turn a link off to stop new people joining "
                    "through it. Whoever already opened the app has seen its address: to take access back, "
                    f"{TAKE_BACK}.",
    "invite_expires_label": "Expires",
    "invite_expires": {1: "in 1 day", 7: "in 7 days", 30: "in 30 days", 0: "never"},
    "invite_uses_label": "Usable by",
    "invite_uses": {0: "any number of people", 1: "1 person", 5: "5 people", 25: "25 people", 100: "100 people"},
    "invite_note_label": "A note for you — who it is for, to remember (optional)",
    "invite_note_placeholder": "e.g. Bob and the warehouse team",
    "invite_create": "Create invite link",
    "invite_create_tip": "Create a link that signs in whoever opens it and gives them full access to this app",
    "invite_tick_hint": "Tick “I understand” above first: everyone who opens an invite link gets full access too.",
    "invite_none": "No invite links yet.",
    "invite_link_label": "The invite link",
    "invite_copy": "Copy",
    "invite_copy_tip": "Copy the link, then send it to whoever you invite",
    "invite_copied": "Copied — send it to whoever you invite.",
    "invite_copy_failed": "Your browser did not allow copying — the link is selected: copy it yourself.",
    "invite_state": {"live": "live", "used_up": "used up", "expired": "expired", "revoked": "turned off",
                     "gone": "its workspace link was deleted"},
    "invite_created": "created {day}",
    "invite_expires_on": "expires {day}",
    "invite_expired_on": "expired {day}",
    "invite_never": "never expires",
    "invite_off_on": "turned off {day}",
    "invite_used": "used by {n}",
    "invite_used_of": "used by {n} (of {m})",
    "invite_joined": "Joined: {names}",
    "invite_joined_more": " and {n} more",
    "invite_off": "Turn off",
    "invite_off_tip": "Stop new people joining through this link — whoever already joined keeps access",
    "invite_off_confirm": "Turn this link off? Nobody new can join through it. Whoever already opened the app keeps "
                          f"access: to take it back, {TAKE_BACK}.",
    "invite_off_cancel": "Keep it",
    "shared_title": "Shared with you",
    "shared_toggle": "Show or hide the apps other members shared with you",
    "app_badge": "@{owner}'s app",
    "app_tip": "Open @{owner}'s Business Builder in a new tab",
    "badge_tip": "Open “{name}” in @{owner}'s Business Builder (a new tab) — {status}",
    "owner_head": "@{owner}",
    "status": {"running": "running", "paused": "paused", "needs_user": "waits for its owner",
               "waiting_data": "waits for data", "budget": "stopped: its budget", "escalated": "waits for HyperC",
               "limited": "at its daily limit", "archived": "archived"},
    "status_fit_allowance": "waits for its P34 fit allowance",
    "status_other": "{status}",
    "said_sent": "Shared with {n} address{es} — HyperC mails each new one an invitation.",
    "said_mailed": "Invitations mailed: {n}.",
    "said_none": "Nothing new was shared.",
    "said_removed": f"Record removed. The link still opens the app — to take access back, {TAKE_BACK}.",
    "refused_line": "{email}: {why}",
    "event_shared": "the app was shared with {n} address{es} by the member",
    "event_removed": "a record of who the app was shared with was removed by the member",
    "invite_said_made": "Invite link created — copy it and send it to whoever you invite.",
    "invite_said_off": "Invite link turned off: nobody new can join through it. Whoever already opened the app keeps "
                       f"access — to take it back, {TAKE_BACK}.",
    "event_invite_made": "an invite link to the app was created by the member",
    "event_invite_off": "an invite link to the app was turned off by the member",
    "agent": "Sharing this app is the member's — ask them (the Share button at the top of the app).",
    "guest": "Sharing this app is its owner's (@{owner}) — ask them.",
    "guest_unknown": "Sharing this app is its owner's — ask them.",
    "not_cloud": "Sharing works on a HyperC workspace: open the app through your workspace link.",
    "no_key": "Sharing needs a registered HyperC account — log in with your P34 key.",
    "hub_down": "HyperC's hub can't be reached right now — try again in a few minutes.",
    "hub_old": "Sharing isn't available from HyperC's hub yet — try again after its next update.",
    "bad_emails": "Enter one or more e-mail addresses or @usernames (e.g. friend@example.com, @partner).",
    "bad_email": "“{email}” is not an e-mail address or a @username.",
    "too_many": f"At most {EMAILS_MAX} addresses at a time.",
    "bad_note": f"The note is at most {NOTE_MAX} characters.",
    "tick": "Tick “I understand” first: everyone you share it with gets full access to this app.",
    "bad_share": "That record is not there any more.",
    "invite_old": "Invite links need HyperC's newer hub — try again after its next update.",
    "invite_tick": "Tick “I understand” first: everyone who opens an invite link gets full access to this app.",
    "invite_bad_days": "Choose how long the link works: 1, 7 or 30 days, or never.",
    "invite_bad_uses": "Choose how many people may join through it: 1, 5, 25, 100 or any number.",
    "invite_bad": "That invite link is not there any more.",
    "group_title": "Share with a group",
    "group_intro": "Every member of one of your HyperC groups gets this Business Builder under “Shared with you” — "
                   "whoever joins the group later too.",
    "group_warning": "Every member gets full access — running robots and commands in your workspace and your "
                     "Passwords & Keys, including passwords other groups shared with you. Members act and spend as "
                     "you.",
    "group_understood": "I understand: every member of the group gets full access to this app",
    "group_label": "Group",
    "group_note_label": "A note for the group (optional)",
    "group_send": "Share with the group",
    "group_send_tip": "Share this app with every member of the group — you confirm it on HyperC's page if HyperC asks",
    "group_none": "You can share it only with a group where you may publish and that people can't join freely — none "
                  "of your groups is one right now.",
    "group_open": "anyone can join it — a Business Builder is never shared there",
    "group_no_publish": "only its owner and admins share there",
    "group_shares_title": "Shared with groups",
    "group_shares_none": "Not shared with a group.",
    "group_status": {"confirm": "waiting for your confirmation on HyperC", "active": "shared",
                     "revoked": "removed"},
    "group_line": "{group} · {status} · since {day}",
    "group_dedicated": "it has a link of its own — removing the share takes the group's access back",
    "group_shared_link": f"it uses this app's link — removing the share does not take access back: {TAKE_BACK}",
    "group_remove": "Remove",
    "group_remove_tip": "Stop sharing this app with the group",
    "group_remove_confirm": "Stop sharing this app with “{group}”? {how}",
    "group_remove_cancel": "Keep it",
    "group_said": "Shared with “{group}” — its members find this Business Builder under “Shared with you”.",
    "group_confirm_said": "Confirm it on HyperC's page (a new tab) — nothing is shared until you do.",
    "group_open_confirm": "Confirm on HyperC ↗",
    "group_confirm_tip": "Open HyperC's confirm page (a new tab), signed in to your HyperC account",
    "group_removed_dedicated": "Removed — the group's own link was deleted: its members can't open this app any more.",
    "group_removed_shared": f"Removed. The members have seen this app's link — to take access back, {TAKE_BACK}.",
    "group_tick": "Tick “I understand” first: every member of the group gets full access to this app.",
    "group_bad": "Choose one of your groups.",
    "group_refused_open": "Anyone can join “{group}” — a Business Builder is never shared there.",
    "group_refused_publish": "Only the owner and admins of “{group}” share there.",
    "group_bad_share": "That group share is not there any more.",
    "group_old": "Sharing with a group isn't available from HyperC's hub yet — try again after its next update.",
    "group_down": "Your groups can't be read from HyperC's hub right now — try again in a few minutes.",
    "event_group_shared": "the app was shared with a group by the member",
    "event_group_removed": "the app's share with a group was removed by the member",
    "badge_via_group": " — shared with “{group}”",
}

HUB_WORDS = {
    "not_owner": "Only the app's owner can share it.",
    "unknown_link": "HyperC doesn't know this app's link — it may have been deleted in the console.",
    "link_unknown": "HyperC doesn't know this app's link — it may have been deleted in the console.",
    "link_revoked": "This app's link was deleted in the HyperC console — open the app through a live link.",
    "too_many_shares": "This app is shared with as many addresses as HyperC allows — remove a record first.",
    "too_many_invitations": "Today's invitations are used up — try again tomorrow.",
    "mail_limit": "Today's invitations are used up — try again tomorrow.",
    "recipient_limit": "that address got enough invitations from you today",
    "own_address": "that is your own address",
    "invalid": "HyperC refused it: some details are not valid.",
    "unknown_share": "That record is not there any more.",
    "not_available": "Sharing isn't available from HyperC's hub yet — try again after its next update.",
    "console_not_ready": "This needs the HyperC console's next release — try again after its next update.",
    "not_your_link": "HyperC doesn't count this address as one of your live workspace links — open the app through a "
                     "live workspace link of yours.",
    "too_many_links": "This app has as many live invite links as HyperC allows — turn one off first.",
    "too_many_today": "You created as many invite links today as HyperC allows — try again tomorrow.",
    "unknown_invite_link": "That invite link is not there any more.",
    "open_group": "Anyone can join that group — a Business Builder is never shared there.",
    "publish_not_allowed": "Only the group's owner and admins share there.",
    "unknown_group": "That group is not there any more (or you are not a member).",
    "unknown_group_share": "That group share is not there any more.",
    "too_many_confirmations": "Too many confirmations are waiting on HyperC — confirm or cancel those first.",
    "_sign_in": "That needs a registered HyperC account — log in with your P34 key.",
    "_other": "HyperC's hub refused it ({code}).",
}



def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def header_viewer(request: Any) -> dict | None:
    if request is None:
        return None
    raw = (request.headers.get(VIEWER_HEADER) or "").strip()
    m = _VIEWER.fullmatch(raw)
    return {"id": int(m.group(1)), "username": m.group(2) or None} if m else None


_owner: dict[str, Any] = {"at": 0.0, "value": None, "good": None}


def owner(force: bool = False) -> dict | None:
    """{id, username} of the install's own account — the hub's `GET /v1/account` with the key (cached OWNER_TTL_S; an outage keeps the last good answer and asks again after OWNER_RETRY_S)."""
    now = time.time()
    ttl = OWNER_TTL_S if _owner["value"] else OWNER_RETRY_S
    if not force and now - _owner["at"] < ttl:
        return _owner["value"]
    value = None
    if hub_store.key():
        try:
            d = hub_store.json_of(hub_store.call("GET", "/v1/account", timeout=6))
            aid = _int(d.get("account_id"))
            name = d.get("username") if isinstance(d.get("username"), str) and _USERNAME.fullmatch(d["username"]) \
                else None
            value = {"id": aid, "username": name} if aid is not None else None
        except (hub_store.HubDown, hub_store.HubError):
            value = _owner["good"]
    _owner.update(at=now, value=value, good=value or _owner["good"])
    return value


def known_owner_name() -> str | None:
    v = _owner["value"] or _owner["good"]
    return v.get("username") if v else None


def known_owner() -> dict | None:
    return _owner["value"] or _owner["good"]


def forget_owner() -> None:
    _owner.update(at=0.0, value=None, good=None)


def viewer(request: Any) -> dict:
    v = header_viewer(request)
    if not v:
        return {"guest": False, "username": None, "owner_username": None, "known": True, "banner": None}
    o = owner()
    if not o:
        return {"guest": False, "username": v["username"], "owner_username": None, "known": False, "banner": None}
    guest = v["id"] != o["id"]
    name = o.get("username")
    banner = (WORDS["guest_banner"].format(owner=name) if name else WORDS["guest_banner_unknown"]) if guest else None
    return {"guest": guest, "username": v["username"], "owner_username": name, "known": True, "banner": banner}


def _cloud() -> bool:
    return config.EDITION == "cloud"


def app_link(request: Any) -> str | None:
    if request is None:
        return None
    from . import connect
    u = connect.links(request)
    return u["app_url"] if u.get("mode") == "workspace" else None


def available(request: Any) -> bool:
    """Whether this page may share the app: the cloud edition, reached through a workspace link."""
    return _cloud() and app_link(request) is not None


def boot(request: Any) -> dict:
    """The bootstrap's `viewer` and `sharing` (app.bootstrap)."""
    who = viewer(request)
    return {"viewer": who,
            "sharing": {"available": available(request) and not who["guest"],
                        "sidebar": bool(hub_store.key()) and not who["guest"],
                        "button": WORDS["button"], "button_tip": WORDS["button_tip"],
                        "title": WORDS["shared_title"], "toggle_tip": WORDS["shared_toggle"]}}



def _ts(v: Any) -> float | None:
    """A time the hub sent (epoch seconds, or an ISO date/time) as epoch seconds."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str) and v.strip():
        from datetime import datetime, timezone
        try:
            d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    return None


def _day(v: Any) -> str:
    t = _ts(v)
    return time.strftime("%Y-%m-%d", time.gmtime(t)) if t is not None else "—"


def _too_old(e: Exception) -> bool:
    if isinstance(e, hub_store.HubError):
        return e.status == 405 or e.code == "console_not_ready"
    return bool(getattr(e, "missing", False))


def hub_words(e: Exception, old: str | None = None) -> str:
    if old and _too_old(e):
        return old
    if isinstance(e, hub_store.HubError):
        if e.status == 401:
            return HUB_WORDS["_sign_in"]
        w = HUB_WORDS.get(e.code) if e.code and not e.code.startswith("_") else None
        return w or HUB_WORDS["_other"].format(code=e.code or e.status)
    return WORDS["hub_old"] if getattr(e, "missing", False) else WORDS["hub_down"]


def _share_view(s: dict) -> dict | None:
    sid = s.get("id")
    sid = str(sid) if isinstance(sid, (int, str)) and not isinstance(sid, bool) else ""
    email = str(s.get("email") or "").strip().lower()
    name = str(s.get("username") or "").strip()
    if not email and name and _USERNAME.fullmatch(name.lstrip("@")):
        email = "@" + name.lstrip("@")
    if not _SHARE_ID.fullmatch(sid) or not (_EMAIL.fullmatch(email) or email.startswith("@")):
        return None
    parts = [WORDS["sent"].format(day=_day(s.get("created_at")))]
    parts.append(WORDS["opened"].format(day=_day(s.get("opened_at"))) if _ts(s.get("opened_at")) is not None
                 else WORDS["not_opened"])
    if s.get("link_live") is False:
        parts.append(WORDS["link_gone"])
    note = " ".join(str(s.get("note") or "").split())[:NOTE_MAX]
    return {"id": sid, "email": email, "line": " · ".join(parts),
            "note": WORDS["note_line"].format(note=note) if note else None,
            "opened": _ts(s.get("opened_at")) is not None,
            "remove": {"label": WORDS["remove"], "tip": WORDS["remove_tip"], "cancel": WORDS["remove_cancel"],
                       "confirm": WORDS["remove_confirm"].format(email=email)}}


def _visitor_view(v: dict) -> dict | None:
    name = v.get("username")
    if not isinstance(name, str) or not _USERNAME.fullmatch(name.lstrip("@")):
        return None
    hits = _int(v.get("hits")) or 1
    line = WORDS["visitor"].format(username=name.lstrip("@"), first=_day(v.get("first_at")),
                                   last=_day(v.get("last_at")), hits=hits, s="" if hits == 1 else "s")
    return {"username": name.lstrip("@"), "line": line + (WORDS["visitor_shared"] if v.get("via_share") else "")}


def _invite_view(l: dict) -> dict | None:
    lid = l.get("id")
    lid = str(lid) if isinstance(lid, (int, str)) and not isinstance(lid, bool) else ""
    if not _SHARE_ID.fullmatch(lid):
        return None
    url = str(l.get("url") or "").strip()
    st = str(l.get("state") or "")
    if st not in INVITE_STATES:
        st = "revoked" if _ts(l.get("revoked_at")) is not None else "live"
    parts = [WORDS["invite_state"][st], WORDS["invite_created"].format(day=_day(l.get("created_at")))]
    if st == "revoked" and _ts(l.get("revoked_at")) is not None:
        parts.append(WORDS["invite_off_on"].format(day=_day(l.get("revoked_at"))))
    elif _ts(l.get("expires_at")) is None:
        parts.append(WORDS["invite_never"])
    else:
        parts.append(WORDS["invite_expired_on" if st == "expired" else "invite_expires_on"].format(
            day=_day(l.get("expires_at"))))
    joined = [j for j in (l.get("joined") or []) if isinstance(j, dict)] if isinstance(l.get("joined"), list) else []
    names = []
    for j in joined:
        n = j.get("username")
        if isinstance(n, str) and _USERNAME.fullmatch(n.lstrip("@")) and "@" + n.lstrip("@") not in names:
            names.append("@" + n.lstrip("@"))
    uses = _int(l.get("uses"))
    uses = max(uses if uses is not None else 0, len(joined))
    cap = _int(l.get("max_uses"))
    parts.append(WORDS["invite_used_of"].format(n=uses, m=cap) if cap else WORDS["invite_used"].format(n=uses))
    who = None
    if names:
        more = max(uses - min(len(names), INVITE_NAMES_MAX), 0)
        who = WORDS["invite_joined"].format(names=", ".join(names[:INVITE_NAMES_MAX])) \
            + (WORDS["invite_joined_more"].format(n=more) if more else "")
    note = " ".join(str(l.get("note") or "").split())[:NOTE_MAX]
    off = {"label": WORDS["invite_off"], "tip": WORDS["invite_off_tip"], "confirm": WORDS["invite_off_confirm"],
           "cancel": WORDS["invite_off_cancel"]} if st in ("live", "used_up") else None
    return {"id": lid, "url": url if _INVITE_URL.fullmatch(url) else None, "state": st, "live": st == "live",
            "line": " · ".join(parts), "joined": who, "note": WORDS["note_line"].format(note=note) if note else None,
            "off": off}


def invite_options() -> dict:
    """The dialog's two choices of a new invite link: {expires {label, options, value}, uses {…}}."""
    return {"expires": {"label": WORDS["invite_expires_label"], "value": INVITE_DAYS_DEFAULT,
                        "options": [{"value": d, "label": WORDS["invite_expires"][d]} for d in INVITE_DAYS]},
            "uses": {"label": WORDS["invite_uses_label"], "value": 0,
                     "options": [{"value": n, "label": WORDS["invite_uses"][n]} for n in INVITE_USES]}}


def _app_url(u: Any) -> str | None:
    s = str(u or "").strip()
    if not _APP_URL.fullmatch(s):
        return None
    return s if s.endswith("/") else s + "/"


def _owner_name(group: dict) -> str | None:
    o = group.get("owner")
    for cand in ((o.get("username") if isinstance(o, dict) else o), group.get("owner_username")):
        if isinstance(cand, str) and _USERNAME.fullmatch(cand.lstrip("@")):
            return cand.lstrip("@")
    return None


def _status_label(st: str, limit: str = "") -> str:
    if st == "limited" and limit == FIT_ALLOWANCE_LIMIT:
        return WORDS["status_fit_allowance"]
    return WORDS["status"].get(st) or WORDS["status_other"].format(status=st or "—")


FIT_ALLOWANCE_LIMIT = "fit_allowance"


def shared_with_me(rows: Any) -> list[dict]:
    groups: dict[str, dict] = {}
    for g in rows if isinstance(rows, list) else []:
        if not isinstance(g, dict):
            continue
        name = _owner_name(g)
        if not name:
            continue
        grp = groups.setdefault(name, {"owner": name, "head": WORDS["owner_head"].format(owner=name), "badges": [],
                                       "_urls": set()})
        for a in g.get("apps") or []:
            if not isinstance(a, dict):
                continue
            url = _app_url(a.get("app_url"))
            if not url or url in grp["_urls"]:
                continue
            grp["_urls"].add(url)
            gname = " ".join(str(a.get("group") or "").split())[:80] if a.get("via") == "group" else ""
            via = WORDS["badge_via_group"].format(group=gname) if gname else ""
            marks = [m for m in (a.get("markets") or []) if isinstance(m, dict)]
            shown = 0
            for m in marks:
                bid = str(m.get("id") or "")
                label = " ".join(str(m.get("name") or "").split())[:80]
                if not _BIZ_ID.fullmatch(bid) or not label:
                    continue
                st = str(m.get("status") or "")
                grp["badges"].append({"label": label, "href": f"{url}#/b/{quote(bid, safe='')}",
                                      "dot": st if st in DOTS else "",
                                      "tip": WORDS["badge_tip"].format(
                                          name=label, owner=name,
                                          status=_status_label(st, str(m.get("limit") or ""))) + via})
                shown += 1
            if not shown:
                grp["badges"].append({"label": WORDS["app_badge"].format(owner=name), "href": url, "dot": "",
                                      "tip": WORDS["app_tip"].format(owner=name) + via, "app": True})
    return [{k: v for k, v in g.items() if k != "_urls"} for g in groups.values() if g["badges"]]


def dialog_words() -> dict:
    keys = ("title", "intro", "emails_label", "emails_placeholder", "emails_hint", "note_label", "note_placeholder",
            "warning_title", "warning", "understood", "send", "send_tip", "close", "console", "shares_title",
            "shares_none", "visitors_title", "visitors_none", "invite_title", "invite_intro", "invite_expires_label",
            "invite_uses_label", "invite_note_label", "invite_note_placeholder", "invite_create", "invite_create_tip",
            "invite_tick_hint", "invite_none", "invite_link_label", "invite_copy", "invite_copy_tip", "invite_copied",
            "invite_copy_failed")
    return {k: WORDS[k] for k in keys}


_last: dict[str, Any] = {"at": 0.0, "wanted": False}
_bg: dict[str, Any] = {"thread": None, "last": 0.0, "hold_until": 0.0, "sent_at": 0.0}


def _remember(data: dict) -> None:
    _last.update(at=time.time(), wanted=data.get("snapshot_wanted") is True)


def view(request: Any) -> dict:
    who = viewer(request)
    out: dict[str, Any] = {"words": dialog_words(), "viewer": who, "available": available(request) and not who["guest"],
                           "reason": None, "hub": {"ok": True, "line": None}, "console_url": None,
                           "shares": [], "invite": {"available": False, "line": None, **invite_options()},
                           "invite_links": [], "visitors": [], "shared_with_me": []}
    from . import connect
    out["console_url"] = connect.links(request)["console_url"] if request is not None else None
    if who["guest"]:
        out["reason"] = WORDS["guest"].format(owner=who["owner_username"]) if who["owner_username"] \
            else WORDS["guest_unknown"]
        return out
    if not available(request):
        out["reason"] = WORDS["not_cloud"]
    if not hub_store.key():
        out["hub"] = {"ok": False, "line": WORDS["no_key"]}
        return out
    try:
        data = hub_store.json_of(hub_store.call("GET", "/v1/app-access", timeout=15))
    except (hub_store.HubDown, hub_store.HubError) as e:
        out["hub"] = {"ok": False, "line": hub_words(e), "missing": bool(getattr(e, "missing", False))}
        return out
    _remember(data)
    out["shares"] = [x for x in (_share_view(s) for s in data.get("shares") or [] if isinstance(s, dict)) if x]
    links = data.get("invite_links")
    if isinstance(links, list) and data.get("invite_links_available") is not False:
        out["invite_links"] = [x for x in (_invite_view(l) for l in links if isinstance(l, dict)) if x]
        out["invite"]["available"] = out["available"]
    else:
        out["invite"]["line"] = WORDS["invite_old"]
    out["visitors"] = [x for x in (_visitor_view(v) for v in data.get("visitors") or [] if isinstance(v, dict)) if x]
    out["shared_with_me"] = shared_with_me(data.get("shared_with_me"))
    out["group"] = group_section(data, out["available"])
    return out



def _member_only(request: Any) -> dict:
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent"])
    who = viewer(request)
    if who["guest"]:
        raise HTTPException(403, WORDS["guest"].format(owner=who["owner_username"]) if who["owner_username"]
                            else WORDS["guest_unknown"])
    return c


def parse_emails(v: Any) -> list[str]:
    parts = v if isinstance(v, list) else re.split(r"[\s,;]+", str(v or ""))
    out, errs = [], []
    for p in parts:
        e = str(p or "").strip().strip("<>").lower()
        if not e:
            continue
        if e.startswith("@") and _AT_NAME.fullmatch(e):
            if e not in out:
                out.append(e)
        elif not _EMAIL.fullmatch(e):
            errs.append(WORDS["bad_email"].format(email=e[:80]))
        elif e not in out:
            out.append(e)
    if not out and not errs:
        errs.append(WORDS["bad_emails"])
    if len(out) > EMAILS_MAX:
        errs.append(WORDS["too_many"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    return out


def _refused_lines(rows: Any) -> list[str]:
    out = []
    for r in rows if isinstance(rows, list) else []:
        said = ""
        if isinstance(r, str):
            email, code = r, ""
        elif isinstance(r, dict):
            email = str(r.get("email") or r.get("username") or "")
            code = str(r.get("code") or r.get("reason") or "")
            said = " ".join(str(r.get("why") or "").split())[:200]
        else:
            continue
        email = email.strip().lower()[:120]
        why = HUB_WORDS.get(code) if code and not code.startswith("_") else None
        out.append(WORDS["refused_line"].format(email=email or "—",
                                                why=why or said or HUB_WORDS["_other"].format(code=code or "refused")))
    return out[:EMAILS_MAX]


def _hub_change(method: str, path: str, *, old: str | None = None, **kw) -> dict:
    try:
        return hub_store.json_of(hub_store.call(method, path, timeout=30, **kw))
    except hub_store.HubError as e:
        if old and _too_old(e):
            raise HTTPException(503, {"errors": [old], "code": "hub_old"}) from None
        raise HTTPException(409 if e.status == 401 else e.status if 400 <= e.status < 500 else 502,
                            {"errors": [hub_words(e)], "code": e.code or str(e.status)}) from None
    except hub_store.HubDown as e:
        raise HTTPException(503, {"errors": [hub_words(e, old)],
                                  "code": "hub_old" if getattr(e, "missing", False) else "hub_down"}) from None


def _note(body: dict, errs: list[str]) -> str:
    from . import secretscan
    note = body.get("note") or ""
    if not isinstance(note, str) or len(note) > NOTE_MAX:
        errs.append(WORDS["bad_note"])
        return ""
    if note.strip():
        w = secretscan.refusal(note, "the note", values=secretscan.own_values())
        if w:
            errs.append(w)
    return " ".join(note.split())


def _shareable(request: Any) -> str:
    link = app_link(request)
    if not _cloud() or not link:
        raise HTTPException(409, WORDS["not_cloud"])
    if not hub_store.key():
        raise HTTPException(409, WORDS["no_key"])
    return link


def share(request: Any, body: dict) -> dict:
    _member_only(request)
    link = _shareable(request)
    errs = []
    try:
        emails = parse_emails(body.get("emails"))
    except HTTPException as e:
        errs += e.detail["errors"]
        emails = []
    note = _note(body, errs)
    if body.get("understood") is not True:
        errs.append(WORDS["tick"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    data = _hub_change("POST", "/v1/app-access/shares", json={"link": link, "emails": emails, "note": note})
    made = [s for s in data.get("shares") or [] if isinstance(s, dict)]
    mailed = data.get("mailed")
    n_mailed = len(mailed) if isinstance(mailed, list) else _int(mailed)
    refused = _refused_lines(data.get("refused"))
    n = len(made)
    said = WORDS["said_sent"].format(n=n, es="" if n == 1 else "es") if n else WORDS["said_none"]
    if n and n_mailed is not None:
        said += " " + WORDS["said_mailed"].format(n=n_mailed)
    if n:
        events.emit("user", WORDS["event_shared"].format(n=n, es="" if n == 1 else "es"))
    wake()
    return {"ok": True, "said": said, "refused": refused, **view(request)}


def remove(request: Any, share_id: str) -> dict:
    _member_only(request)
    if not _SHARE_ID.fullmatch(share_id or ""):
        raise HTTPException(404, WORDS["bad_share"])
    if not hub_store.key():
        raise HTTPException(409, WORDS["no_key"])
    _hub_change("DELETE", f"/v1/app-access/shares/{quote(share_id, safe='')}")
    events.emit("user", WORDS["event_removed"])
    return {"ok": True, "said": WORDS["said_removed"], **view(request)}



def _choice(v: Any, allowed: tuple, default: int) -> int | None:
    """One of the dialog's choices (a number, or its digits) — `default` when none was sent, None when not allowed."""
    if v is None or v == "":
        return default
    n = _int(v)
    return n if n in allowed else None


def invite_create(request: Any, body: dict) -> dict:
    _member_only(request)
    link = _shareable(request)
    errs: list[str] = []
    days = _choice(body.get("expires_in_days"), INVITE_DAYS, INVITE_DAYS_DEFAULT)
    if days is None:
        errs.append(WORDS["invite_bad_days"])
    uses = _choice(body.get("max_uses"), INVITE_USES, 0)
    if uses is None:
        errs.append(WORDS["invite_bad_uses"])
    note = _note(body, errs)
    if body.get("understood") is not True:
        errs.append(WORDS["invite_tick"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    data = _hub_change("POST", "/v1/app-access/invite-links", old=WORDS["invite_old"],
                       json={"link": link, "expires_in_days": days, "max_uses": uses or None, "note": note})
    made = data.get("link") if isinstance(data.get("link"), dict) else data
    events.emit("user", WORDS["event_invite_made"])
    return {"ok": True, "said": WORDS["invite_said_made"], "invite_link": _invite_view(made), **view(request)}


def invite_off(request: Any, link_id: str) -> dict:
    _member_only(request)
    if not _SHARE_ID.fullmatch(link_id or ""):
        raise HTTPException(404, WORDS["invite_bad"])
    if not hub_store.key():
        raise HTTPException(409, WORDS["no_key"])
    try:
        _hub_change("DELETE", f"/v1/app-access/invite-links/{quote(link_id, safe='')}", old=WORDS["invite_old"])
    except HTTPException as e:
        if e.status_code == 404:
            raise HTTPException(404, {"errors": [WORDS["invite_bad"]], "code": "unknown_invite_link"}) from None
        raise
    events.emit("user", WORDS["event_invite_off"])
    return {"ok": True, "said": WORDS["invite_said_off"], **view(request)}



_GROUP_SHARE_ID = re.compile(r"ags_[A-Za-z0-9]{1,40}")
_GROUP_STATES = ("confirm", "active", "revoked")


def _group_options() -> list[dict] | None:
    """The member's groups as the dialog's picker offers them ({value, label, disabled, why}) — None when the hub can't say."""
    from . import group_vault
    gs = group_vault.groups()
    if gs is None:
        return None
    out = []
    for g in gs:
        why = WORDS["group_open"] if g["open"] else None if g["shareable"] else WORDS["group_no_publish"]
        out.append({"value": g["id"], "label": g["name"] + (f" — {why}" if why else ""), "disabled": why is not None,
                    "why": why, "name": g["name"]})
    return out


def _group_share_view(s: dict) -> dict | None:
    """One of the hub's `group_shares_out` ({id, group_id, group, status, dedicated, created_at}) as the dialog lists it: {id, group, status, line, how, remove}."""
    sid = s.get("id")
    if not isinstance(sid, str) or not (_GROUP_SHARE_ID.fullmatch(sid) or _SHARE_ID.fullmatch(sid)):
        return None
    st = s.get("status") if s.get("status") in _GROUP_STATES else "active"
    group = " ".join(str(s.get("group") or s.get("group_id") or "").split())[:80] or "—"
    how = WORDS["group_dedicated"] if s.get("dedicated") else WORDS["group_shared_link"]
    return {"id": sid, "group": group, "status": st, "dedicated": bool(s.get("dedicated")),
            "line": WORDS["group_line"].format(group=f"“{group}”", status=WORDS["group_status"][st],
                                               day=_day(s.get("created_at"))), "how": how,
            "remove": {"label": WORDS["group_remove"], "tip": WORDS["group_remove_tip"],
                       "cancel": WORDS["group_remove_cancel"],
                       "confirm": WORDS["group_remove_confirm"].format(group=group, how=how)}
            if st != "revoked" else None}


def group_section(data: dict | None, can_share: bool) -> dict:
    words = {k: WORDS[k] for k in ("group_title", "group_intro", "group_warning", "group_understood", "group_label",
                                   "group_note_label", "group_send", "group_send_tip", "group_shares_title",
                                   "group_shares_none", "group_tick")}
    out: dict[str, Any] = {"offered": False, "available": False, "line": None, "options": [], "shares": [],
                           "words": words}
    if not hub_store.has("app_group_shares"):
        out["line"] = WORDS["group_old"]
        return out
    rows = (data or {}).get("group_shares_out")
    out["shares"] = [x for x in (_group_share_view(s) for s in rows if isinstance(s, dict)) if x] \
        if isinstance(rows, list) else []
    out["offered"] = bool(can_share or out["shares"])
    if not can_share:
        return out
    opts = _group_options()
    if opts is None:
        out["line"] = WORDS["group_down"]
        return out
    out["options"] = opts
    out["available"] = any(not o["disabled"] for o in opts)
    if not out["available"]:
        out["line"] = WORDS["group_none"]
    return out


def group_share(request: Any, body: dict) -> dict:
    from . import group_vault
    _member_only(request)
    link = _shareable(request)
    if not hub_store.has("app_group_shares"):
        raise HTTPException(503, {"errors": [WORDS["group_old"]], "code": "hub_old"})
    errs: list[str] = []
    gid = str(body.get("group_id") or "")
    opts = _group_options()
    if opts is None:
        raise HTTPException(503, {"errors": [WORDS["group_down"]], "code": "hub_down"})
    g = next((o for o in opts if o["value"] == gid), None)
    if not g:
        errs.append(WORDS["group_bad"])
    elif g["why"] == WORDS["group_open"]:
        errs.append(WORDS["group_refused_open"].format(group=g["name"]))
    elif g["disabled"]:
        errs.append(WORDS["group_refused_publish"].format(group=g["name"]))
    note = _note(body, errs)
    if body.get("understood") is not True:
        errs.append(WORDS["group_tick"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    data = _hub_change("POST", "/v1/app-access/group-shares", old=WORDS["group_old"],
                       json={"link": link, "group_id": gid, **({"note": note} if note else {})})
    c = group_vault._confirm_of(data)
    events.emit("user", WORDS["event_group_shared"])
    if c is None:
        wake()
    return {"ok": True, "said": WORDS["group_confirm_said"] if c else WORDS["group_said"].format(group=g["name"]),
            "confirm": {"url": c["url"], "label": WORDS["group_open_confirm"], "tip": WORDS["group_confirm_tip"]}
            if c and c["url"] else None, **view(request)}


def group_unshare(request: Any, share_id: str) -> dict:
    _member_only(request)
    if not (_GROUP_SHARE_ID.fullmatch(share_id or "") or _SHARE_ID.fullmatch(share_id or "")):
        raise HTTPException(404, {"errors": [WORDS["group_bad_share"]], "code": "unknown_group_share"})
    if not hub_store.key():
        raise HTTPException(409, WORDS["no_key"])
    try:
        data = _hub_change("DELETE", f"/v1/app-access/group-shares/{quote(share_id, safe='')}", old=WORDS["group_old"])
    except HTTPException as e:
        if e.status_code == 404:
            raise HTTPException(404, {"errors": [WORDS["group_bad_share"]], "code": "unknown_group_share"}) from None
        raise
    s = data.get("share") if isinstance(data.get("share"), dict) else data
    events.emit("user", WORDS["event_group_removed"])
    return {"ok": True, "said": WORDS["group_removed_dedicated"] if s.get("dedicated") else
            WORDS["group_removed_shared"], **view(request)}



def snapshot_rows() -> list[dict]:
    from . import safety
    rows = sorted(db.businesses(), key=lambda b: -float(b.get("updated_at") or 0))
    return [{"id": b["id"], "name": str(b["name"])[:80], "stage": b["stage"], "status": b["status"],
             "kind": "business", "updated": b.get("updated_at"),
             **({"limit": FIT_ALLOWANCE_LIMIT} if b["status"] == "limited" and safety.is_fit_cap(b.get("status_reason"))
                else {})} for b in rows[:SNAPSHOT_MAX]]


def _enabled() -> bool:
    return os.environ.get("HCB_APP_ACCESS", "on").strip().lower() != "off"


def wanted(now: float | None = None) -> bool | None:
    now = time.time() if now is None else now
    if now - _last["at"] < PASS_S:
        return bool(_last["wanted"])
    try:
        data = hub_store.json_of(hub_store.call("GET", "/v1/app-access", timeout=15))
    except hub_store.HubDown as e:
        if getattr(e, "missing", False):
            _bg["hold_until"] = now + OLD_HUB_HOLD_S
        return None
    except hub_store.HubError:
        return None
    _remember(data)
    return bool(_last["wanted"])


def run_pass(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    if not _cloud():
        return {"sent": False, "why": "not cloud"}
    if not hub_store.key():
        return {"sent": False, "why": "no key"}
    if now < _bg["hold_until"]:
        return {"sent": False, "why": "older hub"}
    w = wanted(now)
    if not w:
        return {"sent": False, "why": "not wanted" if w is False else "hub"}
    from . import markets
    rows = snapshot_rows()
    try:
        hub_store.call("PUT", "/v1/app-access/snapshot", json={"markets": rows, "install_id": markets.install_id()},
                       timeout=20)
    except hub_store.HubDown as e:
        if getattr(e, "missing", False):
            _bg["hold_until"] = now + OLD_HUB_HOLD_S
        return {"sent": False, "why": "hub"}
    except hub_store.HubError as e:
        return {"sent": False, "why": f"refused {e.code or e.status}"}
    _bg["sent_at"] = now
    return {"sent": True, "markets": len(rows)}


def wake() -> None:
    """The next tick runs a pass (a share was just made: the hub wants the snapshot now)."""
    _bg["last"] = 0.0
    _last["at"] = 0.0


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"app access pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: a snapshot pass in a background thread at most every PASS_S (sooner after a share) — never in the supervisor's thread (the hub may be slow)."""
    if not _enabled() or not _cloud():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["last"] < PASS_S:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="app-access-pass")
    _bg["thread"].start()



def register_agent_commands() -> None:
    """No robot commands: sharing is the member's."""


@router.get("/api/app-access")
def get_app_access(request: Request):
    if caller.of(request)["agent"]:
        raise HTTPException(403, WORDS["agent"])
    return view(request)


@router.post("/api/app-access/shares")
def post_share(request: Request, body: dict = Body(default={})):
    return share(request, body if isinstance(body, dict) else {})


@router.delete("/api/app-access/shares/{share_id}")
def delete_share(share_id: str, request: Request):
    return remove(request, share_id)


@router.post("/api/app-access/invite-links")
def post_invite_link(request: Request, body: dict = Body(default={})):
    return invite_create(request, body if isinstance(body, dict) else {})


@router.delete("/api/app-access/invite-links/{link_id}")
def delete_invite_link(link_id: str, request: Request):
    return invite_off(request, link_id)


@router.post("/api/app-access/group-shares")
def post_group_share(request: Request, body: dict = Body(default={})):
    return group_share(request, body if isinstance(body, dict) else {})


@router.delete("/api/app-access/group-shares/{share_id}")
def delete_group_share(share_id: str, request: Request):
    return group_unshare(request, share_id)
