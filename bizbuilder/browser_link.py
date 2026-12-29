"""Browser Link: the robots' browser on the member's own computer."""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from typing import Any, Callable

import httpx
from fastapi import APIRouter, HTTPException, Request

from . import browser, caller, cloud_browser, config, db, events, psl
from . import link_noise as N

ENABLED_ENV = "HCB_BROWSER_LINK"
RELAY_ENV = "HCB_BROWSER_LINK_RELAY"
CDP_ENV = "HCB_BROWSER_LINK_CDP"
DOWNLOAD_ENV = "HCB_BROWSER_LINK_DOWNLOAD"

SETTINGS = ("browser_link", "browser_link_first", "browser_link_offline", "browser_link_offer")
BOOL_SETTINGS = ("browser_link", "browser_link_first", "browser_link_offer")
DEFAULTS = {"browser_link": True, "browser_link_first": True, "browser_link_offline": "paid",
            "browser_link_offer": True}
OFFLINE_CHOICES = ("paid", "wait")
PLACE_SETTINGS = ("browser_link", "browser_link_first", "browser_link_offline")
DISCOVERY_SETTING = "browser_link_relay"
SITES_SETTING = "browser_link_sites"
PLAN_SETTING = "browser_link_plan"
REVOKES_SETTING = "browser_link_revokes"
REVOKE_KEEP_S = 30 * 86400
EVENTS_SETTING = "browser_link_events"
EVENTS_KEEP_S = 20 * 3600
HELD_NOTES = 20
OFFER_STATE = "browser_link_offer_state"
SETTINGS_HREF = "#/settings?s=browser-link"
DOWNLOAD_PAGE = os.environ.get(DOWNLOAD_ENV) or "https://hyperc.com/browser-link/"
CATEGORY = "browser_link"

DISCOVERY_S = 600
DISCOVERY_RETRY_S = 60
HTTP_TIMEOUT_S = 10
SESSION_TIMEOUT_S = 12
HANDSHAKE_S = 10
HANDSHAKE_FIRST_S = 28
CONNECT_WAIT_S = 30
STARTING_AGAIN_S = 5.0
PING_S = 5.0
DEAD_S = 15.0
REATTACH_S = 60.0
CLOSE_TIMEOUT_S = 1.0
RETRY_CLOSE_CODES = (1001, 1012, 1013, 4499)
DIAL_AGAIN = ("no_stream", "relay_busy")
NOTE_RETRY_MAX_S = 3.0
EVENTS_WAIT_S = 25
EARLY_GAP_S = 0.5
EARLY_GAP_MAX_S = 15.0
PAIR_WAIT_S = 25
PAIR_S = 600
DEVICES_EVERY_S = 300
ANSWER_TRUST_S = 30
BACKOFF_MAX_S = 60.0
NOTE_WINDOW_S = N.NOTE_WINDOW_S
OFFER_SNOOZE_S = 14 * 86400
PENDING_MAX = 4096
FRAME_MAX = 65_535 + 64
OWN_ID = 1_900_000_000
OWN_ANSWER_MAX = 65_536
CLOSE_TABS_S = 8.0
UPLOAD_PART = 524_288
UPLOAD_PART_S = 30.0
UPLOAD_SEND_S = 240.0
CDP_MAX_UP = 32 * 1024 * 1024
CDP_MAX_DOWN = 256 * 1024 * 1024
RECENT_SECRETS = 64
COMPUTER_AWAY = ("no_stream", "offline", "paused")
NO_NEW_SESSION = COMPUTER_AWAY + ("relay_busy", "bytes_cap", "auth", "not_entitled", "key_mismatch", "no_browser")
_REASON = re.compile(r"^[a-z_]{1,32}$")
SESSION_END_WAIT_S = 1.5

_DEVICE_ID = re.compile(r"^dev_[0-9a-f]{20}$")
_SESSION_ID = re.compile(r"^ses_[0-9a-f]{24}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

WORDS = {
    "off": "Browser Link is switched off on this app",
    "no_relay": "Browser Link is not available from HyperC right now",
    "not_paired": "no computer is connected to Browser Link — the member connects one in Settings → Browser",
    "offline": "your computer ({device}) is offline since {since}",
    "offline_unknown": "your computer ({device}) is offline",
    "paused": "Browser Link is paused on your computer ({device}) — the member resumes it there",
    "pending": "{site} waits for the member to allow it on their computer ({device}) — run the command again after "
               "they answer there",
    "denied": "the member did not allow {site} on their computer ({device}) — do not try it there again; ask the "
              "member if the site is needed",
    "busy": "your computer ({device}) already serves as many businesses as it may — run the command again in a few "
            "minutes",
    "too_old": "Browser Link on your computer ({device}) is too old for this app — the member updates it there",
    "no_verdict": "your computer ({device}) did not answer in time — run the command again",
    "relay_down": "Browser Link's relay did not answer — run the command again in a minute",
    "relay_invalid": "Browser Link's relay did not take this app's request ({detail}) — running it again will not "
                     "help; tell the member",
    "relay_busy": "Browser Link's relay is at its limit for this app right now — run the command again in {wait}",
    "relay_restarting": "Browser Link's relay is restarting — run the command again in {wait}",
    "too_often": "this app asked your computer ({device}) for sessions too often — run the command again in {wait}",
    "bytes_cap": "this account relayed its daily limit through Browser Link — the robots can use your computer "
                 "({device}) again tomorrow (UTC); do other work meanwhile",
    "bad_note": "your computer ({device}) refused this app's request: its clock is far off, its pairing does not "
                "match this app's, or this business belongs to another Business Builder on that computer — running "
                "it again will not help: tell the member (they check the computer's clock, or connect it again in "
                "Settings → Browser)",
    "no_browser": "your computer ({device}) has no Chrome, Edge or Brave that Browser Link could start — the member "
                  "installs or repairs one there",
    "starting": "Chrome is still starting on your computer ({device}) — run the command again in a few seconds",
    "relay_refused": "Browser Link's relay refused this app's HyperC key — the member checks the login in Settings",
    "not_entitled": "Browser Link comes with Business Builder, and this HyperC account's plan does not include it — "
                    "running it again will not help; tell the member (their plan in Settings)",
    "unknown_device": "the relay no longer knows your computer ({device}) — the member connects it again in "
                      "Settings → Browser",
    "no_stream": "your computer ({device}) did not connect the session — run the command again",
    "key_mismatch": "your computer ({device}) answered with a key that does not match the paired one: the session "
                    "was ended — the member connects the computer again in Settings → Browser",
    "dropped": "the link to your computer ({device}) dropped — run the command again",
    "handoff_mode": "a hand-off is in_place or signin",
    "handoff_none": "no computer is connected to hand the page over on",
    "site_unnamed": "Browser Link opens a site on your computer ({device}) by its domain name or its IP address — "
                    "{host} is neither (a name without a dot, such as a machine on a local network): open the site by "
                    "its full name",
    "site_suffix": "Browser Link opens a site on your computer ({device}) by its own domain name — {host} is a public "
                   "suffix that many sites sit under (as gouv.fr or github.io): open the site by its full name",
    "no_psl": "Browser Link names no site on this app: its public suffix list did not load (a damaged install) — "
              "running it again will not help; tell the member the app needs repairing",
    "signing_in": "the member has control of this business's window on their computer ({device}): a sign-in there "
                  "without the robot — wait until they give it back (`hcb browser control`); do other work meanwhile",
    "open_first": "nothing of this business is open on your computer ({device}) yet: open the page first "
                  "(`hcb browser open URL`)",
    "eval_refused": "eval: on the member's own computer a robot never runs JavaScript of its own — its pages hold the "
                    "member's sign-ins (cookies, tokens in their storage). Read the page with `hcb browser text`, "
                    "`hcb browser elements` or `hcb browser shot`; nothing to retry",
    "blank_script": "Browser Link: robots run no script of their own in a blank tab Chrome made (about:blank); open "
                    "one of this business's sites in it first",
    "script_checking": "Browser Link is still checking this tab; try again in a moment",
    "shot_large": "{words} — `hcb browser shot` without --full takes only what the window shows",
    "print_closed": "the page opened a print preview on the member's computer and Browser Link closed it: printing is "
                    "the member's. If the page must be printed, hand it over: `hcb browser handoff --reason \"…\"`",
    "chooser_closed": "the page opened a file window on the member's computer and Browser Link closed it: a robot never "
                      "uses that window. Files go in with `hcb browser upload SELECTOR` (the file field, or the button "
                      "you just pressed), as far as the member allows it there: skills/browser-link.md. If they do not, "
                      "hand the page over: `hcb browser handoff --reason \"…\"`",
    "upload_link": "the link to the member's computer is not up now: run the command again in a moment",
    "upload_slow": "the member's computer did not answer in time (a slow connection, or it went to sleep): run the "
                   "command again later, with fewer or smaller files",
    "upload_old": "refused: Browser Link on the member's computer is a version that takes no files from robots. Tell the "
                  "member to update it there. Until then they add the files themselves: `hcb browser handoff --reason "
                  "\"…\"`",
    "upload_odd": "the member's computer did not take the file “{name}” as it was sent: run the command again",
    "upload_path": "“{path}” names no file of an allowed folder. Take it from `hcb browser files`: the folder's id, then the "
                   "path in it, like f1/lamps/front.jpg",
    "upload_folder": "“{folder}” is no folder of `hcb browser files`: name it by its id, like f1",
    "menu_download": "Download Browser Link",
    "menu_paired": "Browser Link",
    "menu_tip_none": "A small free program for your computer: a site that blocks HyperC's browsers opens in a "
                     "Chrome window there",
    "menu_tip_online": "Your computer ({device}) is online",
    "menu_tip_paused": "Browser Link is paused on your computer ({device})",
    "menu_tip_offline": "Your computer ({device}) is offline",
    "s_title": "Your computer (Browser Link)",
    "s_intro": "Browser Link is a small free program for your computer. A site that blocks HyperC's browsers opens "
               "in a Chrome window there: your internet address, the logins you make in that window, on your "
               "screen. You choose the sites it may open and you can pause it at any time.",
    "s_leaves": "What leaves your computer: the pages of the sites you allow, as the robots read them, the "
                "computer's name, system and program version, and the seconds since your last input. If you allow "
                "uploads: the names of the files in the folders you choose, and the files a robot puts into a page of "
                "those sites. Your passwords and all other files stay there, and so does your browser's cookie store: "
                "the app never reads or writes a cookie there, and the robots never run scripts of their own on your "
                "computer. A "
                "business's window there saves no passwords, addresses or cards, and keeps no sign-in to Chrome "
                "itself.",
    "s_download": "Download for {os}",
    "s_download_other": "Other systems",
    "s_pair": "Connect this computer",
    "s_pair_tip": "Opens Browser Link on this computer to pair it with this app",
    "s_code": "Or paste this code in Browser Link — it lasts 10 minutes",
    "s_pair_mac": "Show the pairing code",
    "s_pair_mac_tip": "On a Mac, paste the code in Browser Link: the program does not take the link yet",
    "s_code_mac": "Paste this code in Browser Link on this Mac — it lasts 10 minutes",
    "s_disconnect": "Disconnect",
    "s_disconnect_tip": "The computer can no longer be used by this app's robots until you connect it again",
    "s_online": "online",
    "s_paused": "paused",
    "s_offline": "offline since {since}",
    "s_offline_unknown": "offline",
    "s_none": "No computer is connected yet.",
    "s_first": "Use my computer before paid browsing",
    "s_first_tip": "A site that blocks HyperC's browsers opens on your computer before a residential IP is paid for",
    "s_when_off": "When my computer is off",
    "s_when_off_tip": "A site that moved to your computer after a bot check, while the computer is off",
    "s_off_paid": "use paid browsing",
    "s_off_wait": "wait for my computer",
    "s_offer": "Offer Browser Link when a site blocks HyperC",
    "s_offer_tip": "A question in Tasks when a site turns away HyperC's browsers",
    "s_sites": "Sites your computer opens",
    "s_allowed": "allowed",
    "s_denied": "refused",
    "s_uploads": "Files robots may upload",
    "s_uploads_hint": "You change this on your computer: open Browser Link, then Sites.",
    "u_ask": "Not decided yet. Your computer asks you when a robot wants to upload a file.",
    "u_off": "No files.",
    "u_all": "Every kind of file, from Business Builder and from your own folder on the computer.",
    "u_rules": "{types}, from {places}.",
    "u_nothing": "No files yet: no folder is chosen, and files from Business Builder are not allowed.",
    "u_no_type": "No files yet: no kind of file is chosen.",
    "u_any": "Every kind of file",
    "u_only": "Only {ext} files",
    "u_except": "Every kind of file but {ext}",
    "u_app": "Business Builder",
    "u_folder": "the folder {names} on the computer",
    "u_folders": "the folders {names} on the computer",
    "u_more": "{n} more",
    "s_unavailable": "Browser Link is not available from HyperC right now.",
    "s_no_psl": "Browser Link cannot be used until this app is repaired: its list of public suffixes "
                "(data/public_suffix_list.json) did not load, and without it no site can be named as your computer "
                "names it.",
    "s_seam": "Phase 0: the browser at HCB_BROWSER_LINK_CDP serves as the member's computer.",
    "pair_open": "Waiting for Browser Link on your computer…",
    "pair_paired": "Connected {device}",
    "pair_refused": "The computer's answer did not match this code, so it was disconnected. Make a new code and try "
                    "again.",
    "pair_expired": "The code expired — make a new one.",
    "pair_error": "Browser Link's relay did not answer — try again in a minute.",
    "disconnect_later": "Browser Link's relay did not answer, so {device} is still connected — try Disconnect again "
                        "in a minute.",
    "pair_too_many": "Too many pairings were opened for this account just now — try again in a minute.",
    "pair_not_entitled": "Browser Link comes with Business Builder, and this account's plan does not include it.",
    "pair_install_taken": "This Business Builder already connects computers for another HyperC account, so it cannot "
                          "connect one for this account. Sign in with that account, or ask HyperC support.",
    "line": "Your computer ({device}) — Browser Link",
    "line_waiting": "Waiting for your computer ({device})",
    "seam_device": "the browser at HCB_BROWSER_LINK_CDP",
    "agent": "Only the member connects or disconnects a computer and assigns sites to it, in Settings → Browser: "
             "{who} never does — tell the member what the robot needs and why.",
    "guest": "Only the owner of this app connects their computer to it.",
    "guest_on": "Only the owner of this app lets the robots use their own computer: you may switch it off, not on.",
    "window_theirs": "This browser is on the app owner's own computer (Browser Link): only they see it and use it.",
    "site_bad": "That is not a site Browser Link can open (http and https sites only, never a local address).",
    "site_choice": "A site's choice is member, only or off.",
    "site_later": "Sites are assigned to the computer once this app's browser ladder knows the member's computer.",
    "setting_offline": "When the computer is off: paid or wait.",
    "setting_agent_on": "{who} may switch Browser Link's settings off, never on — tell the member.",
    "offer_title_one": "{site} blocks HyperC's browsers — use your own computer? (free)",
    "offer_title_many": "{n} sites block HyperC's browsers — use your own computer? (free)",
    "offer_body": "These sites turned away the robots' browsers on HyperC's machines: {sites}. Browser Link is a "
                  "small program for your computer. The robots open such a site in a Chrome window there, with your "
                  "internet address and the logins you make in that window. You see the window, you choose the "
                  "sites it may open, and you can pause it at any time. It works while your computer is on. It is "
                  "free; a residential IP is billed per GB.",
    "offer_paid_line": "Until a computer is connected, {sites} open through a paid residential IP.",
    "offer_rate_line": "{site} limits how often it is asked. From your computer the limit applies to your own "
                       "address and account. The robots keep to the site's waiting time there as well.",
    "offer_site": "{site} ({business})",
    "offer_download": "Download Browser Link",
    "offer_download_tip": "Settings → Browser: download the program and connect this computer",
    "offer_paid": "Use a residential IP instead (paid)",
    "offer_later": "Not now",
    "offer_never": "Never offer this",
    "offer_connected": "Connected {device}",
    "offer_bell": "{site} blocks HyperC's browsers: your own computer can open it (Browser Link, free)",
    "check_orphan": "a Browser Link session is recorded as open with no live link",
    "check_orphan_fix": "ended in the record",
    "check_offer_paired": "the offer of Browser Link is open while a computer is connected",
    "check_offer_fix": "closed",
    "check_only": "sites are set to open only on the member's computer, and no computer is connected",
    "check_only_fix": "reported: the member connects a computer, or moves the sites in Settings → Browser",
    "check_only_asked": "reported, and the member is asked once (the offer of Browser Link)",
    "check_access": "a robot's question names a proxy, a residential IP, an unblocking service or another network "
                    "without `--access`: the member's own computer (free) is not among its options",
    "check_access_fix": "reported: the robot asks it again with `hcb ask --access SITE`",
    "offer_only_line": "{sites} open only on your computer and wait while none is connected.",
    "offer_offline_line": "Your computer ({device}) is connected but offline: while it is on, Browser Link opens "
                          "these sites there.",
    "offer_resume_steer": "The member connected their computer ({device}) to Browser Link: {sites} open there now. "
                          "Run the command that needed it again (`hcb browser open …`).",
    "front_resume_steer": "The member lets your tab come to the front of the business's window on their computer "
                          "({device}). Go on with what waited for it.",
    "front_no_steer": "The member keeps a tab of their own in front of yours in the business's window on their computer "
                      "({device}) until {until}. Go on without what needs a painted page there (`hcb browser open`, "
                      "`text`, `elements` work); after that you may try it again.",
    "front_over_steer": "The tab of the member's own that was in front of yours on their computer no longer waits for "
                        "their answer. Run the command that needed it again.",
    "general_over": "(put away by the app: the robot waited for Browser Link, and goes on now)",
    "offer_answered_steer": "The member answered the offer of Browser Link for {sites}: “{answer}”. Go on without "
                            "their computer: another route for those sites (a paid one only as Settings allow).",
    "rate_title": "{site} limits how often it is asked — open it on your own computer instead? (free)",
    "s_sites_none": "No site needs your computer yet. A site that blocks HyperC's browsers is listed here.",
    "s_site_move": "Move here",
    "s_site_move_tip": "This site opens on your computer from now on (Browser Link, free), before any paid browsing",
    "s_site_only": "Only on my computer",
    "s_site_only_tip": "This site never opens through paid browsing: it waits while your computer is off",
    "s_site_off": "Back to HyperC's browsers",
    "s_site_off_tip": "This site opens on HyperC's side again (this machine's browser, then the cloud)",
    "s_site_member": "opens on your computer",
    "s_site_only_line": "only on your computer",
    "s_site_residential": "opens through a paid residential IP",
    "s_site_cloud": "opens in the cloud browser",
    "s_site_local": "blocks HyperC's browsers",
    "s_site_limited": "it limits how often it is asked: the robots wait for its time",
    "s_site_said": "{site}: {line}",
    "s_open": "Open Browser Link",
    "s_open_tip": "Opens the pairing in Browser Link on this computer (installed first: Download)",
    "s_copy": "Copy",
    "s_copied": "Copied",
    "s_disconnect_confirm": "Disconnect {device}? The robots can no longer use it until you connect it again; its "
                            "sites wait or open through paid browsing as Settings say.",
    "s_version": "Browser Link {version}",
    "b_offer": "{sites} turned away HyperC's browsers for this business. Browser Link opens such a site in a Chrome "
               "window on your own computer: free, with your internet address and your logins.",
    "b_offer_button": "Download Browser Link",
    "instead": "Do it on my computer instead",
    "instead_tip": "Browser Link (free): the page opens in a Chrome window on your own computer, where you do this step "
                   "yourself",
    "wait_pending": "{site} waits for you to allow it on your computer ({device})",
    "wait_computer": "Waiting for your computer ({device})",
    "wait_front": "Waiting for you: a tab of yours is in front of the robot's on your computer ({device})",
    "bell_pending": "“{name}”: {site} waits for you to allow it in Browser Link on your computer",
    "robot_ready": "The member's own computer ({device}) is connected (Browser Link) and online. A site that shows a "
                   "bot check on HyperC's browsers moves there by itself, before anything paid. {rung_line}",
    "robot_offline": "The member's computer ({device}) is connected but cannot take the browser now ({why}). Sites that "
                     "need it wait (exit 75 with its code): try next round, never a paid route instead.",
    "robot_chosen_local": "This business's browser is set to this machine (its Settings tab), so the member's computer "
                          "({device}) is not used for it — ask the member if it should be (`hcb ask --access SITE`).",
    "robot_rung_member": "{site} opens there now.",
    "robot_rung_other": "{site} opens on HyperC's side now ({rung}); to move it to the member's computer, ask them: "
                        "`hcb ask --access {site} \"…\"` — never move it yourself.",
    "robot_asked": "The member is asked whether to use their own computer for {site} (question #{id} in Tasks, free). "
                   "Go on with other work. If nothing can go on without {site}, end with `hcb blocked --reason "
                   "need_user`: you are resumed when they connect their computer. Never propose a residential IP, a "
                   "proxy or unblocking service, another network, or a paid plan to reach it.",
    "robot_asked_rate": "The member is asked whether to use their own computer for {site}, with the site's warning "
                        "(question #{id}). Until they answer, keep to the site's waiting time (`retry_at`): never "
                        "another browser, address or loop.",
    "robot_silent": "The member is not asked again now ({why}). Go on with other routes for {site}; never propose a "
                    "residential IP, a proxy or another network yourself.",
    "silent_off": "they switched the offer off in Settings",
    "silent_never": "they said never to offer it",
    "silent_declined": "they chose paid browsing for this site",
    "silent_snoozed": "they said not now",
    "silent_paired": "their computer is connected and online",
    "silent_rate_limited": "a rate limit by itself never offers it",
    "silent_robot_cap": "this business named enough new sites for today",
    "robot_state": "Browser Link: paired {paired}, online {online}.",
    "robot_no_site": "Name the site: `hcb browser link --site SITE --reason \"…\"`.",
    "robot_rate_no_site": "--rate-limited needs the site that answered 429 (`--site SITE`).",
    "robot_off": "Browser Link is switched off on this app: there is no member's computer to offer.",
    "robot_unavailable": "Browser Link is not available from HyperC right now: there is no member's computer to "
                         "offer — go on with other routes; never propose a residential IP, a proxy or another network "
                         "yourself.",
    "robot_refused_pay": "the payment robot never asks for the member's computer",
    "denied_kept": "{words} — the computer is not asked for {site} again until {until}",
    "access_use": "Use my computer (free)",
    "access_keep": "Keep to the site's waiting time",
    "access_combo": "--access is a question of its own: not with --vault, --outcomes, --applicability, --proposal, "
                    "--menu or --portfolio",
    "access_site": "--access needs the site the question is about (booth.pm, or its address; never a local address)",
    "access_option": "leave out an option like “{option}”: the app adds “Use my computer (free)” itself, first",
    "access_hint": " Reaching a site that blocks HyperC's browsers is asked with `hcb ask --access SITE`: the member's "
                   "own computer (free, Browser Link) comes first among the options — never propose a proxy, a "
                   "residential IP, an unblocking service or another network instead.",
    "access_download_tip": "Settings → Browser: download Browser Link and connect this computer (free)",
    "access_rate_body": "{site} limits how often it is asked. From your computer the limit applies to your own address "
                        "and account. The robots keep to the site's waiting time there as well.",
    "fetch_member": "{site} opens on the member's own computer (Browser Link), where the robots' browser reads it: "
                    "`hcb browser open {url}` — it was not sent to the paid unblocking service.",
    "fetch_unlock_skipped": "unlock: not tried — {site} opens on the member's own computer (Browser Link)",
    "fetch_waits": "{site} opens only on the member's own computer (Browser Link), which cannot take it now ({why}): "
                   "it waits for that computer and is never sent to the paid unblocking service — run "
                   "`hcb browser open {url}` next round (exit 75 until the computer is back)",
    "fetch_only": "{site} opens only on the member's own computer (Browser Link) and is never sent to the paid "
                  "unblocking service; this job does not use the browser — say in the report that the page was not read",
    "fetch_unlock_waits": "unlock: not tried — {site} waits for the member's own computer (Browser Link)",
}

ACCESS_CATEGORY = "browser_access"


class Unavailable(browser.Temporary):
    code = "member_offline"
    retry_at = 0.0

    def __init__(self, msg: str = "", code: str | None = None, retry_at: float = 0.0):
        super().__init__(msg)
        if code:
            self.code = code
        if retry_at:
            self.retry_at = float(retry_at)


class Refused(ValueError):
    """The member refused this site on their computer (link_denied), or a command opened nothing there yet to name a site for (link_no_site): not a temporary failure, never retried as it is."""
    code = "link_denied"

    def __init__(self, msg: str = "", code: str | None = None):
        super().__init__(msg)
        if code:
            self.code = code


LinkRefused = Refused


class RelayError(Exception):

    def __init__(self, status: int, code: str, message: str = "", retry_after: float = 0.0):
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _retry_after(raw: Any) -> float:
    """A Retry-After header in seconds (the relay sends whole seconds), 0 for none or one this app does not read."""
    try:
        v = float(str(raw or "").strip())
    except ValueError:
        return 0.0
    return min(v, 3600.0) if v == v and v > 0 else 0.0


def _wait_words(seconds: float) -> str:
    s = int(seconds + 0.999)
    return f"{s} s" if s < 60 else "a minute" if s < 120 else f"{s // 60} minutes"


_lock = threading.RLock()
_key_lock = threading.Lock()
_key: dict[str, bytes] = {}
_disc: dict[str, Any] = {"at": 0.0, "url": "", "min_version": "", "why": "", "probing": False, "loaded": False,
                         "last_url": ""}
_plan: dict[str, Any] = {"no": False, "at": 0.0, "loaded": False}
_devices: list[dict] | None = None
_presence: dict[str, dict] = {}
_sites: dict[str, dict] | None = None
_pair: dict[str, Any] = {}
_held: list[dict] = []
_links: dict[str, "_Link"] = {}
_blocked: dict[str, dict] = {}
_blocked_hist: dict[str, list[dict]] = {}
_closed_notes: dict[str, list[dict]] = {}
_hooks: dict[str, list[Callable]] = {"paired": [], "give_back": [], "takeover": [], "sites": [], "revoked": [],
                                     "blocked": [], "session_closed": []}
_ev: dict[str, Any] = {"gen": 0, "thread": None, "stop": threading.Event(), "cursor": None, "devices_at": 0.0,
                       "fails": 0, "saved": (None, 0.0)}
_nonces = N.NonceCache()
_refused_notes: list[dict] = []
_old_secrets: list[str] = []
_closed: dict[str, tuple[str, float]] = {}
_connector_box: list["_Connector"] = []


def _log(text: str) -> None:
    print(f"[browser-link] {text}", flush=True)


def on(event: str, fn: Callable) -> None:
    """Call `fn` on paired(device) · give_back(bid) · takeover(bid) · sites(bid, allowed, denied) · revoked(device_id) · blocked(bid, info) · session_closed(session_id, reason)."""
    with _lock:
        if fn not in _hooks[event]:
            _hooks[event].append(fn)


def off(event: str, fn: Callable) -> None:
    with _lock:
        if fn in _hooks.get(event, []):
            _hooks[event].remove(fn)


def _fire(event: str, *args: Any) -> None:
    with _lock:
        fns = list(_hooks.get(event, []))
    for fn in fns:
        try:
            fn(*args)
        except Exception as e:
            _log(f"a {event} listener failed: {type(e).__name__}")


def _changed() -> None:
    try:
        events.state(None, "browser_link")
    except Exception:
        pass



def _env_on() -> bool:
    return (os.environ.get(ENABLED_ENV) or "").strip().lower() not in ("off", "0", "false", "no")


def setting(key: str) -> Any:
    try:
        v = db.get_setting(key, DEFAULTS[key])
    except Exception:
        v = DEFAULTS[key]
    if key in BOOL_SETTINGS:
        return v if isinstance(v, bool) else DEFAULTS[key]
    return v if v in OFFLINE_CHOICES else DEFAULTS[key]


def enabled() -> bool:
    return _env_on() and bool(setting("browser_link"))


def offered() -> bool:
    """Browser Link can be offered to the member now: enabled, and HyperC's hub offers the relay (its last answer — `relay` never waits; a hub that did not answer keeps it) or the phase-0 seam."""
    return enabled() and bool(_seam() or (relay() and not not_entitled()))


def available() -> bool:
    """A site or a business can be set to the member's own computer: Browser Link is offered, or a computer is connected already (a hub that stops offering it for a while changes nothing for them)."""
    return enabled() and (offered() or bool(device_for("")))


def unavailable_words() -> str:
    """Why the member's choice of their computer is refused while it is not `available`."""
    return WORDS["off"] if not enabled() else WORDS["pair_not_entitled"] if not_entitled() else WORDS["s_unavailable"]


def not_entitled() -> bool:
    with _lock:
        if not _plan["loaded"]:
            _plan["loaded"] = True
            try:
                kept = db.get_setting(PLAN_SETTING, None)
            except Exception:
                kept = None
            if isinstance(kept, dict) and kept.get("no"):
                _plan.update(no=True, at=float(kept.get("at") or 0))
        return bool(_plan["no"])


def _plan_answer(no: bool) -> None:
    was = not_entitled()
    with _lock:
        _plan.update(no=no, at=time.time())
    if was == no:
        return
    try:
        db.set_setting(PLAN_SETTING, {"no": no, "at": time.time()})
    except Exception:
        pass
    _log("the relay says this account's plan " + ("does not include Business Builder" if no else "includes it again"))
    _changed()


def check_setting(key: str, value: Any, who: dict) -> Any:
    if key == "browser_link_offline":
        if value not in OFFLINE_CHOICES:
            raise HTTPException(422, WORDS["setting_offline"])
        looser = value != "wait" and setting(key) != value
    else:
        looser = key in BOOL_SETTINGS and value is True and setting(key) is not True
    if looser and who.get("agent"):
        raise HTTPException(403, WORDS["setting_agent_on"].format(who=_cap(who.get("label"))))
    if looser:
        refuse_guest(who)
    return value


def _cap(label: Any) -> str:
    s = str(label or "an agent")
    return s[:1].upper() + s[1:]


def _seam() -> str:
    return (os.environ.get(CDP_ENV) or "").strip()



def key_file():
    return config.HOME / "browser-link" / "install.key"


def install_key() -> bytes:
    with _key_lock:
        p = key_file()
        if _key.get("path") == str(p).encode():
            return _key["priv"]
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raw = b""
        if not raw:
            p.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(p.parent, 0o700)
            except OSError:
                pass
            priv, _ = N.keypair()
            try:
                fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                raw = p.read_bytes()
            else:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(priv)
                raw = priv
        if len(raw) != 32:
            raise RuntimeError(f"Browser Link's install key ({p}) is not 32 bytes — move it away to make a new one, "
                               "then connect each computer again in Settings → Browser (a computer whose Browser "
                               "Link program is older keeps refusing this app's earlier businesses until it is "
                               "updated)")
        if (p.stat().st_mode & 0o777) != 0o600:
            os.chmod(p, 0o600)
        _key.update(path=str(p).encode(), priv=raw)
        return raw


def install_pub() -> bytes:
    return N.public_key(install_key())


def install() -> str:
    """The install id the hub knows this install by (cloud_browser sends the same X-HCB-Install)."""
    return cloud_browser._install()


def _p34_key() -> str:
    return cloud_browser._p34_key()



db.register_schema("""
CREATE TABLE IF NOT EXISTS browser_link_devices (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  os TEXT NOT NULL DEFAULT '',
  arch TEXT NOT NULL DEFAULT '',
  version TEXT NOT NULL DEFAULT '',
  pubkey TEXT NOT NULL,
  paired_at REAL NOT NULL,
  last_seen_at REAL,
  revoked_at REAL
);
CREATE TABLE IF NOT EXISTS browser_link_sessions (
  id TEXT PRIMARY KEY,
  business_id TEXT,
  device_id TEXT,
  site TEXT NOT NULL DEFAULT '',
  started_at REAL NOT NULL,
  stopped_at REAL,
  stop_reason TEXT,
  bytes_up INTEGER NOT NULL DEFAULT 0,
  bytes_down INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS browser_link_sessions_started ON browser_link_sessions(started_at);
""")


def _device_rows() -> list[dict]:
    global _devices
    with _lock:
        if _devices is None:
            try:
                _devices = db.q("SELECT * FROM browser_link_devices ORDER BY paired_at DESC")
            except Exception:
                return []
        return [dict(r) for r in _devices]


def _devices_changed() -> None:
    global _devices
    with _lock:
        _devices = None


def _row(device_id: str) -> dict | None:
    return next((r for r in _device_rows() if r["id"] == device_id), None)


def _clean(text: Any, n: int = 64) -> str:
    return _CTRL.sub("", str(text or ""))[:n].strip()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ts(v: Any) -> float:
    """A relay time (Unix seconds, or an ISO string) as Unix seconds; 0 for none."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str) and v:
        try:
            return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _since(ts: float | None) -> str:
    if not ts:
        return ""
    fmt = "%H:%M" if time.time() - ts < 20 * 3600 else "%Y-%m-%d %H:%M"
    return time.strftime(fmt, time.localtime(ts))


def _presence_of(device_id: str) -> dict:
    with _lock:
        p = dict(_presence.get(device_id) or {})
    if p.get("answer") and time.time() - float(p.get("at") or 0) > ANSWER_TRUST_S:
        p["known"] = False
    out = {"known": bool(p.get("known")), "online": bool(p.get("online")), "paused": bool(p.get("paused")),
           "idle_s": p.get("idle_s"), "last_seen": p.get("last_seen") or None}
    if isinstance(out["idle_s"], (int, float)):
        base = float(p.get("idle_at") or p.get("at") or time.time())
        out["idle_s"] = float(out["idle_s"]) + max(0.0, time.time() - base)
    return out


def _view(row: dict) -> dict:
    pr = _presence_of(row["id"])
    return {"id": row["id"], "name": row["name"], "os": row["os"], "arch": row["arch"], "version": row["version"],
            "paired_at": _iso(row["paired_at"]), "revoked_at": _iso(row.get("revoked_at")),
            "online": pr["online"], "paused": pr["paused"], "idle_s": pr["idle_s"],
            "last_seen": _iso(pr["last_seen"] or row.get("last_seen_at")), "presence_known": pr["known"]}


def devices(include_revoked: bool = False) -> list[dict]:
    """The paired computers (newest first) with their cached presence {online, paused, idle_s, last_seen}."""
    _ensure_events()
    return [_view(r) for r in _device_rows() if include_revoked or not r.get("revoked_at")]


def device_for(bid: str) -> dict | None:
    """The computer that serves this business — v1: the newest paired one that is not revoked."""
    for r in _device_rows():
        if not r.get("revoked_at"):
            _ensure_events()
            return _view(r)
    return None


def _chosen_local(bid: str) -> bool:
    try:
        return cloud_browser.chosen(bid) == "local"
    except Exception:
        return False


def why_not(bid: str) -> str:
    if not enabled():
        return "off"
    if _seam():
        return "chosen_local" if _chosen_local(bid) else ""
    if not relay():
        return "not_entitled" if not_entitled() else "no_relay"
    if psl.error():
        return "no_psl"
    if not_entitled():
        return "not_entitled"
    dev = device_for(bid)
    if not dev:
        return "not_paired"
    if not dev["online"]:
        return "offline"
    if dev["paused"]:
        return "paused"
    if _chosen_local(bid):
        return "chosen_local"
    return ""


def usable(bid: str) -> bool:
    return why_not(bid) == ""


def recent_input(bid: str, within_s: float) -> bool:
    dev = device_for(bid)
    return bool(dev and dev["presence_known"] and dev["online"] and isinstance(dev["idle_s"], (int, float))
                and dev["idle_s"] <= within_s)


def away(bid: str, within_s: float) -> bool:
    """The member is known to be away from the computer that serves this business: its presence known, online, and idle longer than `within_s`."""
    dev = device_for(bid)
    return bool(dev and dev["presence_known"] and dev["online"] and isinstance(dev["idle_s"], (int, float))
                and dev["idle_s"] > within_s)


def idle_unknown(bid: str) -> bool:
    """The computer that serves this business is there and cannot tell how long its member has been idle (the program's IdleUnknown: a desktop with no idle service)."""
    dev = device_for(bid)
    return bool(dev and dev["presence_known"] and dev["online"] and not isinstance(dev["idle_s"], (int, float)))


def _set_presence(device_id: str, answer: bool = False, idle_at: float | None = None, **kv: Any) -> None:
    with _lock:
        p = _presence.setdefault(device_id, {})
        was = (p.get("known"), p.get("online"), p.get("paused"))
        now = time.time()
        p.update(kv, known=True, at=now, answer=answer)
        if "idle_s" in kv:
            p["idle_at"] = min(now, idle_at) if idle_at else now
        now_ = (p.get("known"), p.get("online"), p.get("paused"))
        if was != now_:
            p["epoch"] = int(p.get("epoch") or 0) + 1
    if was != now_:
        _changed()


def presence_epoch(device_id: str) -> int:
    """How often this computer's presence changed (known, online, paused): what was learned of a start it did not finish holds only until the next change (browser.member_failed)."""
    with _lock:
        return int((_presence.get(device_id) or {}).get("epoch") or 0)


def _forget_presence() -> None:
    with _lock:
        for p in _presence.values():
            p["known"] = False
        _ev["devices_at"] = 0.0



def _env_relay() -> str:
    return (os.environ.get(RELAY_ENV) or "").strip().rstrip("/")


def relay() -> dict:
    env = _env_relay()
    if env:
        return {"url": env, "min_version": ""}
    st = _discovery(wait=False)
    return {"url": st["url"], "min_version": st["min_version"]} if st["url"] else {}


def _relay_url(wait: bool = False) -> str:
    return _env_relay() or _discovery(wait=wait)["url"]


def _discovery(wait: bool) -> dict:
    with _lock:
        if not _disc["loaded"]:
            _disc["loaded"] = True
            try:
                kept = db.get_setting(DISCOVERY_SETTING, None)
            except Exception:
                kept = None
            if isinstance(kept, dict):
                _disc.update(url=str(kept.get("url") or ""), min_version=str(kept.get("min_version") or ""),
                             why=str(kept.get("why") or ""), at=0.0,
                             last_url=str(kept.get("last_url") or kept.get("url") or ""))
        st = dict(_disc)
        fresh = time.time() - st["at"] < (DISCOVERY_RETRY_S if not st["url"] and st["why"] in
                                          ("not_entitled", "not_offered") else DISCOVERY_S)
        go = not fresh and not st["probing"]
        if go and not wait:
            _disc["probing"] = True
    if fresh:
        return st
    if wait:
        _probe()
        with _lock:
            return dict(_disc)
    if go:
        threading.Thread(target=_probe, daemon=True, name="browser-link-relay").start()
    return st


def discovery_changed() -> None:
    with _lock:
        _disc["at"] = 0.0


def _probe() -> None:
    """GET {HUB_URL}/v1/browser (`link`) and GET {HUB_URL}/health (`features.browser_link`): the relay while both say so."""
    k = _p34_key()
    url, minv, why, answered = "", "", "", True
    if not k:
        why = "no_p34_key"
    else:
        h = {"Authorization": f"Bearer {k}", "User-Agent": config.USER_AGENT, "X-HCB-Install": install(),
             "X-HCB-Source": "browser"}
        try:
            r1 = httpx.get(f"{config.HUB_URL}/v1/browser", headers=h, timeout=HTTP_TIMEOUT_S)
            r2 = httpx.get(f"{config.HUB_URL}/health", headers={"User-Agent": config.USER_AGENT},
                           timeout=HTTP_TIMEOUT_S)
        except httpx.HTTPError:
            r1 = r2 = None
        if r1 is None or r2 is None or r1.status_code >= 500 or r2.status_code >= 500:
            answered = False
        else:
            b1 = _json(r1) if r1.status_code == 200 else {}
            link = b1.get("link")
            refused = str(b1.get("link_refused") or (link.get("refused") if isinstance(link, dict) else "") or "")
            feat = (_json(r2).get("features") or {}) if r2.status_code == 200 else {}
            if isinstance(link, dict) and str(link.get("url") or "").startswith(("http://", "https://")) and \
                    isinstance(feat, dict) and feat.get("browser_link"):
                url, minv = str(link["url"]).rstrip("/"), str(link.get("min_version") or "")
            else:
                why = "hub_auth" if r1.status_code in (401, 403) else \
                    "not_entitled" if refused == "not_entitled" else "not_offered"
    now = time.time()
    with _lock:
        _disc["probing"] = False
        if not answered:
            _disc["at"] = now - DISCOVERY_S + DISCOVERY_RETRY_S
            return
        flipped = _disc["url"] != url
        _disc.update(at=now, url=url, min_version=minv, why=why, last_url=url or _disc.get("last_url") or "")
        keep = {"url": url, "min_version": minv, "why": why, "at": now, "last_url": _disc["last_url"]}
    try:
        db.set_setting(DISCOVERY_SETTING, keep)
    except Exception:
        pass
    if flipped:
        _log("the relay is " + ("offered by the hub" if url else f"not offered ({why})"))
        _changed()
    if why == "not_entitled" and not _env_relay():
        _plan_answer(True)
    if not _env_relay():
        _send_revokes()
    if url and not_entitled() and not _env_relay():
        try:
            _call("GET", "/devices")
        except RelayError:
            pass


def _json(r: httpx.Response) -> dict:
    try:
        b = r.json()
    except ValueError:
        return {}
    return b if isinstance(b, dict) else {}



def _headers() -> dict:
    k = _p34_key()
    if not k:
        raise RelayError(0, "no_p34_key")
    return {"Authorization": f"Bearer {k}", "X-HCB-Install": install(), "User-Agent": config.USER_AGENT,
            "Content-Type": "application/json"}


def _err_code(data: dict) -> tuple[str, str]:
    e = data.get("error")
    if isinstance(e, dict):
        return str(e.get("code") or e.get("type") or ""), str(e.get("message") or "")
    if isinstance(e, str):
        return e, ""
    return "", ""


def _call(method: str, path: str, *, body: dict | None = None, params: dict | None = None,
          timeout: float | None = None, wait: bool = False, meta: dict | None = None,
          base: str | None = None, plan: bool = True) -> tuple[int, dict]:
    """One call to the relay → (status, JSON body); RelayError for a refusal (4xx/5xx) or no answer."""
    base = base if base is not None else _relay_url(wait=wait)
    if not base:
        raise RelayError(0, "no_relay")
    try:
        r = httpx.request(method, f"{base}/v1{path}", headers=_headers(), json=body, params=params,
                          timeout=timeout or HTTP_TIMEOUT_S)
    except httpx.HTTPError as e:
        raise RelayError(0, "unreachable", type(e).__name__) from None
    data = _json(r) if r.content else {}
    if meta is not None:
        meta["retry_after"] = _retry_after(r.headers.get("retry-after"))
    if r.status_code >= 400:
        code, msg = _err_code(data)
        if r.status_code == 403 and code == "not_entitled":
            _plan_answer(True)
        raise RelayError(r.status_code, code or f"http_{r.status_code}", msg,
                         _retry_after(r.headers.get("retry-after")))
    if plan and not_entitled():
        _plan_answer(False)
    return r.status_code, data


def _ws_base(base: str) -> str:
    return "wss://" + base[len("https://"):] if base.startswith("https://") else "ws://" + base[len("http://"):]



def pair_open() -> dict:
    if not enabled():
        raise Unavailable(WORDS["off"])
    if psl.error():
        raise Unavailable(WORDS["s_no_psl"])
    if not _env_relay():
        with _lock:
            if not _disc["url"]:
                _disc["at"] = 0.0
    base = _relay_url(wait=True)
    if not base:
        raise Unavailable(WORDS["pair_not_entitled"] if not_entitled() else WORDS["no_relay"])
    secret = N.new_secret()
    pid = N.pair_id(secret)
    inst = install()
    mac = N.app_mac(secret, pid, install_pub(), inst)
    cursor = None
    try:
        _, d = _call("GET", "/events")
        cursor = d.get("cursor") if isinstance(d.get("cursor"), int) else None
    except RelayError:
        pass
    try:
        _, data = _call("POST", "/pairings", body={"pair_id": pid, "app_pub": N.b64u(install_pub()),
                                                   "app_mac": N.b64u(mac)}, wait=True)
    except RelayError as e:
        raise Unavailable(WORDS["pair_not_entitled"] if e.code == "not_entitled" else
                          WORDS["pair_install_taken"] if e.code == "install_taken" else
                          WORDS["relay_refused"] if e.status in (401, 403) else
                          WORDS["pair_too_many"] if e.code == "too_many_pairings" else WORDS["pair_error"]) from None
    expires = _ts(data.get("expires_at")) or time.time() + PAIR_S
    with _lock:
        gen = int(_pair.get("gen") or 0) + 1
        _pair.clear()
        _held.clear()
        _pair.update(gen=gen, secret=secret, pair_id=pid, expires_at=expires, state="open",
                     account_name=_clean(data.get("account_name")), device=None, link=N.link(secret, base),
                     code=N.code(secret), cursor=cursor)
        out = {"link": _pair["link"], "code": _pair["code"], "expires_at": _iso(expires), "pair_id": pid,
               "account_name": _pair["account_name"]}
    threading.Thread(target=_pair_poll, args=(gen,), daemon=True, name="browser-link-pair").start()
    _changed()
    return out


def pair_state() -> dict:
    with _lock:
        p = dict(_pair)
    st = p.get("state") or "none"
    if st == "open" and time.time() > float(p.get("expires_at") or 0):
        st = "expired"
    dev = p.get("device") or {}
    words = {"open": WORDS["pair_open"], "paired": WORDS["pair_paired"].format(device=dev.get("name") or ""),
             "refused": WORDS["pair_refused"], "expired": WORDS["pair_expired"],
             "error": WORDS["pair_error"]}.get(st, "")
    return {"state": st, "pair_id": p.get("pair_id") or "", "expires_at": _iso(p.get("expires_at")),
            "device": ({k: dev.get(k) for k in ("id", "name", "os")} if dev else None), "words": words}


def _pair_poll(gen: int) -> None:
    backoff = 1.0
    gap = EARLY_GAP_S
    while True:
        with _lock:
            if _pair.get("gen") != gen or _pair.get("state") != "open":
                return
            pid, expires = _pair["pair_id"], float(_pair["expires_at"])
        if time.time() > expires + 5:
            _pair_end(gen, "expired")
            return
        t0 = time.monotonic()
        meta: dict = {}
        try:
            _, data = _call("GET", f"/pairings/{pid}", params={"wait": PAIR_WAIT_S}, timeout=PAIR_WAIT_S + 10,
                            meta=meta)
        except RelayError as e:
            if e.status == 404 and e.code == "not_found":
                _pair_end(gen, "expired")
                return
            time.sleep(max(backoff, min(e.retry_after, 30.0)))
            backoff = min(backoff * 2, 30.0)
            continue
        backoff = 1.0
        st = data.get("state")
        if st == "open" and (meta.get("retry_after") or time.monotonic() - t0 < min(1.0, PAIR_WAIT_S / 2)):
            time.sleep(_early_gap(gap, meta))
            gap = min(gap * 2, EARLY_GAP_MAX_S)
        else:
            gap = EARLY_GAP_S
        if st == "claimed":
            _pin(gen, data.get("device") if isinstance(data.get("device"), dict) else {})
            return
        if st == "expired":
            _pair_end(gen, "expired")
            return


def _pair_end(gen: int, state: str, device: dict | None = None) -> None:
    with _lock:
        if _pair.get("gen") != gen:
            return
        _pair.update(state=state, device=device, secret=b"", link="", code="")
    _changed()


def _pin(gen: int, dev: dict) -> None:
    with _lock:
        if _pair.get("gen") != gen:
            return
        secret, pid, cursor = _pair["secret"], _pair["pair_id"], _pair.get("cursor")
    did = str(dev.get("device_id") or "")
    name, os_, arch, ver = (str(dev.get(k) or "") for k in ("name", "os", "arch", "version"))
    try:
        pub = N.unb64u(dev.get("device_pub") or "")
    except ValueError:
        pub = b""
    good = bool(_DEVICE_ID.match(did)) and len(pub) == 32 and \
        N.mac_ok(N.device_mac(secret, pid, pub, name, os_, arch, ver), dev.get("mac") or "")
    if not good:
        _log(f"a pairing claim did not match the code: device {did[:24]} revoked")
        if _DEVICE_ID.match(did):
            try:
                _call("DELETE", f"/devices/{did}")
            except RelayError:
                pass
        _held_notes(did)
        _pair_end(gen, "refused")
        return
    now = time.time()
    db.x("INSERT INTO browser_link_devices(id, name, os, arch, version, pubkey, paired_at, last_seen_at, revoked_at) "
         "VALUES(?,?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET name=excluded.name, os=excluded.os, "
         "arch=excluded.arch, version=excluded.version, pubkey=excluded.pubkey, paired_at=excluded.paired_at, "
         "revoked_at=NULL",
         (did, _clean(name), _clean(os_, 32), _clean(arch, 32), _clean(ver, 32), N.b64u(pub), now, now))
    _devices_changed()
    for old in _device_rows():
        if old["id"] == did or old["pubkey"] != N.b64u(pub):
            continue
        if not old.get("revoked_at"):
            _move_sites(old["id"], did)
            _revoked(old["id"], "replaced")
            threading.Thread(target=_delete_device, args=(old["id"],), daemon=True, name="browser-link-revoke").start()
        elif now - float(old["revoked_at"] or 0) <= PAIR_S + 60:
            _move_sites(old["id"], did)
    _drop_revoked_sites()
    for h in _held_notes(did):
        try:
            note_received(did, h["note"])
        except Exception as e:
            _log(f"a held note was not taken: {type(e).__name__}")
    view = {"id": did, "name": _clean(name), "os": _clean(os_, 32)}
    _pair_end(gen, "paired", view)
    _log(f"paired device {did}")
    _journal(did, None, "paired")
    with _ev_lock():
        _ev["devices_at"] = 0.0
    _ensure_events(cursor)
    try:
        close_offer(WORDS["offer_connected"].format(device=view["name"]))
    except Exception as e:
        _log(f"the offer was not closed: {type(e).__name__}")
    _fire("paired", view)


def _held_notes(device_id: str) -> list[dict]:
    """The notes held for this computer (taken out of the list), oldest first."""
    with _lock:
        mine = [h for h in _held if h["device_id"] == device_id]
        _held[:] = [h for h in _held if h["device_id"] != device_id]
    return mine


def _delete_device(device_id: str) -> None:
    try:
        _call("DELETE", f"/devices/{device_id}")
    except RelayError:
        pass


def _journal(obj_id: str, frm: Any, to: Any, why: str = "") -> None:
    try:
        db.journal_record("browser_link", obj_id, frm, to, why=why)
    except Exception:
        pass


def disconnect(device_id: str) -> None:
    """Revoke a paired computer: its token dies at the relay, its sessions end, and this app forgets its key."""
    row = _row(device_id)
    if not row:
        raise KeyError(device_id)
    base = _revoke_base(wait=True)
    fallback = bool(base) and not _relay_url(wait=False)
    try:
        _call("DELETE", f"/devices/{device_id}", base=base, plan=False)
    except RelayError as e:
        later = not fallback and ((e.status == 0 and (e.code == "unreachable" or (e.code == "no_relay" and
                                                                                    not not_entitled()))) or
                                  e.status == 429 or e.status >= 500)
        if later:
            _log(f"the relay did not take the disconnect of {device_id} ({e.status} {e.code}) — still paired")
            raise Unavailable(WORDS["disconnect_later"].format(device=row.get("name") or "the computer"),
                              retry_at=time.time() + e.retry_after if e.retry_after else 0.0) from None
        if not (e.status == 404 and e.code == "not_found"):
            _log(f"the relay did not take the disconnect of {device_id} ({e.status} {e.code}) — revoked here, "
                 "sent again when the relay answers")
            _revoke_later(device_id)
    _revoked(device_id, "app")


def _revoke_later(device_id: str) -> None:
    with _lock:
        try:
            v = dict(db.get_setting(REVOKES_SETTING, {}) or {})
        except Exception:
            v = {}
        v[device_id] = time.time()
        try:
            db.set_setting(REVOKES_SETTING, v)
        except Exception:
            pass


def _revoke_base(wait: bool = False) -> str:
    url = _relay_url(wait=wait)
    if url or _env_relay() or not not_entitled():
        return url
    with _lock:
        return str(_disc.get("last_url") or "")


def _send_revokes() -> None:
    try:
        v = dict(db.get_setting(REVOKES_SETTING, {}) or {})
    except Exception:
        return
    if not v:
        return
    base = _revoke_base()
    done = []
    for did, at in v.items():
        if time.time() - float(at or 0) > REVOKE_KEEP_S:
            done.append(did)
            continue
        try:
            _call("DELETE", f"/devices/{did}", base=base, plan=False)
        except RelayError as e:
            if e.status == 404 and e.code == "not_found":
                done.append(did)
            continue
        done.append(did)
        _log(f"the relay took the disconnect of {did} at last")
    if done:
        with _lock:
            try:
                cur = dict(db.get_setting(REVOKES_SETTING, {}) or {})
                for did in done:
                    cur.pop(did, None)
                db.set_setting(REVOKES_SETTING, cur)
            except Exception:
                pass


def _revoked(device_id: str, by: str) -> None:
    with _lock:
        row = _row(device_id)
        if not row or row.get("revoked_at"):
            return
        db.x("UPDATE browser_link_devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
             (time.time(), device_id))
        _devices_changed()
        _presence.pop(device_id, None)
        mine = [s for s, ln in _links.items() if ln.device_id == device_id]
    if by != "device":
        _drop_sites_of(device_id)
    for sid in mine:
        stop(sid, "revoked")
    _journal(device_id, "paired", "revoked", why=by)
    _log(f"device {device_id} revoked ({by})")
    _changed()
    _fire("revoked", device_id)



def _ev_lock() -> threading.RLock:
    return _lock


def warm() -> None:
    if enabled() and not _seam():
        relay()
        _ensure_events()


def _ensure_events(cursor: int | None = None) -> None:
    """Start the events long poll when there is something to hear (on, a paired computer, a relay)."""
    if not enabled() or _seam():
        return
    if not any(not r.get("revoked_at") for r in _device_rows()):
        return
    base = _relay_url(wait=False)
    if not base:
        return
    with _lock:
        t = _ev["thread"]
        if t is not None and t.is_alive():
            return
        if cursor is None:
            cursor = _saved_cursor(base)
        _ev["gen"] += 1
        _ev["stop"] = threading.Event()
        _ev["cursor"] = cursor
        _ev["saved"] = (cursor, time.time())
        _ev["devices_at"] = 0.0
        t = threading.Thread(target=_events_loop, args=(_ev["gen"], _ev["stop"]), daemon=True,
                             name="browser-link-events")
        _ev["thread"] = t
    t.start()


def _saved_cursor(base: str) -> int | None:
    """Where the events loop was on this relay, while the relay still holds what came after it."""
    try:
        v = db.get_setting(EVENTS_SETTING, None)
    except Exception:
        return None
    if not isinstance(v, dict) or v.get("url") != base or not isinstance(v.get("cursor"), int):
        return None
    return v["cursor"] if time.time() - float(v.get("at") or 0) < EVENTS_KEEP_S else None


def _save_cursor(cursor: Any, now: bool) -> None:
    """Keep the loop's cursor for a restart: at once after a note or a revocation (`now`), else at most each DEVICES_EVERY_S (presence is read again at the start anyway)."""
    if not isinstance(cursor, int):
        return
    last, at = _ev.get("saved") or (None, 0.0)
    if cursor == last or not (now or time.time() - at > DEVICES_EVERY_S):
        return
    _ev["saved"] = (cursor, time.time())
    try:
        db.set_setting(EVENTS_SETTING, {"url": _relay_url(wait=False), "cursor": cursor, "at": time.time()})
    except Exception as e:
        _log(f"events: the cursor was not kept ({type(e).__name__})")


def _early_gap(gap: float, meta: dict) -> float:
    """How long to wait after a long poll answered empty at once: the gap so far, or the relay's Retry-After when it says longer (never past BACKOFF_MAX_S)."""
    return min(max(gap, float(meta.get("retry_after") or 0.0)), BACKOFF_MAX_S)


def _events_loop(gen: int, stop_evt: threading.Event) -> None:
    backoff = 1.0
    gap = EARLY_GAP_S
    while not stop_evt.is_set() and _ev["gen"] == gen:
        if not enabled() or not any(not r.get("revoked_at") for r in _device_rows()):
            break
        try:
            if _ev["cursor"] is None:
                _, d = _call("GET", "/events")
                _ev["cursor"] = d.get("cursor")
                _ev["devices_at"] = 0.0
                _save_cursor(_ev["cursor"], True)
            if time.time() - _ev["devices_at"] > DEVICES_EVERY_S or not_entitled():
                refresh_devices()
                _send_revokes()
                _drop_revoked_sites()
            t0 = time.monotonic()
            meta: dict = {}
            _, d = _call("GET", "/events", params={"after": _ev["cursor"], "wait": EVENTS_WAIT_S},
                         timeout=EVENTS_WAIT_S + 10, meta=meta)
            if stop_evt.is_set() or _ev["gen"] != gen:
                break
            early = meta.get("retry_after") or time.monotonic() - t0 < min(1.0, EVENTS_WAIT_S / 2)
            if not d.get("events") and early:
                stop_evt.wait(_early_gap(gap, meta))
                gap = min(gap * 2, EARLY_GAP_MAX_S)
            else:
                gap = EARLY_GAP_S
            for e in d.get("events") or []:
                if isinstance(e, dict):
                    _on_event(e)
            cur = d.get("cursor")
            if isinstance(cur, int) and isinstance(_ev["cursor"], int) and cur < _ev["cursor"]:
                _ev["devices_at"] = 0.0
            if cur is not None:
                _ev["cursor"] = cur
                _save_cursor(cur, any(isinstance(e, dict) and e.get("type") != "presence"
                                      for e in d.get("events") or []))
            backoff = 1.0
            _ev["fails"] = 0
        except RelayError as e:
            if _passing(e):
                stop_evt.wait(max(1.0, min(e.retry_after or backoff, BACKOFF_MAX_S)))
                backoff = min(backoff * 2, BACKOFF_MAX_S)
                continue
            if _gone(e):
                _ev["fails"] += 1
                if _ev["fails"] >= 3:
                    _forget_presence()
                    _changed()
            wait = BACKOFF_MAX_S if e.status in (401, 403) else max(backoff, min(e.retry_after, BACKOFF_MAX_S))
            stop_evt.wait(wait)
            backoff = min(backoff * 2, BACKOFF_MAX_S)
        except Exception as e:
            _log(f"events: {type(e).__name__}")
            stop_evt.wait(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX_S)
    with _lock:
        if _ev["gen"] == gen:
            _ev["thread"] = None


_PASSING_503 = ("going_away", "too_busy", "billing_unavailable", "console_not_ready")


def _passing(e: RelayError) -> bool:
    return e.status == 429 or (e.status == 503 and (e.retry_after > 0 or e.code in _PASSING_503))


def _gone(e: RelayError) -> bool:
    return e.status == 0 or e.status in (401, 403) or (e.status >= 500 and e.code.startswith("http_"))


def refresh_devices() -> None:
    """GET /devices: presence of every computer this install pinned (another install's are not ours)."""
    _, d = _call("GET", "/devices")
    mine = {r["id"] for r in _device_rows() if not r.get("revoked_at")}
    seen = set()
    for dv in d.get("devices") or []:
        did = str((dv or {}).get("device_id") or "")
        if did not in mine:
            continue
        seen.add(did)
        _set_presence(did, online=bool(dv.get("online")), paused=bool(dv.get("paused")),
                      idle_s=dv.get("idle_s") if isinstance(dv.get("idle_s"), (int, float)) else None,
                      last_seen=_ts(dv.get("last_seen")) or None)
        ver = _clean(dv.get("version"), 32)
        if ver:
            db.x("UPDATE browser_link_devices SET version=? WHERE id=? AND version!=?", (ver, did, ver))
    for did in mine - seen:
        with _lock:
            p = _presence.setdefault(did, {})
            was = p.get("known")
            p.update(known=False, online=False, paused=False, idle_s=None, answer=False, at=time.time())
        if was:
            _changed()
    _devices_changed()
    _ev["devices_at"] = time.time()


def _on_event(e: dict) -> None:
    typ, did = e.get("type"), str(e.get("device_id") or "")
    row = _row(did)
    if not row and typ == "note" and _DEVICE_ID.match(did):
        with _lock:
            row = _row(did)
            if not row and _pair.get("state") == "open" and time.time() < float(_pair.get("expires_at") or 0) + 60:
                _held.append({"at": time.time(), "device_id": did, "note": str(e.get("note") or "")})
                del _held[:-HELD_NOTES]
                return
    if not row or row.get("revoked_at"):
        return
    if typ == "presence":
        online = bool(e.get("online"))
        at = _ts(e.get("at")) or time.time()
        _set_presence(did, online=online, paused=bool(e.get("paused")),
                      idle_s=e.get("idle_s") if isinstance(e.get("idle_s"), (int, float)) else None,
                      last_seen=at, idle_at=at)
        if not online or time.time() - float(row.get("last_seen_at") or 0) > 60:
            db.x("UPDATE browser_link_devices SET last_seen_at=? WHERE id=?", (at, did))
            _devices_changed()
    elif typ == "note":
        note_received(did, str(e.get("note") or ""))
    elif typ == "revoked":
        _revoked(did, str(e.get("by") or "relay"))
    elif typ == "session_closed":
        session_closed(str(e.get("session_id") or ""), str(e.get("reason") or "closed"))


def note_received(device_id: str, note: str, *, now: float | None = None) -> dict | None:
    row = _row(device_id)
    if not row or row.get("revoked_at"):
        return None
    try:
        body = N.open_note(install_key(), N.unb64u(row["pubkey"]), N.DEVICE_TO_APP, install(), device_id, note,
                           nonces=_nonces, now=now)
    except N.NoteRefused as e:
        with _lock:
            _refused_notes.append({"at": time.time(), "device_id": device_id, "why": e.why})
            del _refused_notes[:-50]
        _log(f"a note from {device_id} was refused ({e.why})")
        return None
    t, bid = body.get("t"), str(body.get("business") or "")
    if not bid or not _is_business(bid):
        return body
    if t == "give_back":
        give_back_received(bid)
    elif t == "takeover":
        fn = getattr(browser, "taken_over", None)
        if callable(fn):
            try:
                fn(bid)
            except Exception as e:
                _log(f"takeover for {bid} failed: {type(e).__name__}")
        _fire("takeover", bid)
    elif t == "sites":
        _sites_note(bid, body.get("allowed"), body.get("denied"), device=device_id, resent=body.get("resent") is True,
                    uploads=body.get("uploads"))
    return body


def _is_business(bid: str) -> bool:
    try:
        return db.business(bid) is not None
    except Exception:
        return False


def refused_notes() -> list[dict]:
    with _lock:
        return list(_refused_notes)


def give_back_received(bid: str) -> None:
    """A give-back sealed by the paired computer (in-band or a note): the member's own act."""
    fn = getattr(browser, "give_back", None)
    if callable(fn):
        try:
            fn(bid, who=caller.MEMBER, source="computer")
        except Exception as e:
            _log(f"give back for {bid} failed: {type(e).__name__}")
    _fire("give_back", bid)


def _load_sites() -> dict:
    global _sites
    with _lock:
        if _sites is None:
            try:
                v = db.get_setting(SITES_SETTING, {})
            except Exception:
                v = {}
            v = v if isinstance(v, dict) else {}
            old = [b for b, rec in v.items() if isinstance(rec, dict) and ("allowed" in rec or "denied" in rec)]
            serving = _serving("") if old else ""
            for b in old:
                rec = v.pop(b)
                dev = str(rec.get("device") or serving)
                v[b] = {dev: {"allowed": list(rec.get("allowed") or []), "denied": list(rec.get("denied") or []),
                              "at": rec.get("at") or time.time()}}
            _sites = v
            if old:
                try:
                    db.set_setting(SITES_SETTING, dict(v))
                except Exception:
                    pass
        return _sites


def _keep_sites() -> None:
    with _lock:
        keep = dict(_load_sites())
    try:
        db.set_setting(SITES_SETTING, keep)
    except Exception:
        pass


_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*:(?!\d+(?:[/?#]|$))")
_WIRE_NAME = re.compile(r"^(?=.{1,253}$)[a-z0-9_-]+(?:\.[a-z0-9_-]+)+$")


_v6_site = psl.v6_site


def wire_site(site: str) -> bool:
    if ":" in site:
        return _v6_site(site) == site
    return bool(_WIRE_NAME.match(site))


def _site_name(site: Any) -> str:
    s = str(site or "").strip().lower()
    if not s:
        return ""
    if psl.url_scheme(s) in ("http", "https"):
        pass
    elif "://" in s:
        return ""
    elif ":" in s and _v6_site(s.strip("[]")):
        return _v6_site(s.strip("[]"))
    elif _SCHEME.match(s):
        return ""
    else:
        s = f"https://{s}/"
    return cloud_browser.site_of(s)


def _serving(bid: str) -> str:
    """The id of the computer that serves this business now ('' for none: no computer paired) — device_for's, read without its presence."""
    return next((r["id"] for r in _device_rows() if not r.get("revoked_at")), "")


UPLOAD_MODES = ("ask", "off", "rules", "all")
UPLOAD_TYPES = ("any", "only", "except")
_FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _upload_rule(v: Any) -> dict | None:
    """One upload rule as the computer sent it, cleaned: {mode, types, ext, app, folders: [{id, name}]} — None for one this version cannot read (a mode of a later program is never shown as another)."""
    if not isinstance(v, dict):
        return None
    mode, types = v.get("mode") or "ask", v.get("types") or "any"
    if mode not in UPLOAD_MODES or types not in UPLOAD_TYPES:
        return None
    ext = [_clean(x, 24).lower().lstrip(".") for x in (v.get("ext") if isinstance(v.get("ext"), list) else [])[:200]]
    folders = [{"id": str(f["id"]), "name": _clean(f.get("name"), 80) or str(f["id"])}
               for f in (v.get("folders") if isinstance(v.get("folders"), list) else [])[:100]
               if isinstance(f, dict) and _FOLDER_ID.match(str(f.get("id") or ""))]
    return {"mode": mode, "types": types, "ext": list(dict.fromkeys(x for x in ext if x)),
            "app": v.get("app") is True, "folders": folders}


def _upload_rules(v: Any) -> dict | None:
    """{rule, sites: {site: rule}} of a note or of the computer's own answer; None when it carries none that can be read."""
    rule = _upload_rule(v.get("rule")) if isinstance(v, dict) else None
    if rule is None:
        return None
    own = v.get("sites") if isinstance(v.get("sites"), dict) else {}
    sites = {_site_name(s): _upload_rule(r) for s, r in list(own.items())[:500]}
    return {"rule": rule, "sites": {s: r for s, r in sorted(sites.items()) if s and r and r["mode"] != "ask"}}


def _sites_note(bid: str, allowed: Any, denied: Any, device: str | None = None, resent: bool = False,
                uploads: Any = None) -> None:
    """The business's lists as computer `device` sent them (its `sites` note; None: the one that serves the business now)."""
    a = sorted({x for x in (_site_name(s) for s in (allowed if isinstance(allowed, list) else [])) if x})
    d = sorted({x for x in (_site_name(s) for s in (denied if isinstance(denied, list) else [])) if x} - set(a))
    serving = _serving(bid)
    device = serving if device is None else device
    with _lock:
        mine = _load_sites().setdefault(bid, {})
        up = _upload_rules(uploads) or (mine.get(device) or {}).get("uploads")
        mine[device] = {"allowed": a, "denied": d, "at": time.time(), **({"uploads": up} if up else {})}
    _keep_sites()
    if device == serving and not resent:
        try:
            browser.inferred_handoff_end(bid, "the member answered on their computer")
        except Exception as e:
            _log(f"{bid}: the inferred hand-off did not end ({type(e).__name__})")
    _approvals_over(bid)
    _changed()
    _fire("sites", bid, a, d)


def _sites_of(bid: str) -> dict:
    serving = _serving(bid)
    with _lock:
        rec = (_load_sites().get(bid) or {}).get(serving)
        return dict(rec) if isinstance(rec, dict) else {}


def uploads_of(bid: str) -> dict | None:
    up = _sites_of(bid).get("uploads")
    return up if isinstance(up, dict) and isinstance(up.get("rule"), dict) else None


def _drop_sites_of(device_id: str) -> None:
    """A revoked computer's lists are no one's answer any more (every other computer's stay theirs)."""
    with _lock:
        v = _load_sites()
        gone = [b for b, recs in v.items() if isinstance(recs, dict) and device_id in recs]
        for b in gone:
            v[b].pop(device_id, None)
            if not v[b]:
                v.pop(b, None)
    if gone:
        _keep_sites()


def _drop_revoked_sites() -> None:
    """Lists still kept for a computer revoked more than PAIR_S ago (one that revoked itself keeps them for its next pin: `_revoked`) go."""
    old = [r["id"] for r in _device_rows() if r.get("revoked_at") and
           time.time() - float(r["revoked_at"] or 0) > PAIR_S + 60]
    for did in old:
        _drop_sites_of(did)


def _move_sites(old: str, new: str) -> None:
    with _lock:
        v = _load_sites()
        moved = [b for b, recs in v.items() if isinstance(recs, dict) and old in recs]
        for b in moved:
            v[b].setdefault(new, v[b].pop(old))
    if moved:
        _keep_sites()


def site_allowed(bid: str, site: str) -> bool | None:
    s = _site_name(site)
    rec = _sites_of(bid)
    if s in (rec.get("allowed") or []):
        return True
    if s in (rec.get("denied") or []):
        return False
    if denied_until(bid, s):
        return False
    return None


CLOSED_WORDS = {"window.print": "print_closed", "file_chooser": "chooser_closed"}
CLOSED_TELL_S = 60.0


def undecided(bid: str, site: str, device_id: str) -> bool:
    """Whether the member still has to allow or refuse this site on computer `device_id`, which serves the business."""
    return enabled() and bool(device_id) and _serving(bid) == device_id and site_allowed(bid, site) is None


def _approvals_over(bid: str) -> None:
    """The member answered on their computer: the task about it closes now, not at the next pass (member_asks.link_site)."""
    from . import member_asks
    try:
        member_asks.link_sites(bid)
    except Exception as e:
        _log(f"{bid}: the task about a site was not closed ({type(e).__name__})")


def closed_notes(bid: str) -> list[str]:
    now = time.time()
    with _lock:
        notes = _closed_notes.pop(bid, [])
    kinds = dict.fromkeys(n["method"] for n in notes if now - n["at"] <= CLOSED_TELL_S)
    return [WORDS[CLOSED_WORDS[k]] for k in kinds]


def last_blocked(bid: str) -> dict | None:
    """The computer's last `blocked` record for this business {target, site, rule, at} (for the robot's words)."""
    with _lock:
        b = _blocked.get(bid)
        return dict(b) if b else None


_RULE_WORDS = re.compile(r"Browser Link[^\n]*")
_SITE_UNKNOWN = re.compile(r"Browser Link: (\S+) is not on this business's sites yet")
_SITE_DENIED = re.compile(r"Browser Link: the member does not allow (\S+) for this business")
_PACE = re.compile(r"Browser Link: (\S+) had the most page loads allowed")
_HOLD = re.compile(r"Browser Link: (\S+) asked robots to slow down")
_HANDOFF = "has control of this business's window"
_HANDED_OFF = "used this page during the hand-off"
_CHECKING = "Browser Link is still checking this tab"
_AGAIN = "try again in a moment"
_LARGE = re.compile(r"Browser Link: screenshots of this page hide the (?:payment )?frame of .* too large to paint")
_SET_FILES = "DOM.setFileInputFiles"
UPLOAD_CODES = ("upload_ask", "upload_off", "upload_type", "upload_app", "upload_folder", "upload_file", "upload_size")
UPLOAD_REFUSED = "upload_refused"
RULE_CHECKING = "checking"
_SCRIPT_GONE = "Execution context was destroyed"
SCRIPT_METHODS = ("Runtime.evaluate", "Runtime.callFunctionOn")
RULE_WAIT_S = 0.5
BLOCKED_REPEAT_S = 1.5
BLOCKED_KEEP = 16


def _blocked_since(bid: str, since: float, rule: str | tuple[str, ...] = "", site: str = "", method: str = "") -> dict | None:
    rules = (rule,) if isinstance(rule, str) else tuple(rule)

    def match(b: dict, after: float) -> bool:
        return b["at"] >= after and (not rule or b.get("rule") in rules) and \
            (not site or not b.get("site") or _site_name(b["site"]) == site) and (not method or b.get("method") == method)

    def find(after: float) -> dict | None:
        with _lock:
            hist = list(_blocked_hist.get(bid) or []) + ([_blocked[bid]] if bid in _blocked else [])
        return next((dict(b) for b in reversed(hist) if match(b, after)), None)

    end = time.time() + RULE_WAIT_S
    b = find(since)
    while b is None and time.time() < end:
        time.sleep(0.02)
        b = find(since)
    if b is None and rule:
        b = find(since - BLOCKED_REPEAT_S)
    return b


def _upload_code(bid: str, since: float) -> str:
    b = _blocked_since(bid, since, "upload", method=_SET_FILES)
    if b is None:
        return ""
    if b["at"] < since:
        with _lock:
            codes = {x.get("code") for x in _blocked_hist.get(bid) or [] if x["at"] >= since - BLOCKED_REPEAT_S and
                     x.get("rule") == "upload" and x.get("method") == _SET_FILES}
        if len(codes) > 1:
            return UPLOAD_REFUSED
    return b.get("code") or UPLOAD_REFUSED


def _script_refusal(bid: str, since: float) -> BaseException | None:
    def find(after: float) -> dict | None:
        with _lock:
            hist = list(_blocked_hist.get(bid) or [])
        return next((dict(b) for b in reversed(hist) if b["at"] >= after and b.get("method") in SCRIPT_METHODS and
                     b.get("rule") in (RULE_CHECKING, "command")), None)

    end = time.time() + RULE_WAIT_S
    b = find(since)
    while b is None and time.time() < end:
        time.sleep(0.02)
        b = find(since)
    b = b or find(since - BLOCKED_REPEAT_S)
    if b is None:
        return None
    if b["rule"] == RULE_CHECKING:
        return browser.Temporary(WORDS["script_checking"])
    return ValueError(WORDS["blank_script"])


def rule_refusal(bid: str, err: BaseException, since: float) -> BaseException | None:
    found = _RULE_WORDS.search(str(err))
    if not found:
        return _script_refusal(bid, since) if _SCRIPT_GONE in str(err) else None
    words = found.group(0).strip()
    unknown, denied = _SITE_UNKNOWN.search(words), _SITE_DENIED.search(words)
    pace, hold = _PACE.search(words), _HOLD.search(words)
    named = denied or unknown or pace or hold
    site = _site_name(named.group(1)) if named else ""
    want = "site" if (denied or unknown) else "pace" if pace else "hold" if hold else \
        "handoff" if _HANDOFF in words else RULE_CHECKING if _CHECKING in words else ""
    if not want and _SET_FILES in str(err) and _AGAIN not in words and (code := _upload_code(bid, since)):
        from . import browser_forms
        return browser_forms.FormError(words, code)
    b = _blocked_since(bid, since, (RULE_CHECKING, "site") if want == RULE_CHECKING else want, site)
    if b is None and _AGAIN in words and not want:
        b = _blocked_since(bid, since - BLOCKED_REPEAT_S, "", "")
    if b is None and _AGAIN in words and str(err).startswith(f"CDPSession.send: Protocol error ({_SET_FILES}): Browser Link"):
        return browser.Temporary(words)
    if b is None:
        return None
    rule = b.get("rule") or ""
    dev = (device_for(bid) or {}).get("name") or "?"
    if (denied or unknown) and rule == "site":
        site = site or "?"
        if denied or site_allowed(bid, site) is False:
            return Refused(WORDS["denied"].format(site=site, device=dev))
        return Unavailable(WORDS["pending"].format(site=site, device=dev), code="link_pending")
    if rule == "handoff" and _HANDED_OFF not in words:
        return browser.HumanInControl(words)
    if rule in ("pace", "hold", RULE_CHECKING) or _AGAIN in words:
        return browser.Temporary(words)
    if _LARGE.search(words):
        return ValueError(WORDS["shot_large"].format(words=words))
    return ValueError(words)



_ANSWER_ID = re.compile(rb'\s*\{\s*"id"\s*:\s*(\d{1,18})\s*[,}]')


class _Link:
    """One session's link: the relay stream, its cipher states, and the loopback listener Playwright attaches to."""

    def __init__(self, sid: str, bid: str, dev: dict, site: str, base: str, headers: dict):
        self.sid, self.bid, self.site = sid, bid, site
        self.device_id, self.device_name, self.device_os = dev["id"], dev["name"], dev["os"]
        self.device_pub = N.unb64u(dev["pubkey"])
        self.base, self.headers = base, headers
        self.attempt = 0
        self.state = "new"
        self.url = ""
        self.token = ""
        self.ws: Any = None
        self.server: Any = None
        self.client: Any = None
        self.send_cs: N.CipherState | None = None
        self.recv_cs: N.CipherState | None = None
        self.joiner = N.Joiner(max_message=CDP_MAX_DOWN)
        self.send_lock: asyncio.Lock | None = None
        self.last_rx = 0.0
        self.last_ping = 0.0
        self.ping_n = 0
        self.ready_at = 0.0
        self.dropped_at = 0.0
        self.why = ""
        self.bytes_up = 0
        self.bytes_down = 0
        self.window: dict = {}
        self.browser = ""
        self.started_at = time.time()
        self.pending: list[bytes] = []
        self.tasks: list[asyncio.Task] = []
        self.secrets: set[str] = set()
        self.own: dict[int, Any] = {}
        self.own_n = 0

    def view(self) -> dict:
        return {"id": self.sid, "cdp_url": self.url, "via": "link", "rung": "member",
                "device": {"id": self.device_id, "name": self.device_name, "os": self.device_os},
                "timeout_at": 0, "proxy": "", "window": dict(self.window), "browser": self.browser}


class _HandshakeFailed(Exception):
    def __init__(self, why: str, retry_after: float = 0.0):
        super().__init__(why)
        self.why = why
        self.retry_after = retry_after


class _Connector:
    """The connector thread: its own asyncio loop, every session's stream and loopback listener."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True, name="browser-link")
        self.thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def call(self, coro: Any, timeout: float) -> Any:
        """Run `coro` on the connector's loop from another thread; cancelled when it outlives `timeout`."""
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return fut.result(timeout)
        except BaseException:
            fut.cancel()
            raise

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)

    async def open(self, ln: _Link, budget: float | None = None) -> str:
        if ln.ws is not None or ln.server is not None:
            await self._teardown(ln, "reattach", bye=False)
        ln.state = "new"
        ln.send_lock = asyncio.Lock()
        ws = await self._connect(ln, HANDSHAKE_S if budget is None else budget)
        ln.ws = ws
        ln.last_rx = ln.last_ping = time.monotonic()
        await self._listen(ln)
        ln.state = "ready"
        ln.ready_at = time.monotonic()
        ln.dropped_at = 0.0
        ln.tasks = [asyncio.ensure_future(self._read_stream(ln, ws)), asyncio.ensure_future(self._keepalive(ln, ws))]
        return ln.url

    async def _connect(self, ln: _Link, budget: float) -> Any:
        """Dial the stream and run the handshake within `budget` seconds."""
        from websockets.exceptions import ConnectionClosed
        deadline = time.monotonic() + budget
        delay = 0.25
        while True:
            ln.attempt += 1
            left = deadline - time.monotonic()
            try:
                ws = await asyncio.wait_for(self._dial(ln), max(0.1, left))
            except asyncio.TimeoutError:
                raise _HandshakeFailed("no_stream") from None
            except Exception as e:
                why = _dial_why(e)
                ra = _upgrade_retry_after(e) if why == "relay_busy" else 0.0
                wait = max(delay, ra)
                if why not in DIAL_AGAIN or time.monotonic() + wait >= deadline:
                    raise _HandshakeFailed(why, ra) from None
                await asyncio.sleep(wait)
                delay = min(delay * 2, 2.0)
                continue
            try:
                await asyncio.wait_for(self._handshake(ln, ws), max(0.1, deadline - time.monotonic()))
                return ws
            except N.NoiseError:
                await _quiet_close(ws, 1000)
                raise _HandshakeFailed("key_mismatch") from None
            except ConnectionClosed as e:
                ended = _session_end(e.rcvd.code if e.rcvd is not None else None, e.rcvd.reason if e.rcvd else "")
                if ended:
                    raise _HandshakeFailed(ended) from None
                why = _dial_why(e)
                code = e.rcvd.code if e.rcvd is not None else None
                if why != "no_stream" or code not in RETRY_CLOSE_CODES or time.monotonic() + delay >= deadline:
                    raise _HandshakeFailed(why) from None
                await asyncio.sleep(delay)
                delay = min(delay * 2, 2.0)
            except Exception:
                await _quiet_close(ws, 1000)
                raise _HandshakeFailed("no_stream") from None

    async def _dial(self, ln: _Link) -> Any:
        from websockets.asyncio.client import connect
        return await connect(f"{_ws_base(ln.base)}/v1/sessions/{ln.sid}/app",
                             additional_headers={k: v for k, v in ln.headers.items()
                                                 if k not in ("Content-Type", "User-Agent")},
                             user_agent_header=config.USER_AGENT, proxy=None, max_size=FRAME_MAX, compression=None,
                             ping_interval=None, open_timeout=HANDSHAKE_S, close_timeout=CLOSE_TIMEOUT_S)

    async def _handshake(self, ln: _Link, ws: Any) -> None:
        hs = N.stream_initiator(install_key(), ln.device_pub, ln.sid, ln.bid, install(), ln.device_id)
        await ws.send(hs.write_message(N.handshake_json({"t": "hello", "session_id": ln.sid,
                                                         "attempt": ln.attempt})))
        msg = await ws.recv()
        if isinstance(msg, str):
            raise N.NoiseError("a text frame in the handshake")
        ready = N.json_payload(hs.read_message(msg), "ready")
        ln.send_cs, ln.recv_cs = hs.send, hs.recv
        ln.joiner = N.Joiner(max_message=CDP_MAX_DOWN)
        win = ready.get("window")
        ln.window = {k: int(win[k]) for k in ("width", "height") if isinstance(win, dict) and
                     isinstance(win.get(k), (int, float))}
        ln.browser = _clean(ready.get("browser"), 80)

    async def _listen(self, ln: _Link) -> None:
        from websockets.asyncio.server import serve
        ln.token = secrets.token_urlsafe(24)
        path = f"/devtools/browser/{ln.token}"

        def check(conn: Any, request: Any) -> Any:
            if request.path != path:
                return conn.respond(404, "Not found\n")
            if request.headers.get("Origin"):
                return conn.respond(403, "Forbidden\n")
            if ln.client is not None or ln.state != "ready":
                return conn.respond(409, "This session has its client\n")
            return None

        async def serve_client(conn: Any) -> None:
            await self._serve_client(ln, conn)

        ln.server = await serve(serve_client, "127.0.0.1", 0, process_request=check, max_size=CDP_MAX_UP,
                                compression=None, ping_interval=None, close_timeout=CLOSE_TIMEOUT_S)
        port = list(ln.server.sockets)[0].getsockname()[1]
        ln.url = f"ws://127.0.0.1:{port}{path}"
        with _lock:
            ln.secrets.update((ln.url, ln.token, f"127.0.0.1:{port}{path}"))

    async def _serve_client(self, ln: _Link, conn: Any) -> None:
        from websockets.exceptions import ConnectionClosed
        if ln.client is not None or ln.state != "ready":
            await _quiet_close(conn, 1008)
            return
        ln.client = conn
        ln.state = "attached"
        held, ln.pending = ln.pending, []
        try:
            for m in held:
                await conn.send(_text(m))
            async for msg in conn:
                data = msg.encode("utf-8") if isinstance(msg, str) else bytes(msg)
                try:
                    await self._send(ln, N.pack_cdp(data))
                except Exception:
                    await self._drop(ln, "dropped")
                    return
        except ConnectionClosed:
            pass
        finally:
            if ln.client is conn:
                ln.client = None
                if ln.state == "attached":
                    ln.state = "detached"
                    ln.dropped_at = time.time()
                    ln.why = "detached"
                    await self._teardown(ln, "detached", bye=True)
                    self.loop.run_in_executor(None, _finish, ln.sid, "detached", True)

    async def _send(self, ln: _Link, records: list[bytes]) -> None:
        assert ln.send_lock is not None
        async with ln.send_lock:
            ws, cs = ln.ws, ln.send_cs
            if ws is None or cs is None:
                raise ConnectionError("no stream")
            for r in records:
                frame = cs.encrypt(b"", r)
                await ws.send(frame)
                ln.bytes_up += len(frame)

    async def control(self, ln: _Link, obj: dict) -> None:
        await self._send(ln, [N.pack_control(obj)])

    async def own_call(self, ln: _Link, method: str, params: dict) -> dict:
        """One CDP command of the app's own beside Playwright's on the attached stream (open_tab, close_tabs) → its answer."""
        ln.own_n += 1
        i = OWN_ID + ln.own_n
        fut = ln.own[i] = self.loop.create_future()
        try:
            await self._send(ln, N.pack_cdp(json.dumps({"id": i, "method": method, "params": params})))
            return await fut
        finally:
            ln.own.pop(i, None)

    @staticmethod
    def _own_answer(ln: _Link, msg: bytes) -> bool:
        """`msg` answers one of the app's own messages: taken here, a late one too (Playwright's driver fails on an answer to an id it never sent)."""
        if not ln.own_n:
            return False
        if len(msg) > OWN_ANSWER_MAX:
            head = _ANSWER_ID.match(msg[:64])
            if not head or not OWN_ID < int(head.group(1)) <= OWN_ID + ln.own_n:
                return False
        try:
            obj = json.loads(msg)
            i = obj.get("id")
        except (ValueError, AttributeError):
            return False
        if not isinstance(i, int) or not OWN_ID < i <= OWN_ID + ln.own_n:
            return False
        fut = ln.own.get(i)
        if fut is not None and not fut.done():
            fut.set_result(obj)
        return True

    async def _read_stream(self, ln: _Link, ws: Any) -> None:
        why = "relay_closed"
        try:
            async for frame in ws:
                if isinstance(frame, str):
                    why = "protocol"
                    break
                ln.bytes_down += len(frame)
                ln.last_rx = time.monotonic()
                assert ln.recv_cs is not None
                got = ln.joiner.feed(ln.recv_cs.decrypt(b"", frame))
                if got is None:
                    continue
                kind, val = got
                if kind == "cdp":
                    await self._to_client(ln, val)
                else:
                    stop_why = await self._on_control(ln, val)
                    if stop_why:
                        why = stop_why
                        break
        except N.NoiseError:
            why = "tampered"
        except ValueError:
            why = "protocol"
        except Exception:
            why = "relay_closed"
        if why == "relay_closed" and _session_end(getattr(ws, "close_code", None), getattr(ws, "close_reason", "")):
            why = "bye:" + str(getattr(ws, "close_reason", "") or "closed")
        if ln.ws is ws and ln.state in ("ready", "attached"):
            if why.startswith("bye:"):
                await self._ended(ln, why[4:] or "closed")
            else:
                await self._drop(ln, why)

    async def _to_client(self, ln: _Link, msg: bytes) -> None:
        if self._own_answer(ln, msg):
            return
        if ln.client is not None:
            try:
                await ln.client.send(_text(msg))
            except Exception:
                pass
        elif len(ln.pending) < PENDING_MAX:
            ln.pending.append(msg)

    async def _on_control(self, ln: _Link, obj: dict) -> str:
        t = obj.get("t")
        if t == "ping":
            await self.control(ln, {"t": "pong", "n": obj.get("n")})
        elif t == "give_back":
            if str(obj.get("business") or ln.bid) == ln.bid:
                self.loop.run_in_executor(None, give_back_received, ln.bid)
        elif t == "member":
            idle = obj.get("idle_s")
            if isinstance(idle, (int, float)) and not isinstance(idle, bool):
                _set_presence(ln.device_id, idle_s=float(idle), online=True)
        elif t == "blocked":
            info = {k: _clean(obj.get(k), 200) for k in ("target", "site", "rule")}
            info["at"] = time.time()
            method = _clean(obj.get("method"), 60)
            if method:
                info["method"] = method
            if obj.get("code") in UPLOAD_CODES:
                info["code"] = obj["code"]
            checking = info["rule"] == RULE_CHECKING
            with _lock:
                if not checking:
                    _blocked[ln.bid] = info
                hist = _blocked_hist.setdefault(ln.bid, [])
                hist.append(dict(info))
                del hist[:-BLOCKED_KEEP]
                if method in CLOSED_WORDS and info["rule"] == "command":
                    notes = _closed_notes.setdefault(ln.bid, [])
                    notes.append({"method": method, "at": info["at"]})
                    del notes[:-BLOCKED_KEEP]
            if not checking:
                self.loop.run_in_executor(None, _fire, "blocked", ln.bid, dict(info))
        elif t == "bye":
            return "bye:" + _clean(obj.get("reason"), 40)
        return ""

    async def _keepalive(self, ln: _Link, ws: Any) -> None:
        while ln.ws is ws and ln.state in ("ready", "attached"):
            await asyncio.sleep(max(0.02, min(PING_S, DEAD_S) / 5))
            if ln.ws is not ws or ln.state not in ("ready", "attached"):
                return
            now = time.monotonic()
            if now - ln.last_rx > DEAD_S:
                await self._drop(ln, "dead")
                return
            if ln.state == "ready" and now - ln.ready_at > CONNECT_WAIT_S:
                await self._teardown(ln, "unused", bye=True)
                ln.state = "detached"
                ln.dropped_at = time.time()
                ln.why = "unused"
                self._expire_later(ln, 0)
                return
            if now - ln.last_ping >= PING_S:
                ln.last_ping = now
                ln.ping_n += 1
                try:
                    await self.control(ln, {"t": "ping", "n": ln.ping_n})
                except Exception:
                    pass

    async def _ended(self, ln: _Link, reason: str) -> None:
        """The computer ended the session in order (`bye`: paused, replaced, a sign-in without the robot, quit, its window closed …)."""
        ln.state = "closed"
        ln.dropped_at = time.time()
        ln.why = "computer_" + reason
        _log(f"session {ln.sid} ended by the computer ({reason})")
        await self._teardown(ln, "closed", bye=False)
        self.loop.run_in_executor(None, _finish, ln.sid, ln.why, True)

    async def _drop(self, ln: _Link, why: str) -> None:
        """The stream is gone or dead: close the loopback socket at once (Playwright's `disconnected` fires), keep the session reattachable for REATTACH_S."""
        if ln.state not in ("ready", "attached"):
            return
        ln.state = "dropped"
        ln.dropped_at = time.time()
        ln.why = why
        _log(f"session {ln.sid} dropped ({why})")
        await self._teardown(ln, why, bye=False)
        self._expire_later(ln)

    async def _teardown(self, ln: _Link, why: str, bye: bool) -> None:
        ws, client, server = ln.ws, ln.client, ln.server
        ln.ws = ln.client = ln.server = None
        for t in ln.tasks:
            if t is not asyncio.current_task():
                t.cancel()
        ln.tasks = []
        if client is not None:
            await _abort(client, 1011 if why not in ("closed", "detached", "reattach") else 1000,
                         "Browser Link: the link to the member's computer ended")
        if server is not None:
            server.close(close_connections=False)
        if ws is not None:
            if bye and ln.send_cs is not None:
                try:
                    async with ln.send_lock or asyncio.Lock():
                        await asyncio.wait_for(ws.send(ln.send_cs.encrypt(b"", N.pack_control(
                            {"t": "bye", "reason": why}))), CLOSE_TIMEOUT_S)
                except Exception:
                    pass
            await _quiet_close(ws, 1000)
        ln.send_cs = ln.recv_cs = None
        ln.pending = []
        for fut in list(ln.own.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("the link ended"))

    async def close(self, ln: _Link, why: str) -> None:
        ln.state = "closed"
        await self._teardown(ln, why, bye=True)

    def _expire_later(self, ln: _Link, delay: float | None = None) -> None:
        attempt = ln.attempt
        self.loop.call_later(REATTACH_S if delay is None else delay, self._expire, ln, attempt)

    def _expire(self, ln: _Link, attempt: int) -> None:
        if ln.attempt == attempt and ln.state in ("dropped", "detached"):
            self.loop.run_in_executor(None, _finish, ln.sid, ln.why or "dropped", True)


def _hub_code(e: Exception) -> str:
    try:
        body = getattr(getattr(e, "response", None), "body", b"") or b""
        data = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError, AttributeError):
        return ""
    err = data.get("error") if isinstance(data, dict) else None
    return str(err.get("code") or "") if isinstance(err, dict) else ""


def _dial_why(e: Exception) -> str:
    code = getattr(getattr(e, "rcvd", None), "code", None)
    status = getattr(getattr(e, "response", None), "status_code", None)
    hub = _hub_code(e) if status in (401, 403, 404) else ""
    if code == 4404 or (status == 404 and hub):
        return "gone"
    if status == 403 and hub == "not_entitled":
        return "not_entitled"
    if code == 4401 or (status in (401, 403) and hub):
        return "auth"
    if code == 4429:
        return "bytes_cap"
    if status in (429, 503, 401, 403, 404):
        return "relay_busy"
    return "no_stream"


def _upgrade_retry_after(e: Exception) -> float:
    try:
        return _retry_after(e.response.headers.get("Retry-After"))
    except Exception:
        return 0.0


def _session_end(code: Any, reason: Any) -> str:
    r = str(reason or "")
    if code != 1000 or not _REASON.match(r):
        return ""
    if r == "handshake":
        return "key_mismatch"
    return r if r in ("no_browser", "starting", "paused") else "ended"


def _text(m: bytes) -> str | bytes:
    try:
        return m.decode("utf-8")
    except UnicodeDecodeError:
        return m


async def _quiet_close(ws: Any, code: int) -> None:
    try:
        await asyncio.wait_for(ws.close(code), CLOSE_TIMEOUT_S + 0.5)
    except Exception:
        pass


async def _abort(conn: Any, code: int, reason: str) -> None:
    """Close the loopback socket now: a close frame, and the TCP connection cut if the client does not answer."""
    try:
        await asyncio.wait_for(conn.close(code, reason), CLOSE_TIMEOUT_S)
    except Exception:
        pass
    tr = getattr(conn, "transport", None)
    if tr is not None and not tr.is_closing():
        tr.abort()


def _connector() -> _Connector:
    with _lock:
        if not _connector_box or not _connector_box[0].thread.is_alive():
            _connector_box[:] = [_Connector()]
        return _connector_box[0]


def _business_name(bid: str) -> str:
    try:
        b = db.business(bid)
    except Exception:
        b = None
    return _clean((b or {}).get("name") or bid, 120)


def _offline_words(dev: dict) -> str:
    since = _since(_ts(dev.get("last_seen")))
    return WORDS["offline"].format(device=dev["name"], since=since) if since else \
        WORDS["offline_unknown"].format(device=dev["name"])


_AUTH_CODES = ("missing_api_key", "invalid_api_key", "unauthorized", "invalid_key", "forbidden", "no_p34_key")


def _refusal(e: RelayError, dev: dict, site: str) -> Exception:
    name = dev["name"]
    c = e.code
    at = time.time() + e.retry_after if e.retry_after else 0.0
    wait = _wait_words(e.retry_after or 60)
    if c == "bad_note":
        return Refused(WORDS["bad_note"].format(device=name), code="link_bad_note")
    if c == "not_entitled":
        return Refused(WORDS["not_entitled"], code="link_not_entitled")
    if c in ("denied",) or (e.status == 403 and c not in _AUTH_CODES):
        return Refused(WORDS["denied"].format(site=site, device=name))
    if c == "device_offline" or (e.status == 409 and c not in ("device_paused", "session_exists")):
        _set_presence(dev["id"], answer=True, online=False, paused=False, idle_s=None,
                      last_seen=_ts(dev.get("last_seen")) or None)
        return _why(Unavailable(_offline_words(dev), code="member_offline"), "offline")
    if c == "device_paused":
        _set_presence(dev["id"], answer=True, online=True, paused=True)
        return _why(Unavailable(WORDS["paused"].format(device=name), code="link_paused"), "paused")
    if e.status == 429:
        if c == "bytes_cap":
            return Unavailable(WORDS["bytes_cap"].format(device=name), code="link_busy")
        if c == "too_many_requests":
            return Unavailable(WORDS["relay_busy"].format(wait=wait), code="link_busy", retry_at=at)
        if c == "busy" and e.retry_after:
            return Unavailable(WORDS["too_often"].format(device=name, wait=wait), code="link_busy", retry_at=at)
        return Unavailable(WORDS["busy"].format(device=name), code="link_busy", retry_at=at)
    if e.status == 503 and c == "too_busy":
        return Unavailable(WORDS["relay_busy"].format(wait=_wait_words(e.retry_after or 5)), code="link_busy",
                           retry_at=at or time.time() + 5)
    if e.status == 422:
        return Refused(WORDS["relay_invalid"].format(detail=_clean(e.message or c, 120)), code="link_no_site")
    if e.status == 426 or c == "version_too_old":
        return Unavailable(WORDS["too_old"].format(device=name))
    if e.status == 504 or c == "no_verdict":
        return Unavailable(WORDS["no_verdict"].format(device=name))
    if e.status == 404:
        return Unavailable(WORDS["unknown_device"].format(device=name))
    if e.status == 401 or c in _AUTH_CODES:
        return Unavailable(WORDS["relay_refused"])
    if c == "no_browser":
        return Unavailable(WORDS["no_browser"].format(device=name))
    if c == "going_away":
        return Unavailable(WORDS["relay_restarting"].format(wait=_wait_words(e.retry_after or 5)), retry_at=at)
    return Unavailable(WORDS["relay_down"], retry_at=at)


def _why(e: Exception, why: str) -> Exception:
    e.why = why
    return e


def _seam_session(bid: str, url: str) -> dict:
    sid = "ses_" + secrets.token_hex(12)
    return {"id": sid, "cdp_url": url, "via": "link", "rung": "member",
            "device": {"id": "seam", "name": WORDS["seam_device"], "os": ""}, "timeout_at": 0, "proxy": "",
            "window": {}, "browser": ""}


def start(bid: str, site: str, initiator: str, cls: str = "", reason: str = "", wait_s: float | None = None) -> dict:
    seam = _seam()
    if seam:
        return _seam_session(bid, seam)
    if not enabled():
        raise Unavailable(WORDS["off"])
    if psl.error():
        raise Refused(WORDS["no_psl"], code="link_no_site")
    site = _site_name(site)
    row = next((r for r in _device_rows() if not r.get("revoked_at")), None)
    if not row:
        raise Unavailable(WORDS["not_paired"])
    dev = {**_view(row), "pubkey": row["pubkey"]}
    site = site or _last_site(bid)
    if not site:
        raise Refused(WORDS["open_first"].format(device=dev["name"]), code="link_no_site")
    if not wire_site(site):
        raise Refused(WORDS["site_unnamed"].format(host=site, device=dev["name"]), code="link_no_site")
    if psl.is_public_suffix(site):
        raise Refused(WORDS["site_suffix"].format(host=site, device=dev["name"]), code="link_no_site")
    _ensure_events()
    pr = _presence_of(row["id"])
    if pr["known"] and (not pr["online"] or pr["paused"]):
        e = Unavailable(_offline_words(dev), code="member_offline") if not pr["online"] else \
            Unavailable(WORDS["paused"].format(device=dev["name"]), code="link_paused")
        e.why = "offline" if not pr["online"] else "paused"
        raise e
    base = _relay_url(wait=False)
    if not base:
        if not_entitled():
            raise Refused(WORDS["not_entitled"], code="link_not_entitled")
        raise Unavailable(WORDS["no_relay"])
    sid = "ses_" + secrets.token_hex(12)
    inst = install()
    note = N.seal_note(install_key(), N.unb64u(row["pubkey"]), N.APP_TO_DEVICE, inst, row["id"],
                       {"t": "open", "session_id": sid, "business": bid, "business_name": _business_name(bid),
                        "site": site, "initiator": initiator if initiator in ("robot", "member", "agent") else "robot",
                        "reason": _clean(reason, 300)})
    try:
        status, data = _call("POST", "/sessions", body={"session_id": sid, "device_id": row["id"], "business": bid,
                                                       "site": site, "note": note}, timeout=SESSION_TIMEOUT_S)
        headers = _headers()
    except RelayError as e:
        if e.status == 404 and e.code == "not_found":
            _revoked(row["id"], "relay")
        raise _refusal(e, dev, site) from None
    if status == 202:
        if site_allowed(bid, site) is True:
            try:
                browser.taken_over(bid, inferred=True)
            except Exception as e:
                _log(f"{bid} not marked as taken over: {type(e).__name__}")
            raise browser.HumanInControl(WORDS["signing_in"].format(device=dev["name"]))
        raise Unavailable(WORDS["pending"].format(site=site, device=dev["name"]), code="link_pending")
    if status != 201:
        raise Unavailable(WORDS["relay_down"])
    try:
        browser.inferred_handoff_end(bid, "the member's computer took the browser again",
                                     release_control=initiator != "member")
    except Exception as e:
        _log(f"{bid}: the inferred hand-off did not end ({type(e).__name__})")
    ln = _Link(sid, bid, dev, site, base, headers)
    with _lock:
        _links[sid] = ln
    db.x("INSERT INTO browser_link_sessions(id, business_id, device_id, site, started_at) VALUES(?,?,?,?,?)",
         (sid, bid, row["id"], site, time.time()))
    _open_link(ln, first=True, budget=HANDSHAKE_FIRST_S if wait_s is None else wait_s)
    _log(f"session {sid} started for {bid} on {row['id']}")
    return ln.view()


def _last_site(bid: str) -> str:
    """The site of the business's last session on the member's computer: what its window shows when a robot's command reopens it without a URL (its parked pages, a reopen after a sign-in)."""
    r = db.q1("SELECT site FROM browser_link_sessions WHERE business_id=? AND site!='' ORDER BY started_at DESC "
              "LIMIT 1", (bid,))
    return str(r["site"]) if r else ""


def _closed_reason(session_id: str, wait: float) -> str:
    """The reason the relay closed this session with (its `session_closed` event), waited for up to `wait` s."""
    end = time.monotonic() + wait
    while True:
        with _lock:
            got = _closed.get(session_id)
        if got is not None or time.monotonic() >= end:
            return got[0] if got else ""
        time.sleep(0.05)


def _open_link(ln: _Link, first: bool, budget: float | None = None) -> None:
    """Dial and handshake on the connector's loop within `budget` seconds (HANDSHAKE_S by default)."""
    budget = HANDSHAKE_S if budget is None else budget
    ra = 0.0
    try:
        _connector().call(_connector().open(ln, budget), budget + 5)
    except _HandshakeFailed as e:
        why, ra = e.why, e.retry_after
    except Exception:
        why = "no_stream"
    else:
        return
    if why == "gone":
        why = _session_end(1000, _closed_reason(ln.sid, SESSION_END_WAIT_S)) or why
    if first or why not in DIAL_AGAIN:
        _finish(ln.sid, "computer_" + why if why in ("no_browser", "starting", "paused", "ended") else why, True)
    else:
        _still_dropped(ln)
    if why == "key_mismatch":
        e = Unavailable(WORDS["key_mismatch"].format(device=ln.device_name))
    elif why == "auth":
        e = Unavailable(WORDS["relay_refused"])
    elif why == "not_entitled":
        _plan_answer(True)
        e = Refused(WORDS["not_entitled"], code="link_not_entitled")
    elif why in ("gone", "ended"):
        e = Unavailable(WORDS["dropped"].format(device=ln.device_name), code="link_failed" if first else None)
    elif why == "no_browser":
        e = Unavailable(WORDS["no_browser"].format(device=ln.device_name))
    elif why == "starting":
        e = Unavailable(WORDS["starting"].format(device=ln.device_name), code="link_failed",
                        retry_at=time.time() + STARTING_AGAIN_S)
    elif why == "paused":
        e = Unavailable(WORDS["paused"].format(device=ln.device_name), code="link_paused")
    elif why == "relay_busy":
        e = Unavailable(WORDS["relay_busy"].format(wait=_wait_words(ra or 5)), code="link_busy",
                        retry_at=time.time() + (ra or 5))
    elif why == "bytes_cap":
        e = Unavailable(WORDS["bytes_cap"].format(device=ln.device_name), code="link_busy")
    else:
        e = Unavailable(WORDS["no_stream"].format(device=ln.device_name), code="link_failed" if first else None)
    e.why = why
    raise e from None


def _still_dropped(ln: _Link) -> None:
    ln.state = "dropped"
    ln.dropped_at = ln.dropped_at or time.time()
    c = _connector()
    left = max(0.0, REATTACH_S - (time.time() - ln.dropped_at))
    c.loop.call_soon_threadsafe(c._expire_later, ln, left)


def reattach(session_id: str) -> dict:
    """The same session again after its stream dropped (a relay restart, a lost link) within REATTACH_S: a new handshake and a new loopback URL; the computer kept the window."""
    if _seam():
        return _seam_session("", _seam())
    with _lock:
        ln = _links.get(session_id)
    if ln is None or ln.state == "closed" or (ln.dropped_at and time.time() - ln.dropped_at > REATTACH_S):
        raise Unavailable(WORDS["dropped"].format(device=ln.device_name if ln else "?"))
    pr = _presence_of(ln.device_id)
    dev = {"name": ln.device_name, "last_seen": pr.get("last_seen")}
    if pr["known"] and (not pr["online"] or pr["paused"]):
        e = Unavailable(_offline_words(dev), code="member_offline") if not pr["online"] else \
            Unavailable(WORDS["paused"].format(device=ln.device_name), code="link_paused")
        e.why = "offline" if not pr["online"] else "paused"
        raise e
    try:
        ln.headers = _headers()
    except RelayError:
        raise Unavailable(WORDS["relay_refused"]) from None
    try:
        _open_link(ln, first=False)
    except Unavailable as e:
        if getattr(e, "why", "") == "no_stream":
            _set_presence(ln.device_id, answer=True, online=False, paused=False, idle_s=None,
                          last_seen=ln.dropped_at or time.time())
        raise
    _log(f"session {session_id} reattached (attempt {ln.attempt})")
    return ln.view()


def stop(session_id: str, reason: str) -> None:
    """End a session: its listener and stream close here, DELETE /sessions at the relay (in the background)."""
    if not session_id or session_id.startswith("seam"):
        return
    with _lock:
        ln = _links.get(session_id)
    if ln is not None and ln.state != "closed":
        try:
            _connector().call(_connector().close(ln, _clean(reason, 40) or "closed"), 5)
        except Exception:
            pass
    _finish(session_id, _clean(reason, 40) or "closed", True)


def open_tab(session_id: str, timeout: float = CLOSE_TABS_S) -> str:
    """An empty robots' tab opened in the background of an attached session's window → its target id ('' when the computer did not open one)."""
    with _lock:
        ln = _links.get(session_id or "")
    if ln is None or ln.state != "attached":
        return ""
    c = _connector()
    try:
        got = c.call(c.own_call(ln, "Target.createTarget", {"url": "about:blank", "background": True}), timeout)
    except Exception as e:
        print(f"[browser-link] no tab opened for {session_id}: {type(e).__name__}", flush=True)
        return ""
    return str((got.get("result") or {}).get("targetId") or "")



def _upload_call(bid: str, method: str, params: dict, timeout: float | None = None) -> dict:
    ln = _live_for(bid)
    if ln is None or ln.state != "attached":
        raise browser.Temporary(WORDS["upload_link"])
    c, since = _connector(), time.time()
    try:
        got = c.call(c.own_call(ln, method, params), timeout or UPLOAD_PART_S)
    except TimeoutError:
        raise browser.Temporary(WORDS["upload_slow"]) from None
    except Exception as e:
        _log(f"{bid}: {method} got no answer ({type(e).__name__})")
        raise browser.Temporary(WORDS["upload_link"]) from None
    err = got.get("error")
    if not err:
        res = got.get("result")
        return res if isinstance(res, dict) else {}
    err = err if isinstance(err, dict) else {}
    words, data = str(err.get("message") or "")[:1000].strip(), err.get("data")
    code = str(data.get("code") or "") if isinstance(data, dict) else ""
    if code.startswith("upload_"):
        raise Refused(words, code if code in UPLOAD_CODES else UPLOAD_REFUSED)
    if words.startswith(f"Browser Link does not allow {method}") or "wasn't found" in words:
        raise Refused(WORDS["upload_old"], "upload_old")
    ref = rule_refusal(bid, RuntimeError(words), since)
    if ref is None:
        ref = browser.Temporary(words) if _AGAIN in words else ValueError(words or WORDS["upload_link"])
    raise ref


def upload_rules(bid: str) -> dict:
    """The member's upload rules as the computer has them now ({rule, sites}); kept for the screens too."""
    ln, got = _live_for(bid), _upload_rules(_upload_call(bid, "BrowserLink.uploadRules", {}))
    if got is None:
        raise Refused(WORDS["upload_old"], "upload_old")
    with _lock:
        rec = (_load_sites().get(bid) or {}).get(ln.device_id if ln else "")
        new = isinstance(rec, dict) and rec.get("uploads") != got
        if new:
            rec["uploads"] = got
    if new:
        _keep_sites()
        _changed()
    return got


def list_uploads(bid: str, site: str, folder: str = "", path: str = "") -> dict:
    """The folders of the computer whose files robots may upload to `site` ({folders: [{id, name}]}), or — `folder` — what is in one ({folder, path, entries: [{name, dir} | {name, size, modified}], more})."""
    if folder and not _FOLDER_ID.match(folder):
        raise ValueError(WORDS["upload_folder"].format(folder=_clean(folder, 60)))
    got = _upload_call(bid, "BrowserLink.listUploads",
                       {"site": site, **({"folder": folder} if folder else {}), **({"path": path} if path else {})})

    def one(f: Any) -> dict:
        f = f if isinstance(f, dict) else {}
        return {"id": _clean(f.get("id"), 40), "name": _clean(f.get("name"), 200)}
    if not folder:
        return {"folders": [one(f) for f in got.get("folders") or []]}
    return {"folder": one(got.get("folder")), "path": str(got.get("path") or ""), "more": got.get("more") is True,
            "entries": [{"name": str(e.get("name") or ""), **({"dir": True} if e.get("dir") else {
                k: e[k] for k in ("size", "modified") if e.get(k) is not None})}
                for e in got.get("entries") or [] if isinstance(e, dict) and e.get("name")]}


def folder_path(path: Any) -> str:
    """A path inside an allowed folder in its one spelling (a/b/c.jpg); ValueError for one that leaves it or cannot be one."""
    p = str(path or "")
    parts = p.split("/")
    if len(p) > 1000 or "\\" in p or any(ord(ch) < 32 for ch in p) or any(x in ("", ".", "..") for x in parts):
        raise ValueError(WORDS["upload_path"].format(path=_clean(p, 120)))
    return p


_MIMES = {"webp": "image/webp", "avif": "image/avif", "heic": "image/heic", "heif": "image/heif", "jfif": "image/jpeg"}


def folder_file(spec: Any) -> dict:
    """`f1/lamps/front.jpg`, a robot's name for a file of an allowed folder → {name, mimeType, ref, folder, path}."""
    folder, _, rest = str(spec or "").partition("/")
    if not _FOLDER_ID.match(folder) or not rest:
        raise ValueError(WORDS["upload_path"].format(path=_clean(spec, 120)))
    try:
        path = folder_path(rest)
    except ValueError:
        raise ValueError(WORDS["upload_path"].format(path=_clean(spec, 120))) from None
    name = path.rsplit("/", 1)[-1]
    return {"name": name, "mimeType": _MIMES.get(name.rsplit(".", 1)[-1].lower()) or mimetypes.guess_type(name)[0] or
            "application/octet-stream",
            "ref": f"folder:{folder}/{path}", "folder": folder, "path": path}


def put_upload(bid: str, site: str, name: str, data: bytes, until: float | None = None) -> str:
    """A file of the app's sent to the computer in parts, for a page of `site` → its reference (`put:<id>`)."""
    uid, at, until = "", 0, until or time.time() + UPLOAD_SEND_S
    while True:
        part = data[at:at + UPLOAD_PART]
        left = until - time.time()
        if left <= 0:
            raise browser.Temporary(WORDS["upload_slow"])
        got = _upload_call(bid, "BrowserLink.putUpload", {
            "site": site, "name": name, "size": len(data), "offset": at, **({"id": uid} if uid else {}),
            "data": base64.b64encode(part).decode("ascii")}, min(left, UPLOAD_PART_S))
        uid, at = uid or str(got.get("id") or ""), at + len(part)
        if not uid or got.get("received") != at or bool(got.get("done")) != (at >= len(data)):
            raise browser.Temporary(WORDS["upload_odd"].format(name=_clean(name, 80)))
        if at >= len(data):
            return f"put:{uid}"


def send_files(bid: str, site: str, files: list[dict]) -> list[dict]:
    until, out = time.time() + UPLOAD_SEND_S, []
    for folder, path in dict.fromkeys((f["folder"], f["path"].rpartition("/")[0]) for f in files if f.get("ref")):
        list_uploads(bid, site, folder, path)
    for f in files:
        ref = f.get("ref") or put_upload(bid, site, f["name"], f["buffer"], until)
        out.append({"name": f["name"], "mimeType": f["mimeType"], "ref": ref})
    return out


def chooser_since(bid: str, since: float) -> bool:
    """Whether the computer closed a file window of a robots' tab since `since`."""
    with _lock:
        return any(b.get("method") == "file_chooser" and b["at"] >= since for b in _blocked_hist.get(bid) or [])


def chooser_used(bid: str) -> None:
    with _lock:
        if kept := [n for n in _closed_notes.get(bid) or [] if n["method"] != "file_chooser"]:
            _closed_notes[bid] = kept
        else:
            _closed_notes.pop(bid, None)
        if (_blocked.get(bid) or {}).get("method") == "file_chooser":
            _blocked.pop(bid, None)


def close_tabs(session_id: str, target_ids: list[str], keep_window: bool, timeout: float = CLOSE_TABS_S) -> bool:
    """Close robots' tabs of an attached session by their target ids — beside Playwright, from any thread: the browser watchdog's, whose worker waits inside a page that never answers."""
    with _lock:
        ln = _links.get(session_id or "")
    ids = [t for t in target_ids if t]
    if ln is None or ln.state != "attached" or not ids:
        return False

    async def run() -> bool:
        c = _connector()
        if keep_window:
            await c.own_call(ln, "Target.createTarget", {"url": "about:blank", "background": True})
        got = [await c.own_call(ln, "Target.closeTarget", {"targetId": t}) for t in ids]
        return all("error" not in g for g in got)

    try:
        return bool(_connector().call(run(), timeout))
    except Exception as e:
        print(f"[browser-link] tabs of {session_id} not closed: {type(e).__name__}", flush=True)
        return False


def _finish(session_id: str, reason: str, tell_relay: bool) -> None:
    with _lock:
        ln = _links.pop(session_id, None)
        if ln is not None:
            ln.state = "closed"
            _old_secrets.extend(sorted(ln.secrets))
            del _old_secrets[:-RECENT_SECRETS * 3]
    up, down = (ln.bytes_up, ln.bytes_down) if ln else (0, 0)
    try:
        db.x("UPDATE browser_link_sessions SET stopped_at=?, stop_reason=?, bytes_up=bytes_up+?, "
             "bytes_down=bytes_down+? WHERE id=? AND stopped_at IS NULL", (time.time(), reason, up, down, session_id))
    except Exception:
        pass
    if tell_relay and ln is not None:
        threading.Thread(target=_delete_session, args=(session_id,), daemon=True,
                         name="browser-link-stop").start()


def _delete_session(session_id: str) -> None:
    try:
        _call("DELETE", f"/sessions/{session_id}")
    except RelayError:
        pass


def session_closed(session_id: str, reason: str) -> None:
    with _lock:
        _closed[session_id] = (_clean(reason, 40), time.time())
        for old in list(_closed)[:-256]:
            _closed.pop(old, None)
        ln = _links.get(session_id)
    if ln is None:
        return
    try:
        _connector().call(_connector().close(ln, reason), 5)
    except Exception:
        pass
    _finish(session_id, _clean(reason, 40) or "closed", False)
    _fire("session_closed", session_id, reason)


def session(session_id: str) -> dict | None:
    with _lock:
        ln = _links.get(session_id)
    if ln is None:
        return None
    return {"id": ln.sid, "business": ln.bid, "device": ln.device_id, "state": ln.state, "attempt": ln.attempt,
            "why": ln.why, "bytes_up": ln.bytes_up, "bytes_down": ln.bytes_down}


def _live_for(bid: str) -> _Link | None:
    with _lock:
        return next((ln for ln in _links.values() if ln.bid == bid and ln.state in ("ready", "attached")), None)


def handoff(bid: str, reason: str, mode: str) -> dict:
    if mode not in ("in_place", "signin"):
        raise ValueError(WORDS["handoff_mode"])
    reason = _clean(reason, 300)
    return _tell(bid, {"t": "handoff", "business": bid, "reason": reason, "mode": mode},
                 lambda ln: {"t": "handoff", "business": bid, "session_id": ln.sid if ln else "", "reason": reason,
                             "mode": mode})


def give_back(bid: str) -> dict:
    return _tell(bid, {"t": "give_back", "business": bid}, lambda ln: {"t": "give_back", "business": bid})


def _tell(bid: str, record: dict, note: Callable[[_Link | None], dict]) -> dict:
    if _seam():
        return {"device": WORDS["seam_device"], "via": "seam"}
    ln = _live_for(bid)
    if ln is not None:
        try:
            _connector().call(_connector().control(ln, record), 5)
            return {"device": ln.device_name, "via": "stream"}
        except Exception:
            pass
    row = next((r for r in _device_rows() if not r.get("revoked_at")), None)
    if not row:
        raise Unavailable(WORDS["handoff_none"])
    sealed = N.seal_note(install_key(), N.unb64u(row["pubkey"]), N.APP_TO_DEVICE, install(), row["id"], note(ln))
    for again in (True, False):
        try:
            _call("POST", f"/devices/{row['id']}/notes", body={"note": sealed})
            break
        except RelayError as e:
            if again and e.status == 429 and e.code == "too_many_requests" and e.retry_after <= NOTE_RETRY_MAX_S:
                time.sleep(max(e.retry_after, 0.5))
                continue
            raise _refusal(e, {**_view(row), "pubkey": row["pubkey"]}, "") from None
    return {"device": row["name"], "via": "note"}


def secret_values() -> list[str]:
    out = set()
    with _lock:
        for ln in _links.values():
            out.update(ln.secrets)
        out.update(_old_secrets)
        for k in ("link", "code"):
            if _pair.get(k):
                out.add(str(_pair[k]))
    if _seam():
        out.add(_seam())
    return sorted((v for v in out if len(v) >= 6), key=len, reverse=True)


def shutdown() -> None:
    """Stop every session, the events poll and the connector (tests; the app's exit)."""
    with _lock:
        sids = list(_links)
    for sid in sids:
        stop(sid, "shutdown")
    with _lock:
        _ev["gen"] += 1
        _ev["stop"].set()
        _ev["thread"] = None
        _pair.clear()
        box = list(_connector_box)
        _connector_box.clear()
    for c in box:
        c.stop()


def reset() -> None:
    """Forget every cache (tests): presence, discovery, sites, the pairing, the device rows' copy, the key's copy."""
    global _sites
    shutdown()
    with _lock:
        _presence.clear()
        _disc.update(at=0.0, url="", min_version="", why="", probing=False, loaded=False, last_url="")
        _plan.update(no=False, at=0.0, loaded=False)
        _sites = None
        _blocked.clear()
        _blocked_hist.clear()
        _closed_notes.clear()
        _closed.clear()
        _refused_notes.clear()
        _old_secrets.clear()
        _held.clear()
    _nonces.clear()
    try:
        db.set_setting(EVENTS_SETTING, None)
    except Exception:
        pass
    _devices_changed()
    _reset_surfaces()
    with _key_lock:
        _key.clear()



def _device_line(d: dict) -> str:
    if not_entitled() and not _seam():
        return WORDS["pair_not_entitled"]
    if d["online"]:
        return WORDS["s_paused"] if d["paused"] else WORDS["s_online"]
    since = _since(_ts(d.get("last_seen")))
    return WORDS["s_offline"].format(since=since) if since else WORDS["s_offline_unknown"]


def menu_item() -> dict:
    if not enabled():
        return {}
    if not offered() and not device_for(""):
        return {}
    d = device_for("")
    if not d:
        return {"label": WORDS["menu_download"], "tip": WORDS["menu_tip_none"], "state": "none",
                "href": SETTINGS_HREF}
    key = "menu_tip_paused" if d["online"] and d["paused"] else "menu_tip_online" if d["online"] else \
        "menu_tip_offline"
    return {"label": WORDS["menu_paired"], "tip": WORDS[key].format(device=d["name"]),
            "state": "online" if d["online"] else "offline", "href": SETTINGS_HREF}


_OS_NAMES = {"windows": "Windows", "darwin": "macOS", "macos": "macOS", "linux": "Linux"}
SYSTEMS = (("windows", "Windows"), ("macos", "macOS"), ("linux", "Linux"))
LIMITED_DAYS = 14


def _limited_sites(now: float | None = None) -> set[str]:
    try:
        since = (now or time.time()) - LIMITED_DAYS * 86400
        return {r["site"] for r in db.q("SELECT DISTINCT site FROM browser_site_limits WHERE set_at>?", (since,))}
    except Exception:
        return set()


def _site_rows() -> dict[str, dict]:
    """browser_sites' rows that still hold (a ladder rung or the member's computer), newest first."""
    try:
        return {r["site"]: dict(r) for r in db.q(
            f"SELECT site, rung, only, by, set_at FROM browser_sites WHERE {cloud_browser.LIVE_ROW} ORDER BY set_at "
            "DESC LIMIT 60", (time.time(),))}
    except Exception:
        return {}


def sites_view() -> list[dict]:
    rows, here = _site_rows(), available()
    st = _offer_state()
    bids: dict[str, set] = {}
    for s, rec in st["sites"].items():
        bids.setdefault(s, set()).update(rec.get("bids") or [])
    with _lock:
        bids_kept = list(_load_sites())
    approvals = {b: _sites_of(b) for b in bids_kept}
    for b, v in approvals.items():
        for s in v.get("allowed") or []:
            bids.setdefault(s, set()).add(b)
    limited = _limited_sites()
    names: dict[str, str] = {}
    out = []
    for s in sorted(set(rows) | set(bids)):
        r = rows.get(s) or {}
        rung = r.get("rung") if r.get("rung") in cloud_browser.SITE_RUNGS else "local"
        if not here and rung != cloud_browser.MEMBER:
            continue
        only = bool(r.get("only"))
        warn = WORDS["offer_rate_line"].format(site=s) if s in limited else ""
        acts = []
        if rung != cloud_browser.MEMBER:
            acts.append({"choice": "member", "label": WORDS["s_site_move"], "tip": WORDS["s_site_move_tip"],
                         "warn": warn})
        if not only and here:
            acts.append({"choice": "only", "label": WORDS["s_site_only"], "tip": WORDS["s_site_only_tip"],
                         "warn": warn if rung != cloud_browser.MEMBER else ""})
        if rung == cloud_browser.MEMBER:
            acts.append({"choice": "off", "label": WORDS["s_site_off"], "tip": WORDS["s_site_off_tip"], "warn": ""})
        for b in bids.get(s, ()):
            if b not in names:
                names[b] = _business_name(b) if _is_business(b) else ""
        out.append({"site": s, "rung": rung, "only": only,
                    "line": WORDS["s_site_only_line"] if only else WORDS[f"s_site_{rung}"],
                    "limited": WORDS["s_site_limited"] if s in limited else "",
                    "businesses": sorted(n for n in (names[b] for b in bids.get(s, ())) if n), "actions": acts})
    return out


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _some(items: list[str], most: int) -> str:
    """The first `most` of a list, in words."""
    return _and(items if len(items) <= most + 1 else [*items[:most], WORDS["u_more"].format(n=len(items) - most)])


def upload_line(rule: dict) -> str:
    """One upload rule in words (the one place that words it)."""
    if rule["mode"] != "rules":
        return WORDS[f"u_{rule['mode']}"]
    if rule["types"] == "only" and not rule["ext"]:
        return WORDS["u_no_type"]
    names = [f"“{f['name']}”" for f in rule["folders"]]
    places = [*([WORDS["u_app"]] if rule["app"] else []),
              *([WORDS["u_folder" if len(names) == 1 else "u_folders"].format(names=_some(names, 6))] if names else [])]
    if not places:
        return WORDS["u_nothing"]
    ext = [f".{x}" for x in rule["ext"]]
    types = WORDS["u_any" if rule["types"] == "any" or not ext else f"u_{rule['types']}"]
    return WORDS["u_rules"].format(types=types.format(ext=_some(ext, 12)) if ext else types, places=" and ".join(places))


def uploads_view() -> dict:
    with _lock:
        bids = list(_load_sites())
    rows = [{"business": bid, "name": _business_name(bid), "line": upload_line(up["rule"]),
             "sites": [{"site": s, "line": upload_line(r)} for s, r in up["sites"].items()]}
            for bid in bids if (up := uploads_of(bid)) and _is_business(bid)]
    return {"title": WORDS["s_uploads"], "hint": WORDS["s_uploads_hint"],
            "rows": sorted(rows, key=lambda r: (r["name"].lower(), r["business"]))} if rows else {}


def settings_view() -> dict:
    if not enabled():
        return {}
    if not available() and not not_entitled() and not psl.error():
        rows = sites_view()
        return {"id": "set-browser-link", "title": WORDS["s_title"], "intro": WORDS["s_intro"], "available": False,
                "unavailable": WORDS["s_unavailable"],
                **({"sites": {"title": WORDS["s_sites"], "none": WORDS["s_sites_none"], "rows": rows}} if rows else {})}
    ds = devices()
    with _lock:
        bids_kept = list(_load_sites())
    sites = {b: {"allowed": list(v.get("allowed") or []), "denied": list(v.get("denied") or [])}
             for b, v in ((b, _sites_of(b)) for b in bids_kept) if v}
    uploads = uploads_view()
    return {
        "id": "set-browser-link", "title": WORDS["s_title"], "intro": WORDS["s_intro"], "leaves": WORDS["s_leaves"],
        "available": bool(_seam() or relay() or not_entitled()) and not psl.error(),
        "unavailable": WORDS["s_no_psl"] if psl.error() else WORDS["pair_not_entitled"] if (
            not _seam() and not_entitled()) else "" if (_seam() or relay()) else WORDS["s_unavailable"],
        "seam": WORDS["s_seam"] if _seam() else "",
        "download": {"page": DOWNLOAD_PAGE, "label": WORDS["s_download"], "other": WORDS["s_download_other"],
                     "systems": [{"os": k, "label": v, "href": f"{DOWNLOAD_PAGE}#{k}",
                                  "button": WORDS["s_download"].format(os=v)} for k, v in SYSTEMS]},
        "pair": {"label": WORDS["s_pair"], "tip": WORDS["s_pair_tip"], "code_label": WORDS["s_code"],
                 "label_mac": WORDS["s_pair_mac"], "tip_mac": WORDS["s_pair_mac_tip"],
                 "code_label_mac": WORDS["s_code_mac"],
                 "open": WORDS["s_open"], "open_tip": WORDS["s_open_tip"], "copy": WORDS["s_copy"],
                 "copied": WORDS["s_copied"], "state": pair_state()},
        "devices": [{"id": d["id"], "name": d["name"], "os": _OS_NAMES.get(d["os"].lower(), d["os"]),
                     "version": d["version"], "online": d["online"], "paused": d["paused"], "line": _device_line(d),
                     "version_line": WORDS["s_version"].format(version=d["version"]) if d["version"] else "",
                     "disconnect": WORDS["s_disconnect"], "disconnect_tip": WORDS["s_disconnect_tip"],
                     "confirm": WORDS["s_disconnect_confirm"].format(device=d["name"])} for d in ds],
        "none": "" if ds else WORDS["s_none"],
        "switches": [
            {"key": "browser_link_first", "label": WORDS["s_first"], "tip": WORDS["s_first_tip"],
             "value": setting("browser_link_first")},
            {"key": "browser_link_offline", "label": WORDS["s_when_off"], "tip": WORDS["s_when_off_tip"],
             "value": setting("browser_link_offline"),
             "options": [{"value": "paid", "label": WORDS["s_off_paid"]},
                         {"value": "wait", "label": WORDS["s_off_wait"]}]},
            {"key": "browser_link_offer", "label": WORDS["s_offer"], "tip": WORDS["s_offer_tip"],
             "value": setting("browser_link_offer")}],
        "sites": {"title": WORDS["s_sites"], "allowed": WORDS["s_allowed"], "denied": WORDS["s_denied"],
                  "none": WORDS["s_sites_none"], "rows": sites_view(), "by_business": sites},
        **({"uploads": uploads} if uploads else {}),
    }


def instead_action() -> dict | None:
    if not offered() or device_for(""):
        return None
    return {"label": WORDS["instead"], "url": SETTINGS_HREF, "tip": WORDS["instead_tip"]}


def _offer_banner(bid: str) -> dict | None:
    """The Browser tab's banner while one of this business's sites is in the open offer."""
    st = _offer_state()
    mine = sorted(s for s, rec in st["sites"].items() if bid in (rec.get("bids") or []))
    if not mine or not open_question():
        return None
    return {"text": WORDS["b_offer"].format(sites=", ".join(mine)), "label": WORDS["b_offer_button"],
            "href": SETTINGS_HREF, "tip": WORDS["offer_download_tip"]}


def business_view(bid: str) -> dict:
    if not enabled():
        return {}
    d = device_for(bid)
    why = why_not(bid)
    ln = _live_for(bid)
    line = WORDS["line"].format(device=d["name"]) if d and ln else ""
    return {"usable": why == "", "why": why, "device": ({k: d[k] for k in ("id", "name", "os", "online", "paused")}
                                                       if d else None),
            "line": line, "session": session(ln.sid) if ln else None, "blocked": last_blocked(bid),
            "offer": _offer_banner(bid), "instead": instead_action(), "waiting": waiting(bid)}



WAIT_SHOW_S = 1800
DENIED_S = 6 * 3600
LINK_CODES = ("member_offline", "link_pending", "link_busy", "link_paused", "member_front")
FRONT_ASK_S = 30.0
FRONT_YES_S = 12 * 3600
FRONT_NO_S = 3600
FRONT_SETTING = "browser_link_front"
_waits: dict[str, dict] = {}
_denied: dict[tuple[str, str], float] = {}


def note_wait(bid: str, site: str, code: str, device: str = "") -> None:
    if not bid or code not in LINK_CODES:
        return
    s = _site_name(site)
    name = device or (device_for(bid) or {}).get("name") or ""
    with _lock:
        was, now = _waits.get(bid), time.time()
        since = was["since"] if was and was["code"] == code and now - was["at"] < WAIT_SHOW_S else now
        _waits[bid] = {"site": s, "code": code, "device": name, "at": now, "since": since}
    if code == "member_front":
        _ask_front(bid)
    if code == "link_pending" and s:
        from . import member_asks
        try:
            member_asks.link_site(bid, s, name or "?", WORDS["bell_pending"].format(name=_business_name(bid), site=s))
        except Exception as e:
            _log(f"{bid}: no task for {s} ({type(e).__name__})")
    if not was or was.get("code") != code:
        try:
            events.state(bid, "business")
        except Exception:
            pass


def clear_wait(bid: str, painted: bool = True) -> None:
    """A command ran on the member's computer: the business no longer waits for it."""
    with _lock:
        was = _waits.get(bid)
        if was and was["code"] == "member_front" and not painted:
            return
        _waits.pop(bid, None)
        front = painted and (bid not in _front_over or was and was["code"] == "member_front")
        if painted:
            _front_over.add(bid)
    if front:
        _front_done(bid)
    if was:
        try:
            events.state(bid, "business")
        except Exception:
            pass


def waiting(bid: str) -> dict | None:
    with _lock:
        w = dict(_waits.get(bid) or {})
    if not w or not enabled() or time.time() - float(w.get("at") or 0) > WAIT_SHOW_S:
        return None
    if w["code"] == "link_pending":
        if w["site"] and site_allowed(bid, w["site"]) is not None:
            return None
        text = WORDS["wait_pending"].format(site=w["site"] or "?", device=w["device"] or "?")
    elif w["code"] == "member_front":
        if not front_waits(bid):
            return None
        text = WORDS["wait_front"].format(device=w["device"] or "?")
    else:
        if w["code"] in ("member_offline", "link_paused") and usable(bid):
            return None
        text = WORDS["wait_computer"].format(device=w["device"] or "?")
    return {"text": text, "site": w["site"], "code": w["code"], "at": w["at"]}



_front_over: set[str] = set()


def _front_answer(bid: str) -> dict:
    """The member's answer that still holds for the computer serving the business now: {device, until, ok}, or {}."""
    rec = (db.get_setting(FRONT_SETTING, {}) or {}).get(bid)
    if not isinstance(rec, dict) or float(rec.get("until") or 0) <= time.time() or rec.get("device") != _serving(bid):
        return {}
    return rec


def front_allowed(bid: str) -> bool:
    """The member let the robots' tab come to the front of this business's window, over a tab of their own."""
    return bool(_front_answer(bid).get("ok"))


def front_declined(bid: str) -> float:
    rec = _front_answer(bid)
    return float(rec["until"]) if rec and not rec.get("ok") else 0.0


def front_waits(bid: str) -> bool:
    """Only the member can end this wait now: the computer cannot tell whether they are there, and no answer of theirs holds."""
    return enabled() and idle_unknown(bid) and not _front_answer(bid)


def front_about(bid: str) -> str:
    """What the question is about: the computer and their last answer (when that ran out, it is a new question)."""
    rec = (db.get_setting(FRONT_SETTING, {}) or {}).get(bid)
    last = rec.get("until") if isinstance(rec, dict) else 0
    return f"{_serving(bid)} {int(float(last or 0))}"


def _front_waiter(bid: str) -> dict:
    """A robot that ended its run over this wait, as `_for_the_link` reads it: now, whatever its question's age."""
    return {"bid": bid, "run_id": None, "site": "", "at": time.time()}


def front_parked(bid: str) -> bool:
    """The business stopped (`hcb blocked --reason need_user`) for the member's computer: only the question's end starts it again."""
    b = db.business(bid)
    return bool(b and b["status"] == "needs_user" and _for_the_link(bid, _front_waiter(bid)))


def front_question(bid: str, ask: bool = False) -> dict | None:
    """The open task `link_front` a stopped business waits on (orchestrator.waited_question): its robot ended its run over the member's tab."""
    from . import member_asks
    if not front_parked(bid):
        return None
    if ask:
        _ask_front(bid, now=True)
    return member_asks.front_task(bid)


def front_over(bid: str) -> None:
    """The question ended with no answer (the computer tells the idle time again, another one serves, it was removed): the robot that stopped for it is never left with nothing to wait for."""
    _resume_waiting({"waiting": [_front_waiter(bid)]}, WORDS["front_over_steer"])


def answer_front(bid: str, ok: bool) -> float:
    """The member's answer (member_asks: the task `link_front`): kept for FRONT_YES_S or FRONT_NO_S."""
    until = time.time() + (FRONT_YES_S if ok else FRONT_NO_S)
    with _lock:
        now = time.time()
        keep = {k: v for k, v in (db.get_setting(FRONT_SETTING, {}) or {}).items()
                if isinstance(v, dict) and now - float(v.get("until") or 0) < 7 * 86400}
        keep[bid] = {"device": _serving(bid), "until": until, "ok": bool(ok)}
        db.set_setting(FRONT_SETTING, keep)
    _resume_waiting({"waiting": [_front_waiter(bid)]}, WORDS["front_resume_steer" if ok else "front_no_steer"].format(
        device=(device_for(bid) or {}).get("name") or "?", until=time.strftime("%H:%M", time.localtime(until))))
    try:
        events.state(bid, "business")
    except Exception:
        pass
    return until


def _ask_front(bid: str, now: bool = False) -> None:
    """Ask the member once the robots' tab has waited FRONT_ASK_S (a computer that starts tells its idle time a moment later, and a tab of theirs may be gone again); `now`: at once, the robot stopped for it."""
    from . import member_asks
    with _lock:
        w = dict(_waits.get(bid) or {})
        _front_over.discard(bid)
    if w.get("code") != "member_front" or not front_waits(bid) or \
            not now and time.time() - w["since"] < FRONT_ASK_S:
        return
    try:
        member_asks.link_front(bid, w["device"] or "?")
    except Exception as e:
        _log(f"{bid}: the member was not asked about their tab ({type(e).__name__})")


def ask_fronts() -> None:
    now = time.time()
    with _lock:
        bids = [b for b, w in _waits.items() if w["code"] == "member_front" and now - w["at"] < WAIT_SHOW_S]
    for bid in bids:
        _ask_front(bid)


def _front_done(bid: str) -> None:
    """The robot's page was painted: nothing waits behind a tab of the member's any more."""
    from . import member_asks
    try:
        member_asks.link_front_over(bid)
    except Exception as e:
        _log(f"{bid}: the task about the member's tab was not closed ({type(e).__name__})")


def note_denied(bid: str, site: str) -> float:
    s = _site_name(site)
    until = time.time() + DENIED_S
    if bid and s:
        with _lock:
            _denied[(bid, s)] = until
            for k in [k for k, v in _denied.items() if v < time.time()]:
                _denied.pop(k, None)
        _approvals_over(bid)
    return until


def denied_until(bid: str, site: str) -> float:
    """When a remembered refusal of this site on the computer ends (0: none) — a later approval on the computer (its `sites` note) wins over it."""
    s = _site_name(site)
    with _lock:
        until = _denied.get((bid, s), 0.0)
    rec = _sites_of(bid)
    if until <= time.time() or s in (rec.get("allowed") or []):
        return 0.0
    return until


def denied_words(words: str, site: str, until: float) -> str:
    return WORDS["denied_kept"].format(words=words, site=_site_name(site) or site,
                                       until=time.strftime("%H:%M", time.localtime(until)))


def _reset_surfaces() -> None:
    with _lock:
        _waits.clear()
        _front_over.clear()
        _denied.clear()



OFFER_TRIGGERS = ("wall", "wall_top", "robot", "deferred", "fetch", "only")
PAID_TRIGGERS = ("wall", "wall_top")
DEFERRED_SETTING = "browser_link_deferred"
DEFERRED_TWICE = 2
DEFERRED_KEEP_S = 14 * 86400
OFFER_ROBOT_SITES = 5
WAITING_KEEP_S = 86400


def _offer_state() -> dict:
    try:
        st = db.get_setting(OFFER_STATE, {})
    except Exception:
        st = {}
    st = st if isinstance(st, dict) else {}
    for k, d in (("sites", {}), ("declined", {}), ("not_now_until", 0.0), ("never", False), ("task_id", None),
                 ("waiting", []), ("snoozed", []), ("robot_named", {})):
        st.setdefault(k, d)
    if not isinstance(st["robot_named"], dict):
        st["robot_named"] = {}
    return st


def open_question() -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE business_id IS NULL AND category=? AND status='open' ORDER BY id DESC "
                 "LIMIT 1", (CATEGORY,))


def _offer_text(st: dict) -> tuple[str, str]:
    sites = st["sites"]
    names = sorted(sites)
    listed = []
    for s in names:
        biz = ", ".join(n for n in (_business_name(b) for b in sites[s].get("bids") or [] if _is_business(b)) if n)
        listed.append(WORDS["offer_site"].format(site=s, business=biz) if biz else s)
    title = WORDS["offer_title_one"].format(site=names[0]) if len(names) == 1 else \
        WORDS["offer_title_many"].format(n=len(names))
    body = WORDS["offer_body"].format(sites=", ".join(listed))
    paid = [s for s in names if sites[s].get("trigger") in PAID_TRIGGERS]
    if paid:
        body += " " + WORDS["offer_paid_line"].format(sites=", ".join(paid))
    only = [s for s in names if sites[s].get("trigger") == "only"]
    if only:
        body += " " + WORDS["offer_only_line"].format(sites=", ".join(only))
    for s in names:
        if sites[s].get("rate_limited"):
            body += " " + WORDS["offer_rate_line"].format(site=s)
    d = device_for("")
    if d and not d["online"]:
        body += " " + WORDS["offer_offline_line"].format(device=d["name"])
    return title, body


def offer(site: str, bid: str, reason: str, trigger: str, rate_limited: bool = False,
          run_id: str | None = None) -> dict:
    """Raise the offer of Browser Link for a site that blocks HyperC's browsers, or add the site (and its business) to the open one — refreshed in place, never a second question; the bell once per new site."""
    if trigger not in OFFER_TRIGGERS:
        raise ValueError(f"an offer's trigger is one of {OFFER_TRIGGERS}")
    s = _site_name(site)
    out = {"question": None, "raised": False, "refreshed": False, "why": ""}
    if not enabled() or not setting("browser_link_offer"):
        return {**out, "why": "off"}
    if not offered():
        return {**out, "why": "no_relay"}
    if not s:
        return {**out, "why": "no_site"}
    st = _offer_state()
    now = time.time()
    if st["never"]:
        return {**out, "why": "never"}
    if s in st["declined"]:
        return {**out, "why": "declined"}
    d = device_for(bid)
    if d and d["online"]:
        return {**out, "why": "paired"}
    rate_limited = bool(rate_limited) or s in _limited_sites()
    if rate_limited and trigger != "robot":
        return {**out, "why": "rate_limited"}
    new_site = s not in st["sites"]
    if now < float(st["not_now_until"] or 0) and not (trigger == "robot" and new_site and s not in st["snoozed"]):
        return {**out, "why": "snoozed"}
    if trigger == "robot" and new_site and bid:
        named = [t for t in (st["robot_named"].get(bid) or []) if now - float(t) < 86400]
        if len(named) >= OFFER_ROBOT_SITES:
            return {**out, "why": "robot_cap"}
        st["robot_named"][bid] = named + [now]
        st["robot_named"] = {k: v for k, v in st["robot_named"].items()
                             if v and now - float(v[-1]) < 86400}
    rec = st["sites"].setdefault(s, {"bids": [], "trigger": trigger, "reason": "", "at": now, "rate_limited": False})
    if bid and bid not in rec["bids"]:
        rec["bids"].append(bid)
    rec["reason"] = _clean(reason, 300) or rec.get("reason") or ""
    rec["rate_limited"] = bool(rec.get("rate_limited") or rate_limited)
    if trigger in PAID_TRIGGERS + ("only",) and rec.get("trigger") not in PAID_TRIGGERS:
        rec["trigger"] = trigger
    if trigger == "robot" and bid:
        st["waiting"] = [w for w in st["waiting"] if not (isinstance(w, dict) and w.get("bid") == bid and
                                                           w.get("run_id") == run_id and w.get("site") == s)]
        st["waiting"].append({"bid": bid, "run_id": run_id or None, "site": s, "at": now})
    title, body = _offer_text(st)
    ref = _offer_ref(st["sites"])
    q = open_question()
    if q:
        db.x("UPDATE tasks SET title=?, body=?, ref=?, updated_at=? WHERE id=? AND status='open'",
             (title, body, ref, now, q["id"]))
        tid, out["refreshed"] = q["id"], True
    else:
        tid = db.insert("tasks", {"business_id": None, "list": "question", "category": CATEGORY, "ref": ref,
                                  "title": title, "body": body,
                                  "options": db.jdump([WORDS["offer_paid"], WORDS["offer_later"],
                                                       WORDS["offer_never"]]),
                                  "links": db.jdump([{"title": WORDS["offer_download"], "url": SETTINGS_HREF}]),
                                  "owner": "user", "status": "open", "created_by": "supervisor", "holds": "nothing",
                                  "created_at": now, "updated_at": now})
        out["raised"] = True
        _journal(f"offer:{tid}", None, "open", why=trigger)
    if new_site:
        try:
            db.notify(None, "info", WORDS["offer_bell"].format(site=s), task_id=tid)
        except Exception:
            pass
    st["task_id"] = tid
    db.set_setting(OFFER_STATE, st)
    try:
        events.state(None, "tasks")
    except Exception:
        pass
    return {**out, "question": tid}


REF_MAX = 500


def _offer_ref(sites: dict) -> str:
    out = "link:"
    for i, s in enumerate(sorted(sites)):
        part = ("," if i else "") + s
        if len(out) + len(part) > REF_MAX:
            break
        out += part
    return out


def offer_sites(bid: str | None = None) -> list[str]:
    """The sites the open offer lists (those of one business with `bid`)."""
    if not open_question():
        return []
    st = _offer_state()
    return sorted(s for s, rec in st["sites"].items() if bid is None or bid in (rec.get("bids") or []))


def action(t: dict) -> dict:
    """The offer card's primary button: Download Browser Link → Settings → Browser."""
    return {"label": WORDS["offer_download"], "url": SETTINGS_HREF, "tip": WORDS["offer_download_tip"]}


def source(t: dict) -> dict:
    """The Tasks list's source chip of the offer (a machine-wide question): it opens the Settings card."""
    return {"business_id": None, "business_name": "", "market_name": "", "variant_label": "", "ref_label": "",
            "href": SETTINGS_HREF, "label": WORDS["s_title"], "tip": WORDS["offer_download_tip"]}


def _for_the_link(bid: str, entry: dict) -> bool:
    from . import orchestrator
    if time.time() - float(entry.get("at") or 0) > WAITING_KEEP_S:
        return False
    last = orchestrator.last_main(bid)
    if not last or last.get("signal") != "blocked":
        return False
    if entry.get("run_id") and last["id"] == entry["run_id"]:
        return True
    said = str(last.get("summary") or "").lower()
    site = str(entry.get("site") or "").lower()
    return bool((site and site in said) or "browser link" in said or re.search(
        r"\b(member'?s|their|my|your) (own )?computer\b", said))


def _general_question(bid: str, q: dict) -> bool:
    from . import orchestrator, risk_step
    last = orchestrator.last_main(bid) or {}
    return q.get("created_by") == "supervisor" and not q.get("ref") and not q.get("category") and \
        q.get("title") == risk_step.GENERIC_QUESTION and \
        float(q.get("created_at") or 0) >= float(last.get("ended_at") or last.get("created_at") or 0)


def _resume_waiting(st: dict, steer: str) -> list[str]:
    from . import codex_runner, orchestrator
    out = []
    entries: dict[str, list] = {}
    for w in list(st.get("waiting") or []):
        if isinstance(w, str):
            w = {"bid": w, "run_id": None, "site": "", "at": time.time(), "legacy": True}
        if isinstance(w, dict) and w.get("bid"):
            entries.setdefault(str(w["bid"]), []).append(w)
    for bid, ws in entries.items():
        try:
            b = db.business(bid)
            if not b or b["status"] != "needs_user":
                continue
            mine, q = any(_for_the_link(bid, w) for w in ws), orchestrator.waited_question(bid)
            if q and not (mine and _general_question(bid, q)) or not (mine or any(w.get("legacy") for w in ws)):
                continue
            if q:
                if not codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, "
                                          "answer_seen=1, updated_at=? WHERE id=? AND status='open'",
                                          (WORDS["general_over"], time.time(), q["id"])):
                    continue
                events.state(bid, "tasks")
            orchestrator.resume(bid, steer, who=caller.MEMBER)
            out.append(bid)
        except Exception as e:
            _log(f"{bid} was not resumed: {type(e).__name__}")
    return out


def close_offer(note: str) -> bool:
    q = open_question()
    if not q:
        return False
    st = _offer_state()
    dev = device_for("")
    moved = []
    if dev:
        limited = _limited_sites()
        for s, rec in sorted(st["sites"].items()):
            if rec.get("rate_limited") or s in limited:
                continue
            try:
                before = cloud_browser.site_rung(f"https://{s}/")
                by = "wall" if rec.get("trigger") in PAID_TRIGGERS else "link"
                cloud_browser.site_member(s, "member", by=by, reason="Browser Link connected")
                moved.append(s)
                _journal(f"site:{s}", before, cloud_browser.MEMBER, why="connected")
            except Exception as e:
                _log(f"{s} not moved to the computer: {type(e).__name__}")
    db.x("UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, answer_seen=1, updated_at=? "
         "WHERE id=? AND status='open'", (note, time.time(), q["id"]))
    closed = (db.q1("SELECT status FROM tasks WHERE id=?", (q["id"],)) or {}).get("status") == "dismissed"
    if dev and closed:
        _resume_waiting(st, WORDS["offer_resume_steer"].format(device=dev["name"],
                                                                sites=", ".join(moved) or "the sites"))
    st["sites"], st["task_id"], st["waiting"] = {}, None, []
    db.set_setting(OFFER_STATE, st)
    _journal(f"offer:{q['id']}", "open", "closed", why=_clean(note, 80))
    try:
        events.state(None, "tasks")
    except Exception:
        pass
    return closed


def answer_hook(t: dict, answer: str) -> bool:
    if t.get("category") == ACCESS_CATEGORY:
        return access_hook(t, answer)
    if t.get("category") != CATEGORY or t.get("business_id"):
        return False
    who = t.get("answered_by")
    if who and not caller.is_member(who):
        return False
    a = str(answer or "").strip()
    st = _offer_state()
    now = time.time()
    sites = sorted(st["sites"]) if st.get("task_id") == t.get("id") and st["sites"] else \
        [s for s in str(t.get("ref") or "").removeprefix("link:").split(",") if s]
    if a == WORDS["offer_paid"]:
        for s in sites:
            st["declined"][s] = {"choice": "paid", "at": now}
            row = cloud_browser.site_row(f"https://{s}/")
            if row and row["rung"] == cloud_browser.MEMBER and row.get("only"):
                cloud_browser.site_member(s, "off")
                _journal(f"site:{s}", "only", "off", why="paid")
    elif a == WORDS["offer_later"]:
        st["not_now_until"] = now + OFFER_SNOOZE_S
        st["snoozed"] = sorted(set(st["snoozed"]) | set(sites))[-200:]
    elif a == WORDS["offer_never"]:
        st["never"] = True
    else:
        return False
    _resume_waiting(st, WORDS["offer_answered_steer"].format(sites=", ".join(sites) or "the sites", answer=a))
    st["sites"], st["task_id"], st["waiting"] = {}, None, []
    db.set_setting(OFFER_STATE, st)
    _journal(f"offer:{t.get('id')}", "open", "answered", why=a)
    return True


def task_closed(t: dict, op: str, who: str) -> None:
    if t.get("category") == CATEGORY and not t.get("business_id") and op == "dismiss" and caller.is_member(who):
        answer_hook({**t, "answered_by": who}, WORDS["offer_later"])


def register_hooks(hooks: list) -> None:
    if answer_hook not in hooks:
        hooks.append(answer_hook)


def _has_vault_login(site: str) -> bool:
    """A login, a checkout code or an authenticator entry for this site in the Vault (names, kinds, URLs only)."""
    try:
        from . import vault
        for e in vault.list_entries(include_internal=False):
            h = browser.host_of(str(e.get("url") or ""))
            if h and browser.same_site(site, h) and (e.get("kind") or "login") in ("login", "code", "totp"):
                return True
    except Exception:
        pass
    return False


def session_deferred(bid: str, url: str, reason: str) -> dict | None:
    """A robot's sign-in hand-off was deferred (the member was away: browser_session.request)."""
    s = _site_name(url)
    if not bid or not s or cloud_browser.private_host(f"https://{s}/"):
        return None
    key, now = f"{bid} {s}", time.time()
    try:
        st = db.get_setting(DEFERRED_SETTING, {})
    except Exception:
        st = {}
    st = {k: v for k, v in (st if isinstance(st, dict) else {}).items()
          if isinstance(v, dict) and now - float(v.get("at") or 0) < DEFERRED_KEEP_S}
    rec = st.setdefault(key, {"n": 0, "at": now})
    rec["n"], rec["at"] = int(rec.get("n") or 0) + 1, now
    db.set_setting(DEFERRED_SETTING, dict(list(st.items())[-200:]))
    if rec["n"] < DEFERRED_TWICE or _has_vault_login(s):
        return None
    return offer(s, bid, reason, "deferred")



ACCESS_OWN_RE = re.compile(r"\b(use|open (it|them)? ?on|on) (my|your|the member'?s?) (own )?computer\b", re.I)
PROXY_RE = re.compile(r"\b(prox(y|ies)|residential ips?|unlock(er|ing service)|unblock(er|ing)( service)?|"
                      r"(another|a different|other) (network|ip|address)|vpn)\b", re.I)
db.ensure_column("tasks", "access_site", "TEXT")


def _site_url(site: str) -> str:
    return f"https://{site}/"


def robot_link(ctx: dict, b: dict, site: str, reason: str, rate_limited: bool, ask: Callable) -> dict:
    """`hcb browser link [--site SITE] [--reason TEXT] [--rate-limited]` → {paired, online, device, site, site_rung, allowed, question, raised, refreshed, why, note}."""
    bid = b["id"]
    s = _site_name(site) if site else ""
    if site and (not s or cloud_browser.private_host(_site_url(s))):
        raise ValueError(WORDS["access_site"])
    if rate_limited and not s:
        raise ValueError(WORDS["robot_rate_no_site"])
    if s and s in _limited_sites():
        rate_limited = True
    d = device_for(bid)
    why = why_not(bid)
    rung = cloud_browser.site_rung(_site_url(s)) if s else ""
    out = {"enabled": enabled(), "paired": bool(d), "online": bool(d and d["online"]), "device": (d or {}).get("name")
           or "", "site": s, "site_rung": rung, "allowed": site_allowed(bid, s) if s else None, "question": None,
           "raised": False, "refreshed": False, "why": why}
    if not enabled():
        return {**out, "note": WORDS["robot_off"]}
    if not d and not offered():
        return {**out, "why": why or "no_relay",
                "note": WORDS["not_entitled"] if why == "not_entitled" else WORDS["robot_unavailable"]}
    if d and rate_limited:
        tid = _access_question(ctx, b, s, reason, ask, rate_limited=True)
        return {**out, "question": tid, "note": WORDS["robot_asked_rate"].format(site=s, id=tid)}
    if d:
        if why == "chosen_local":
            return {**out, "note": WORDS["robot_chosen_local"].format(device=d["name"])}
        if why in ("not_entitled", "no_psl"):
            return {**out, "note": WORDS[why]}
        if why:
            return {**out, "note": WORDS["robot_offline"].format(device=d["name"], why=why)}
        rung_line = "" if not s else WORDS["robot_rung_member"].format(site=s) if rung == cloud_browser.MEMBER else \
            WORDS["robot_rung_other"].format(site=s, rung=rung)
        return {**out, "note": WORDS["robot_ready"].format(device=d["name"], rung_line=rung_line).strip()}
    if not s:
        return {**out, "note": f"{WORDS['robot_state'].format(paired='no', online='no')} {WORDS['robot_no_site']}"}
    got = offer(s, bid, reason, "robot", rate_limited=rate_limited, run_id=ctx.get("run_id"))
    out.update(question=got["question"], raised=got["raised"], refreshed=got["refreshed"], why=got["why"] or why)
    if not got["question"]:
        return {**out, "note": WORDS["robot_silent"].format(site=s, why=WORDS.get(f"silent_{got['why']}",
                                                                                     got["why"]))}
    key = "robot_asked_rate" if rate_limited else "robot_asked"
    return {**out, "note": WORDS[key].format(site=s, id=got["question"])}


def _access_question(ctx: dict, b: dict, site: str, reason: str, ask: Callable, rate_limited: bool = False) -> int:
    same = db.q1("SELECT id FROM tasks WHERE business_id=? AND category=? AND status='open' AND access_site=? "
                 "ORDER BY id DESC LIMIT 1", (b["id"], ACCESS_CATEGORY, site))
    if same:
        return same["id"]
    body = WORDS["access_rate_body"].format(site=site) if rate_limited else ""
    if reason:
        body = f"{_clean(reason, 300)}\n\n{body}".strip()
    tid = ask(ctx, b, WORDS["rate_title"].format(site=site), context=body,
              options=[WORDS["access_use"], WORDS["access_keep"]], links=access_links([]), category=ACCESS_CATEGORY,
              holds="nothing")
    tag_access(tid, site)
    return tid


def ask_category(ctx: dict, b: dict, body: dict, errs: list) -> str | None:
    """`hcb ask --access SITE`: a robot's own question about reaching a site → ACCESS_CATEGORY (the member's to answer), or None for any other question."""
    acc = body.get("access")
    if acc in (None, "", False):
        return None
    s = _site_name(acc) if isinstance(acc, str) else ""
    if not s or cloud_browser.private_host(_site_url(s)):
        errs.append(WORDS["access_site"])
        return None
    if any(body.get(k) not in (None, "", False) for k in ("vault", "outcomes", "applicability", "proposal", "menu",
                                                          "portfolio")):
        errs.append(WORDS["access_combo"])
    for o in body.get("options") or []:
        if isinstance(o, str) and ACCESS_OWN_RE.search(o):
            errs.append(WORDS["access_option"].format(option=o))
    return ACCESS_CATEGORY


def access_site(body: dict) -> str:
    return _site_name(body.get("access")) if isinstance(body.get("access"), str) else ""


def with_access_options(opts: list | None) -> list:
    own = [o for o in (opts or []) if o != WORDS["access_use"]]
    return ([WORDS["access_use"]] if offered() else []) + own


def access_links(links: list) -> list:
    """The Download link while no computer is connected (the card's primary button: task_views)."""
    if not offered() or device_for(""):
        return list(links)
    dl = {"title": WORDS["offer_download"], "url": SETTINGS_HREF}
    return [dl] + [x for x in links if x.get("url") != SETTINGS_HREF]


def access_context(site: str, context: str) -> str:
    if site in _limited_sites():
        return f"{context}\n\n{WORDS['access_rate_body'].format(site=site)}".strip()
    return context


def tag_access(tid: int, site: str) -> None:
    db.x("UPDATE tasks SET access_site=? WHERE id=?", (site, tid))


def access_action(t: dict) -> dict | None:
    """An open access question's primary button while no computer is connected: Download Browser Link."""
    if not offered() or device_for(""):
        return None
    return {"label": WORDS["offer_download"], "url": SETTINGS_HREF, "tip": WORDS["access_download_tip"]}


def access_hook(t: dict, answer: str) -> bool:
    if t.get("category") != ACCESS_CATEGORY or not t.get("business_id"):
        return False
    who = t.get("answered_by")
    if who and not caller.is_member(who):
        return False
    if str(answer or "").strip() != WORDS["access_use"]:
        return False
    s = _site_name(t.get("access_site") or "")
    if not s:
        return False
    before = cloud_browser.site_rung(_site_url(s))
    cloud_browser.site_member(s, "member", by="member", reason="the member's answer")
    _journal(f"site:{s}", before, cloud_browser.MEMBER, why="access")
    if not device_for(t["business_id"]):
        offer(s, t["business_id"], str(t.get("title") or ""), "robot")
    try:
        events.state(None, "browser_link")
    except Exception:
        pass
    return False



def screen() -> dict:
    """The state review's `install.browser_link`: the facts behind its checks — never a URL, a key or a code."""
    d = device_for("") if _env_on() else None
    only = []
    if _env_on() and _has_site_columns():
        only = [r["site"] for r in db.q("SELECT site FROM browser_sites WHERE rung='member' AND only=1 ORDER BY site "
                                        "LIMIT 20")]
    q = open_question() if _env_on() else None
    return {"enabled": enabled(), "operator_off": not _env_on(), "relay": bool(_seam() or relay()) if _env_on()
            else False, "paired": bool(d), "online": bool(d and d["online"]), "paused": bool(d and d["paused"]),
            "offer_open": q["id"] if q else None, "offer_sites": offer_sites() if q else [], "only_sites": only,
            **(_pilot() if _env_on() else {})}


def _pilot() -> dict:
    try:
        times, switches = browser.command_times(), browser.rung_switches_all()
    except Exception:
        times, switches = {}, {}
    try:
        rows = db.q("SELECT id, business_id, started_at, stopped_at, stop_reason, bytes_up, bytes_down FROM "
                    "browser_link_sessions ORDER BY started_at DESC LIMIT 10")
    except Exception:
        rows = []
    return {"command_times": times, "rung_switches": {b: n for b, n in switches.items() if n},
            "sessions": [{"id": r["id"], "business_id": r["business_id"], "started": _iso(r["started_at"]),
                          "seconds": round(float(r["stopped_at"]) - float(r["started_at"]), 1)
                          if r["stopped_at"] else None, "stop_reason": r["stop_reason"] or "",
                          "bytes_up": int(r["bytes_up"] or 0), "bytes_down": int(r["bytes_down"] or 0)}
                         for r in rows]}


def review(now: float, apply: bool) -> list:
    out: list[dict] = []
    if not _env_on():
        return out
    with _lock:
        live = set(_links)
    for r in db.q("SELECT id, business_id, started_at FROM browser_link_sessions WHERE stopped_at IS NULL"):
        if r["id"] in live or now - float(r["started_at"] or 0) < 120:
            continue
        if apply:
            db.x("UPDATE browser_link_sessions SET stopped_at=?, stop_reason='orphan' WHERE id=? AND "
                 "stopped_at IS NULL", (now, r["id"]))
            _journal(r["id"], "open", "orphan", why="review")
        out.append({"check": "browser_link_session", "problem": WORDS["check_orphan"],
                    "evidence": f"session {r['id']} of {r['business_id']} since {_iso(r['started_at'])}",
                    "fix": WORDS["check_orphan_fix"], "applied": apply, "business_id": r["business_id"]})
    q = open_question()
    d = device_for("")
    if q and d and d["online"]:
        if apply:
            close_offer(WORDS["offer_connected"].format(device=d["name"]))
        out.append({"check": "browser_link_offer", "problem": WORDS["check_offer_paired"],
                    "evidence": f"question #{q['id']}, computer {d['id']} online", "fix": WORDS["check_offer_fix"],
                    "applied": apply, "business_id": None})
    if not d and _has_site_columns():
        only = [r["site"] for r in db.q("SELECT site FROM browser_sites WHERE rung='member' AND only=1 ORDER BY site")]
        if only:
            asked = False
            if apply and enabled():
                asked = any([offer(s, "", "", "only")["question"] for s in only[:20]])
            out.append({"check": "browser_link_only", "problem": WORDS["check_only"],
                        "evidence": ", ".join(only[:20]),
                        "fix": WORDS["check_only_asked"] if asked else WORDS["check_only_fix"], "applied": asked,
                        "business_id": None})
    if offered():
        for t in db.q("SELECT id, business_id, title, body, options FROM tasks WHERE business_id IS NOT NULL AND "
                      "list='question' AND status='open' AND created_by='agent' AND COALESCE(category,'')!=? "
                      "ORDER BY id DESC LIMIT 500", (ACCESS_CATEGORY,)):
            said = " ".join(str(t.get(k) or "") for k in ("title", "body", "options"))
            m = PROXY_RE.search(said)
            if m:
                out.append({"check": "browser_link_access", "problem": WORDS["check_access"],
                            "evidence": f"question #{t['id']} “{_clean(t['title'], 120)}” names “{m.group(0)}”",
                            "fix": WORDS["check_access_fix"], "applied": False, "business_id": t["business_id"]})
    return out



router = APIRouter()


def _member(request: Request | None) -> dict:
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent"].format(who=_cap(c["label"])))
    if request is not None:
        from . import app_access
        try:
            app_access._member_only(request)
        except HTTPException:
            raise HTTPException(403, WORDS["guest"]) from None
    return c


def asking(request: Any) -> dict:
    """caller.of, and whether it is a guest of a shared app: {agent, name, label, guest}."""
    from . import app_access
    return {**caller.of(request), "guest": app_access.viewer(request)["guest"]}


def refuse_guest(who: dict) -> None:
    if who.get("guest"):
        raise HTTPException(403, WORDS["guest_on"])


def window_theirs(bid: str, cmd: str = "", url: str | None = None) -> bool:
    """The business's browser is open (or handed over) on the member's own computer, or `cmd` would open it there."""
    from . import browser
    return bool(browser.on_member(bid) or browser.member_handoff(bid) or browser.link_needed(bid, cmd, url))


def refuse_window(request: Any, bid: str, cmd: str = "", url: str | None = None) -> None:
    if window_hidden(request, bid, cmd, url):
        raise HTTPException(403, WORDS["window_theirs"])


def window_hidden(request: Any, bid: str, cmd: str = "", url: str | None = None) -> bool:
    if not window_theirs(bid, cmd, url):
        return False
    who = asking(request)
    return bool(who["agent"] or who["guest"])


def refuse_agent(who: dict) -> None:
    if who.get("agent"):
        raise HTTPException(403, WORDS["agent"].format(who=_cap(who.get("label"))))


def view_for(who: dict) -> dict:
    return {"enabled": enabled(), "menu": menu_item(), "settings": settings_view()}


def pair_for(who: dict) -> dict:
    refuse_agent(who)
    try:
        return pair_open()
    except Unavailable as e:
        raise HTTPException(503, str(e)) from None


def disconnect_for(device_id: str, who: dict) -> dict:
    refuse_agent(who)
    try:
        disconnect(device_id)
    except KeyError:
        raise HTTPException(404, "no such computer") from None
    except Unavailable as e:
        raise HTTPException(503, str(e)) from None
    return {"ok": True, "settings": settings_view(), "menu": menu_item()}


def _has_site_columns() -> bool:
    try:
        cols = {r["name"] for r in db.q("PRAGMA table_info(browser_sites)")}
    except Exception:
        return False
    return {"only", "by"} <= cols


def assign_site(site: str, choice: str) -> dict:
    s = _site_name(site)
    if not s or cloud_browser.private_host(f"https://{s}/"):
        raise HTTPException(422, WORDS["site_bad"])
    if choice not in ("member", "only", "off"):
        raise HTTPException(422, WORDS["site_choice"])
    if choice != "off" and not available():
        raise HTTPException(409, unavailable_words())
    writer = getattr(cloud_browser, "site_member", None)
    if not callable(writer) and not _has_site_columns():
        raise HTTPException(409, WORDS["site_later"])
    row = cloud_browser.site_row(_site_url(s)) if callable(getattr(cloud_browser, "site_row", None)) else None
    before = ("only" if row.get("only") else row["rung"]) if row else "local"
    if callable(writer):
        writer(s, choice)
    else:
        now = time.time()
        if choice == "off":
            db.x("DELETE FROM browser_sites WHERE site=? AND rung='member'", (s,))
        else:
            only = 1 if choice == "only" else 0
            exp = now + (100 * 365 * 86400 if only else cloud_browser.SITE_DAYS * 86400)
            db.x("INSERT INTO browser_sites(site, rung, reason, set_at, expires_at, walls, only, by) "
                 "VALUES(?, 'member', 'member', ?, ?, 0, ?, 'member') ON CONFLICT(site) DO UPDATE SET rung='member', "
                 "reason='member', set_at=excluded.set_at, expires_at=excluded.expires_at, only=excluded.only, "
                 "by='member'", (s, now, exp, only))
    _journal(f"site:{s}", before, choice, why="member")
    if choice in ("member", "only"):
        st = _offer_state()
        if s in st["declined"]:
            st["declined"].pop(s, None)
            db.set_setting(OFFER_STATE, st)
    rung = cloud_browser.site_rung(_site_url(s))
    line = WORDS["s_site_only_line"] if choice == "only" else WORDS[f"s_site_{rung}"] if f"s_site_{rung}" in WORDS \
        else ""
    return {"site": s, "choice": choice, "said": WORDS["s_site_said"].format(site=s, line=line)}


def sites_for(body: dict, who: dict) -> dict:
    refuse_agent(who)
    if not isinstance(body, dict):
        raise HTTPException(422, WORDS["site_choice"])
    out = assign_site(str(body.get("site") or ""), str(body.get("choice") or ""))
    try:
        events.state(None, "browser_link")
    except Exception:
        pass
    return {"ok": True, **out, "settings": settings_view()}


@router.get("/api/browser-link")
def api_view(request: Request) -> dict:
    return view_for(caller.of(request))


@router.get("/api/browser-link/pair")
def api_pair_state(request: Request) -> dict:
    return pair_state()


@router.post("/api/browser-link/pair")
def api_pair(request: Request) -> dict:
    return pair_for(_member(request))


@router.delete("/api/browser-link/devices/{device_id}")
def api_disconnect(device_id: str, request: Request) -> dict:
    return disconnect_for(device_id, _member(request))


@router.post("/api/browser-link/sites")
async def api_sites(request: Request) -> dict:
    who = _member(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    return sites_for(body, who)
