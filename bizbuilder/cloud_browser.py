"""The business's browser in Browser Use Cloud — the default backend of browser.py."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import threading
import time
from typing import Any

from urllib.parse import urlparse

import ipaddress
import socket

import httpx
from fastapi import HTTPException

from . import config, db, events, psl

BROWSER_USE_URL = os.environ.get("HCB_BROWSER_USE_URL", "https://api.browser-use.com/api/v4").rstrip("/")
KEY_FILE = config.HOME / "browser-use.key"
WORKSPACE_KEY_FILE = pathlib.Path(os.environ.get("HCB_BROWSER_USE_KEY_FILE", "/workspace/.browser_use_key"))
BYOK_FILE_ENV = "HCB_BROWSER_USE_BYOK_FILE"

SCREEN = {"width": 1280, "height": 900}
SESSION_MINUTES = (15, 240)
RENEW_BEFORE_S = 120
RENEW_EARLY_S = 600
QUIET_S = 45
PAY_RENEW_S = 900
SWEEP_EVERY_S = 600
CREATE_TIMEOUT_S = 15
STOP_TIMEOUT_S = 10
COOL_S = {"auth": 3600, "credits": 3600, "concurrency": 120, "rate": 30, "error": 300, "connect": 300,
          "request": 3600,
          "wallet": 600, "hub_auth": 3600, "hub_limit": 120, "hub_busy": 120, "hub_unavailable": 300,
          "hub_request": 600}
BUSINESS_COOL = ("request", "hub_request")
HUB_MARK = "@hub"
HUB_CACHE_S = 600
HUB_RETRY_S = 60
HUB_TIMEOUT_S = 20
HUB_ORPHAN_GRACE_S = 120
PROXIES = ("us", "uk", "ca", "de", "fr", "nl", "es", "it", "pl", "se", "ch", "jp", "sg", "au", "in", "br", "mx")
BACKENDS = ("auto", "cloud", "local", "member")
RUNGS = ("local", "cloud", "residential")
SITE_RUNGS = RUNGS + ("member",)
MEMBER = "member"
ONLY_EXPIRES_S = 100 * 365 * 86400
SITE_DAYS = 7
SETTINGS = ("browser_backend", "cloud_browser_proxy", "cloud_browser_country", "cloud_browser_captchas",
            "cloud_browser_session_minutes")
BOOL_SETTINGS = ("cloud_browser_captchas",)
NOTIFY_EVERY_S = 86400

WORDS = {
    "cloud": "Cloud browser (Browser Use)",
    "local": "Local browser (on this machine)",
    "auto_line": "This machine's browser first — the cloud browser for a site that blocks it",
    "rung_cloud": "Cloud browser (Browser Use) · no proxy",
    "rung_residential": "Cloud browser (Browser Use) · {country} residential IP",
    "refused": "{site} answered with its error page (403), not the page: its bot protection refuses some visits and "
               "lets others through{tried}. There is no form or captcha on this page: type nothing into it. Try `open` "
               "once more later, not in a loop; for a sign-in the member can do it by hand (`hcb browser handoff`)",
    "refused_tried": " (reloaded {n} times just now)",
    "refused_member": "{site} is showing its error page right now, not the sign-in or the page itself. Press “Take "
                      "control”, then ⟳ until the page appears (it can take a few tries). Then: ",
    "climbed": "{site} showed a bot check on {where}: it opens in {next} from now on (for {days} days)",
    "redirected": "{site} (redirected to {to})",
    "where_local": "this machine's browser",
    "where_cloud": "the cloud browser without a proxy",
    "where_residential": "the cloud browser with a residential IP",
    "where_member": "Chrome on your computer (Browser Link)",
    "rung_member": "Your computer (Browser Link)",
    "member": "Your computer (Browser Link)",
    "member_device": "Your computer ({device}) — Browser Link",
    "s_opt_member": "Always my computer (Browser Link)",
    "cap_member": "it opens only on your computer",
    "wall_member": "{site} shows a bot check even in Chrome on the member's computer — that check is the member's to "
                   "pass there: `hcb browser handoff --reason \"…\"` hands them the page in that window (never solve "
                   "it yourself)",
    "wall_waits_member": "{site} shows a bot check on {where}, where it opens only while the member's own computer "
                         "cannot take it ({why}): it waits for that computer, never a paid IP — run `hcb browser open "
                         "URL` next round (exit 75 until the computer is back)",
    "member_fallback": "{site} opens on your computer (Browser Link), which cannot take it now ({why}) — it opens in "
                       "{next} meanwhile (Settings → Browser: \"When my computer is off\")",
    "member_dropped": "the link to your computer ({device}) dropped — it is connected again on the same pages",
    "member_dropped_cmd": "the link to the member's computer ({device}) dropped before `{cmd}` finished — it is "
                          "connected again on the same page now: run the command again if it is still needed (nothing "
                          "to fix in your command)",
    "member_dropped_manual": "the link to your computer dropped before this went through — it is connected again: do "
                             "it again",
    "member_reconnecting": "the link to your computer ({device}) dropped — it is being connected again: run the command "
                           "again in a moment",
    "member_reconnecting_cmd": "the link to the member's computer ({device}) dropped{during} — it is being connected "
                               "again: run the command again in a moment if it is still needed (nothing to fix in "
                               "your command)",
    "member_reconnecting_manual": "the link to your computer dropped — it is being connected again: do it again in a "
                                  "moment",
    "member_connecting_cmd": "the browser is being connected to the member's computer ({device}): run the command "
                             "again in a moment (nothing to fix in your command)",
    "member_connecting_manual": "your computer is being connected: do it again in a moment",
    "member_ended_manual": "the session on your computer ({device}) ended — click in the view or open a page to "
                           "connect it again",
    "wall_connecting": "{site} shows a bot check on {where}: it opens in Chrome on the member's computer (Browser "
                       "Link) from now on, and the browser is being connected there — run `hcb browser open {url}` "
                       "again in a moment (exit 75; nothing to fix in your command)",
    "wall_connecting_link": "{site} shows a bot check on {where}: it opens in Chrome on the member's computer (Browser "
                            "Link) from now on, and the browser is being connected there — run the same command again "
                            "in a moment: it opens the mailed link there (exit 75; nothing to fix in your command)",
    "wall_connecting_manual": "{site} shows a bot check on {where}: it opens on your computer (Browser Link) from now "
                              "on — it is being connected: do it again in a moment",
    "member_moved_cmd": "the link to the member's computer ({device}) dropped{during}, and the computer does not serve "
                        "{site} now: the browser left it — open the page again (`hcb browser open {url}`) if it is "
                        "still needed (nothing to fix in your command)",
    "member_moved_manual": "the link to your computer dropped, and it does not serve this site now: open the page "
                           "again",
    "member_reloaded_cmd": "the browser on the member's computer was opened again and its pages loaded again: scroll "
                           "position, focus and typed fields are gone — look at it again (`hcb browser shot` or "
                           "`elements`) before `{cmd}` (nothing to fix in your command)",
    "member_viewport": "the browser on your computer keeps its own window size: the viewport is not changed there",
    "member_tabs": "the business's window on the member's computer also has {n} tab(s) of the member's own: not "
                   "listed, and never yours to use (`hcb browser open URL` opens pages in yours)",
    "member_tab_front": "the member is using a tab of their own in this business's window on their computer ({device}), "
                        "in front of the robot's tab — run the command again in a moment",
    "member_front": "a tab of the member's own is in front of the robot's tab in this business's window on their "
                    "computer ({device}), and that computer cannot tell whether they are using it: the member is asked "
                    "on the Tasks page whether your tab may come to the front. Until they answer, only what needs no "
                    "painted page works (`hcb browser open`, `text`, `elements`): do that, and never run this command "
                    "in a loop. If nothing goes on without it, end the run with `hcb blocked --reason need_user "
                    "--explain \"waiting for the member's computer: …\"` — their answer resumes you",
    "member_front_no": "the member keeps a tab of their own in front of the robot's tab in this business's window on "
                       "their computer ({device}) until {until}: only what needs no painted page works until then (`hcb "
                       "browser open`, `text`, `elements`) — go on without the rest, and try it again after that",
    "blank_tab": "the tab is blank (about:blank): nothing in it to read or use — open a site in it first (`hcb browser "
                 "open URL`)",
    "blank_no_element": "no element “{selector}”: the tab is blank (about:blank) — open a site in it first (`hcb "
                        "browser open URL`)",
    "member_tab_lost": "the robot's tab in the business's window on the member's computer ({device}) was not there any "
                       "more (closed, or that window's Chrome started again): this answer comes from a new tab{again} "
                       "— look at it before you go on",
    "member_tab_lost_cur": "the robot's current tab in the business's window on the member's computer ({device}) was "
                           "not there any more (closed, or that window's Chrome started again): you are on another of "
                           "its tabs now, {url} — look at it before you go on",
    "popup_closed": "the window you were on closed itself; you are back on the page that opened it: {url}",
    "popup_closed_cmd": "the window you were on closed itself before `{cmd}`; you are back on the page that opened it "
                        "({url}) and `{cmd}` did not run there — look at it, then run `{cmd}` again if it is still "
                        "meant for it",
    "tab_closed": "the robot's current tab{where} was closed; you are now on {now} — look at it before you go on",
    "tab_closed_cmd": "the robot's current tab{where} was closed before `{cmd}`; you are now on {now} and `{cmd}` did "
                      "not run there — look at it, then run `{cmd}` again if it is still meant for it",
    "tab_closed_member": " in the business's window on the member's computer ({device})",
    "tab_closed_other": "another of its tabs ({url})",
    "tab_closed_new": "a new tab",
    "member_guard_refused": "refused: the browser on the member's computer ({device}) did not take this business's "
                            "guard (payment pages, the market's member-only forms), and a robot never drives that "
                            "site unguarded — hand the page over (`hcb browser handoff --reason \"…\"`)",
    "private_refused_member": "refused: {host} is a private or local address — the browser on the member's computer "
                              "never opens one (it would reach their home network); read it with your shell (`hcb "
                              "web fetch` or curl) instead",
    "robot_member": "Chrome on the member's own computer ({device}, Browser Link): their internet address and the "
                    "logins made in that window — only the sites they allowed, at a pace a person could keep, no "
                    "cookies, no files; a step that is theirs (a sign-in, a CAPTCHA, a payment) is handed over there "
                    "(`hcb browser handoff`)",
    "agents_member": "Chrome on the member's own computer (Browser Link): only the sites they allowed, at a pace a "
                     "person could keep, no cookies, no files; `hcb whoami` → browser says whether it is on now",
    "wall_top": "{site} shows a bot check even in the cloud browser with a residential IP — offer the member's own "
                "computer first (free): `hcb browser link --site SITE --reason \"…\"`; else a person may pass it: "
                "`hcb browser handoff` (or read it another way: `hcb web fetch`, the site's own JSON)",
    "wall_no_cloud": "{site} shows a bot check on {where} and the cloud browser is not available ({why}) — offer the "
                     "member's own computer first (free): `hcb browser link --site SITE --reason \"…\"`; else hand "
                     "it over (`hcb browser handoff`) or read it another way (`hcb web fetch`)",
    "wall_link": "until the member connects their computer (the offer of Browser Link is open in Tasks), {site} opens "
                 "through a paid residential IP: keep its pages few and never ask for another network",
    "wall_retry": "{site} now needs a cloud browser and none is free yet: run the same `hcb browser open` again — it "
                  "waits its turn (exit 75 if none comes free in time; nothing to fix in your command)",
    "wall_capped": "{site} shows a bot check on {where}; Settings → Browser keeps it there ({why}) — offer the "
                   "member's own computer (free): `hcb browser link --site SITE --reason \"…\"`; else hand it over "
                   "(`hcb browser handoff`) or read it another way (`hcb web fetch`)",
    "cap_local": "the browser is set to this machine",
    "cap_off": "no residential IP",
    "cap_bot": "the bot's browser stays where its own Settings put it",
    "s_country": "Residential IP country",
    "s_country_tip": "Where a site needs a residential IP (Automatic): the country of that IP. Residential traffic is "
                     "billed per GB, about 25× the cloud browser's own traffic.",
    "s_opt_auto": "Automatic (this machine first, the cloud where a site blocks it)",
    "s_proxy_auto": "Automatic (none first, residential where a site blocks it)",
    "proxy": "{country} residential IP",
    "no_proxy": "no proxy",
    "captchas_on": "solves CAPTCHAs itself",
    "why_off": "the cloud browser is switched off on this install",
    "why_auto": "this machine's browser first — the cloud browser only for a site that blocks it",
    "why_queue": "every cloud browser was busy for longer than this business may wait",
    "queued": "waiting for a cloud browser — #{position} in line, about {eta} (every cloud browser HyperC runs is in "
              "use; it opens by itself when one is free)",
    "queue_gave_up": "no cloud browser came free in {waited} s for {site} (it needs one: this machine's browser is "
                     "blocked there) — nothing to fix in your command: run it again later (exit 75), never in a loop",
    "queue_local": "no cloud browser came free in {waited} s: this business's browser runs on this machine for now",
    "why_chosen": "Local browser chosen",
    "why_no_key": "no Browser Use API key — Settings → Browser",
    "why_auth": "Browser Use refused the API key",
    "why_credits": "Browser Use credits are used up (or the key's monthly cap is reached)",
    "why_concurrency": "every cloud browser of the Browser Use key is in use",
    "why_rate": "Browser Use asked to slow down",
    "why_error": "Browser Use did not answer",
    "why_connect": "the cloud browser could not be reached",
    "why_request": "Browser Use refused the app's request",
    "why_hub_request": "HyperC's hub refused the app's request for this business (an app fault, not Browser Use)",
    "why_wallet": "the HyperC wallet is empty (HyperC charges its cloud browsers to it)",
    "why_hub_auth": "HyperC did not accept this install's P34 key",
    "why_hub_limit": "every cloud browser HyperC runs for this account at once is in use",
    "why_hub_busy": "every cloud browser HyperC has is in use right now",
    "why_hub_unavailable": "HyperC's cloud browser did not answer",
    "via_hub": "through HyperC",
    "hub_first": "A site blocked this machine's browser, so it now opens in HyperC's cloud browser (Browser Use: a "
                 "stealth Chromium — without a proxy first, with a {country} residential IP only for a site that "
                 "blocks that too). The pages, your logins and the robots' Vault typing on such a site pass through "
                 "it, and each cloud browser is charged to your HyperC wallet when it stops (Browser Use's price × "
                 "{margin}). Settings → Browser: \"This machine's browser\" keeps every site here.",
    "spend_label": "Cloud browser (Browser Use)",
    "pool_closed": "no cloud browser open — the robot's next command opens one, or type an address",
    "queued_member": "waiting for a cloud browser — #{position} in line, about {eta}: it opens here by itself when one "
                     "is free (keep this tab open)",
    "settings_line_hub": "{sessions} cloud browser session{s} through HyperC in 7 days · {charged:.4f} credits",
    "s_key_hub_note": "No key needed: HyperC runs this install's cloud browsers with its own Browser Use account and "
                      "charges each one to your HyperC wallet when it stops (Browser Use's price × {margin}). A key of "
                      "your own here uses your own Browser Use account instead.",
    "fallback": "the cloud browser is unavailable ({why}) — this business's browser runs on this machine for now; the "
                "cloud is tried again from {until} on, when it next opens",
    "renewed": "the cloud browser session reached its time limit: a new one was opened on the same pages",
    "dropped": "the cloud browser session ended unexpectedly — a new one was opened on the same pages",
    "settings_line": "{sessions} cloud browser session{s} in 7 days · ${usd:.2f} (browser ${browser:.2f}, proxy "
                     "${proxy:.2f}, {mb:.0f} MB)",
    "key_refused": "That is not a Browser Use API key (it starts with bu_).",
    "key_rejected": "Browser Use refused the key ({status}).",
    "key_unchecked": "Browser Use did not answer, so the key was not saved: try again in a minute.",
    "s_key_removed_file": "Your Browser Use key is removed from Settings: your own key in this install's key file "
                          "(switched on with HCB_BROWSER_USE_BYOK_FILE) is still in use.",
    "agent_key_refused": "Only the member saves, changes, removes or reveals credentials — the Browser Use key too, in "
                         "Settings → Browser: {who} never handles it — tell the member why the robot needs the cloud "
                         "browser.",
    "reloaded_cmd": "the cloud browser was replaced (its time limit, or it dropped) and the page loaded again: scroll "
                    "position, focus and typed fields are gone — look at it again (`hcb browser shot` or `elements`) "
                    "before `{cmd}` (nothing to fix in your command)",
    "refreshed_cmd": "the browser's tabs were loaded again after the payment robot's run: scroll position, focus and "
                     "typed fields are gone — look at the page again (`hcb browser shot` or `elements`) before "
                     "`{cmd}` (nothing to fix in your command)",
    "refreshed_manual": "the page was loaded again before this went through — do it again",
    "minutes_range": "The session length is 15 to 240 minutes.",
    "proxy_unknown": "Choose a proxy country from the list, or off.",
    "backend_unknown": "The browser runs automatically, in the cloud or locally.",
    "check_no_key": "The browser is set to run in Browser Use's cloud, but there is no Browser Use API key (and HyperC "
                    "does not run cloud browsers for this install): every business's browser runs locally. Add the key "
                    "in Settings → Browser, or choose the local browser.",
    "check_cooldown": "The cloud browser is unavailable ({why}): browsers that open before {until} run locally.",
    "check_orphans": "{n} cloud browser session{s} still marked running past {its} time limit: the next sweep stops "
                     "{them} and records {its} cost.",
    "check_stale_notes": "{n} “no saved profile” bell mark(s) kept for businesses that were deleted",
    "agent_refused": "Only the member chooses the cloud browser and its settings ({who} may switch the browser to "
                     "this machine, nothing else): it costs money and sends the pages, and what is typed into them, "
                     "to Browser Use.",
    "private_refused": "refused: {host} is a private or local address — the cloud browser runs on Browser Use's "
                       "machines, not this one; read it with your shell (`hcb web fetch` or curl) instead",
    "dropped_cmd": "the cloud browser's session ended before `{cmd}` finished — a new one is open on the same page now: "
                   "run the command again if it is still needed (nothing to fix in your command)",
    "s_title": "Browser",
    "s_intro": "Where each business's browser runs — the one the robots drive and you watch in its Browser tab.",
    "s_backend": "Browser",
    "s_backend_tip": "Automatic: this machine's Chromium first; a site that shows a bot check there opens in the "
                     "cloud browser (Browser Use: a stealth Chromium — the pages and what is typed into them go through "
                     "it), and with a residential IP if it blocks that too. Cloud: always the cloud browser. Local: "
                     "always this machine's Chromium. Any cloud browser falls back to this machine's whenever the cloud "
                     "cannot open (no key, no credits, every cloud browser in use, an outage).",
    "s_opt_cloud": "Cloud browser (Browser Use)",
    "s_opt_local": "This machine's browser",
    "s_proxy": "Cloud browser's IP",
    "s_proxy_tip": "Automatic: the cloud browser goes out on Browser Use's own IP first and gets a residential IP only "
                   "for a site that blocks it. A country: always a residential IP there. Off: never one. Residential "
                   "traffic is billed per GB (about $5/GB at cost); robots never change it.",
    "s_proxy_off": "No proxy",
    "s_captchas": "Let the cloud browser solve CAPTCHAs",
    "s_captchas_tip": "Off: a CAPTCHA is yours, as on this machine's browser — the robot hands the page over to you. "
                      "On: Browser Use's browser solves the CAPTCHAs it can by itself.",
    "s_minutes": "Session length (minutes)",
    "s_minutes_tip": "Browser Use charges a session's length when it starts and refunds the unused minutes when the "
                     "app stops it (after 15 idle minutes); a session still in use is renewed on the same pages.",
    "s_key": "Browser Use API key",
    "s_key_tip": "From cloud.browser-use.com → Settings → API keys (it starts with bu_). Stored encrypted in the "
                 "vault; robots never see it. One key per install: a key reads every browser of its Browser Use "
                 "project.",
    "s_key_set": "•••••• (set) — paste to replace",
    "s_key_unset": "bu_…",
    "s_key_own": "Your own Browser Use key (BYOK) is in use: this install's cloud browsers run on your Browser Use "
                 "account and Browser Use bills you for them — not your HyperC wallet.",
    "s_key_from_file": "Your own Browser Use key (BYOK) from this install's key file is in use (switched on with "
                       "HCB_BROWSER_USE_BYOK_FILE): cloud browsers run on that Browser Use account — not your HyperC "
                       "wallet.",
    "s_key_saved": "The Browser Use key is saved: new browsers open in the cloud.",
    "s_key_removed": "The Browser Use key is removed.",
    "s_privacy": "In the cloud, the pages, your logins and the robots' Vault typing pass through Browser Use's "
                 "hosted browser (HyperC's Browser Use account, or your own key's); cookies are kept in its profile "
                 "for this business and on this machine.",
    "b_title": "Browser",
    "b_label": "This business's browser",
    "b_tip": "Where this business's browser runs. Logins carry over: the app keeps its cookies for both.",
    "b_default": "Settings' choice ({choice})",
    "b_save": "Save",
    "b_said": "“{name}”'s browser: {choice} — a browser nobody is using reopens there now, one in use when it is next "
              "idle{note}.",
    "b_said_local_now": " (it opens on this machine for now: {why})",
    "robot_cloud": "Browser Use's cloud (stealth Chromium{proxy}); each command is a network round trip, page traffic "
                   "is billed per GB — read pages, not media; {captchas}",
    "robot_captchas_member": "CAPTCHAs stay the member's (`hcb browser handoff`)",
    "robot_captchas_cloud": "it solves the CAPTCHAs it can by itself (wait about 10 s, never click the challenge) — "
                            "one that still shows is the member's (`hcb browser handoff`)",
    "agents_cloud": "Browser Use's cloud (stealth Chromium{proxy}) — on this machine's Chromium whenever the cloud "
                    "cannot open; `hcb whoami` → browser says where it runs now; each command is a network round "
                    "trip, page traffic is billed per GB — read pages, not media; {captchas}",
    "dropped_manual": "the cloud browser's session ended before this went through — a new one is open on the same "
                      "page: do it again",
    "s_key_save": "Save",
    "s_key_save_tip": "Check the key with Browser Use and store it encrypted on this machine (save an empty field to "
                      "remove it)",
    "starting": "Starting the cloud browser…",
    "robot_local": "this machine's headless Chromium",
    "robot_auto": "this machine's headless Chromium first; a site that shows a bot check moves to Browser Use's cloud "
                  "browser by itself (then with a residential IP) — `open` says where (`browser`)",
    "agents_auto": "this machine's headless Chromium first; a site that shows a bot check (Cloudflare's \"Just a "
                   "moment\", an \"Access denied\" page) moves by itself to Browser Use's cloud browser, then to it "
                   "with a residential IP — `hcb browser open` says where it ran (`browser`, `rung`); in the cloud each "
                   "command is a network round trip and page traffic is billed per GB — read pages, not media; "
                   "{captchas}",
    "robot_fallback": "this machine's headless Chromium for now ({why})",
    "no_profile": "This business's cloud browser opened without a saved profile (at most 25 per HyperC account, across "
                  "all your workspaces). The app restores its cookies and local site storage; a site that keeps its "
                  "sign-in elsewhere, and Google itself, need signing in again — by its sign-in steps or by you. "
                  "Deleting (not archiving) businesses you no longer use frees profiles.",
    "no_profile_own": "Browser Use refused a new profile on your own key (your Browser Use plan's limit). The app "
                      "restores this business's cookies and local site storage; a site that keeps its sign-in "
                      "elsewhere, and Google itself, need signing in again.",
    "no_profile_short": "No saved profile — cookies and site storage restored from the app's copy",
    "no_profile_bell": "“{biz}”: {words}",
}


class CloudUnavailable(RuntimeError):
    """A cloud browser could not be started or reached: `code` is one of WORDS' why_* keys (without the prefix)."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(WORDS.get(f"why_{code}", code) + (f" ({detail})" if detail else ""))


db.register_schema("""
CREATE TABLE IF NOT EXISTS cloud_browser_sessions (
  id TEXT PRIMARY KEY,
  business_id TEXT,
  started_at REAL NOT NULL,
  timeout_at REAL,
  stopped_at REAL,
  status TEXT NOT NULL DEFAULT 'active',
  stop_reason TEXT,

  proxy TEXT,
  browser_cost REAL,
  proxy_mb REAL,
  proxy_cost REAL,
  via TEXT,
  charge REAL
);
CREATE INDEX IF NOT EXISTS cloud_browser_sessions_started ON cloud_browser_sessions(started_at);
CREATE INDEX IF NOT EXISTS cloud_browser_sessions_status ON cloud_browser_sessions(status, started_at);
""")
db.ensure_column("cloud_browser_sessions", "via", "TEXT")
db.ensure_column("cloud_browser_sessions", "charge", "REAL")

_lock = threading.Lock()
_cool: dict[str, Any] = {"until": 0.0, "code": ""}
_bcool: dict[str, dict] = {}
_live: dict[str, float] = {}
_stops: list[threading.Thread] = []
_sweep = {"at": 0.0, "running": False}
_urls: dict[str, set[str]] = {}
_skeys: dict[str, str] = {}
_retry: dict[str, str] = {}
_profiles: dict[str, dict] = {}



_KEY_RE = re.compile(r"^bu_[A-Za-z0-9_\-]{8,200}$")
VAULT_NAME = "__browser_use_key"
_kcache: dict[str, Any] = {"at": 0.0, "val": ("", None)}
KEY_CACHE_S = 30


_said: set[str] = set()


def byok_file_on() -> bool:
    """HCB_BROWSER_USE_BYOK_FILE=1: a key file holds the member's own Browser Use key and may be used."""
    return (os.environ.get(BYOK_FILE_ENV) or "").strip().lower() in ("1", "on", "true", "yes")


def _key_and_source() -> tuple[str, str | None]:
    now = time.time()
    if now - _kcache["at"] < KEY_CACHE_S:
        return _kcache["val"]
    val: tuple[str, str | None] = ("", None)
    try:
        from . import vault
        k = vault.secret(VAULT_NAME).strip()
    except Exception:
        k = ""
    if k:
        val = (k, "settings")
    else:
        on = byok_file_on()
        for path in (KEY_FILE, WORKSPACE_KEY_FILE):
            k = config.read_secret_file(path)
            if not k:
                continue
            if on:
                val = (k, "file")
                break
            if str(path) not in _said:
                _said.add(str(path))
                print(f"[cloud-browser] the Browser Use key file {path} is ignored: it is used only as the member's "
                      f"own key, with {BYOK_FILE_ENV}=1 — cloud browsers go through HyperC's metered hub (or the "
                      f"member's key in Settings → Browser)", flush=True)
    _kcache.update(at=now, val=val)
    return val


def key() -> str:
    """The Browser Use API key ('' = none)."""
    return _key_and_source()[0]


def key_view() -> dict:
    k, src = _key_and_source()
    h = _hub_state() if not k else {}
    return {"set": bool(k), "source": src, "hub": bool(h.get("ready")), "margin": h.get("margin")}


def _account_url() -> str:
    """Browser Use's account endpoint (credits, concurrency) — a v2 path the v4 key reads too."""
    base = BROWSER_USE_URL
    return (base[: -len("/v4")] if base.endswith("/v4") else base) + "/v2/billing/account"


def account(k: str | None = None) -> dict:
    k = (k if k is not None else key()).strip()
    if not k:
        return {"ok": False, "status": None}
    try:
        r = httpx.get(_account_url(), timeout=20, headers={"X-Browser-Use-API-Key": k,
                                                         "User-Agent": config.USER_AGENT})
    except httpx.HTTPError as e:
        return {"ok": False, "status": None, "error": type(e).__name__}
    if r.status_code != 200:
        return {"ok": False, "status": r.status_code}
    try:
        b = r.json() or {}
    except ValueError:
        b = {}
    return {"ok": True, "status": 200, "credits_usd": _money(b.get("totalCreditsBalanceUsd")),
            "concurrent": b.get("concurrentSessionLimit"), "active": b.get("activeSessionCount"),
            "free_tier": bool(b.get("isFreeTier"))}


def set_key(value: str | None) -> dict:
    from . import vault
    v = (value or "").strip()
    acc: dict = {}
    if not v:
        vault.delete(VAULT_NAME)
    else:
        if not _KEY_RE.match(v):
            raise ValueError(WORDS["key_refused"])
        acc = account(v)
        if not acc.get("ok"):
            if acc.get("status") in (401, 403):
                raise ValueError(WORDS["key_rejected"].format(status=acc["status"]))
            if acc.get("status") is None or int(acc.get("status") or 0) >= 500:
                raise ValueError(WORDS["key_unchecked"])
            raise ValueError(WORDS["key_rejected"].format(status=acc.get("status")))
        vault.put(VAULT_NAME, kind="api_key", secret=v, notes="Browser Use API key (cloud browser)")
    _kcache["at"] = 0.0
    with _lock:
        _cool.update(until=0.0, code="")
        _bcool.clear()
    return {**key_view(), "account": {k: acc.get(k) for k in ("credits_usd", "concurrent", "active", "free_tier")}
            if acc else None}


def _headers(k: str | None = None) -> dict:
    return {"X-Browser-Use-API-Key": k or key(), "Content-Type": "application/json",
            "User-Agent": config.USER_AGENT}



_hub: dict[str, Any] = {"at": 0.0, "fp": "", "ready": False, "why": "", "margin": None, "max": None,
                        "probing": False, "loaded": False, "pool": False}
HUB_SETTING = "cloud_browser_hub"
_hkeys: dict[str, str] = {}


def _p34_key() -> str:
    from . import account
    try:
        k = account.p34_key()
        return "" if not k or account.is_free_key(k) else k
    except Exception:
        return ""


def _hub_allowed() -> bool:
    return config.EDITION == "cloud" or _chose_cloud()


def _fp(k: str) -> str:
    return hashlib.sha256(k.encode()).hexdigest()[:16] if k else ""


def _hub_headers(k: str, bid: str | None = None, initiator: str = "robot") -> dict:
    h = {"Authorization": f"Bearer {k}", "Content-Type": "application/json", "User-Agent": config.USER_AGENT,
         "X-HCB-Install": _install(), "X-HCB-Source": "browser",
         "X-HCB-Initiator": initiator if initiator in ("robot", "member", "agent") else "robot"}
    if bid:
        h["X-HCB-Business"] = str(bid)[:64]
    return h


def _hub_probe(k: str, fp: str) -> None:
    """GET {HUB_URL}/v1/browser: whether HyperC serves this install's cloud browsers, its margin and per-account limit."""
    now = time.time()
    try:
        r = httpx.get(f"{config.HUB_URL}/v1/browser", headers=_hub_headers(k), timeout=HUB_TIMEOUT_S)
    except httpx.HTTPError:
        r = None
    with _lock:
        _hub["probing"] = False
        if r is None or r.status_code >= 500:
            if _hub["fp"] != fp:
                _hub.update(fp=fp, ready=False, why="unanswered", margin=None, max=None)
            _hub["at"] = now - HUB_CACHE_S + HUB_RETRY_S
            return
        b: Any = {}
        if r.status_code == 200:
            try:
                b = r.json() or {}
            except ValueError:
                b = {}
        b = b if isinstance(b, dict) else {}
        why = (str(b.get("reason") or "") if r.status_code == 200 else
               "hub_auth" if r.status_code in (401, 403) else "absent" if r.status_code == 404 else
               f"HTTP {r.status_code}")
        was = _hub["ready"] if _hub["fp"] == fp else None
        _hub.update(at=now, fp=fp, ready=r.status_code == 200 and b.get("ready") is True, why=why,
                    margin=_money(b.get("margin")), max=b.get("max_concurrent"),
                    pool=isinstance(b.get("pool"), dict))
        keep = {k: _hub[k] for k in ("at", "fp", "ready", "why", "margin", "max", "pool")}
        flipped = was is not None and was != _hub["ready"]
    try:
        db.set_setting(HUB_SETTING, keep)
    except Exception as e:
        print(f"[cloud-browser] hub verdict not kept: {e}", flush=True)
    if flipped or was is None:
        manuals_changed()


def _hub_state(wait: bool = False) -> dict:
    k = _p34_key()
    if not k:
        return {"ready": False, "why": "no_p34_key", "margin": None, "max": None}
    if not _hub_allowed():
        return {"ready": False, "why": "not_chosen", "margin": None, "max": None}
    fp = _fp(k)
    with _lock:
        if not _hub["loaded"]:
            _hub["loaded"] = True
            try:
                kept = db.get_setting(HUB_SETTING, None)
            except Exception:
                kept = None
            if isinstance(kept, dict) and kept.get("fp") == fp and not _hub["fp"]:
                _hub.update(fp=fp, ready=bool(kept.get("ready")), why=str(kept.get("why") or ""),
                            margin=kept.get("margin"), max=kept.get("max"), pool=bool(kept.get("pool")), at=0.0)
        st = dict(_hub)
        fresh = st["fp"] == fp and time.time() - st["at"] < HUB_CACHE_S
        go = not fresh and not st["probing"]
        if go and not wait:
            _hub["probing"] = True
    if fresh:
        return st
    if wait:
        _hub_probe(k, fp)
        with _lock:
            return dict(_hub)
    if go:
        threading.Thread(target=_hub_probe, args=(k, fp), daemon=True, name="cloud-browser-hub").start()
    return st if st["fp"] == fp else {"ready": False, "why": "unknown", "margin": None, "max": None}


def hub_changed() -> None:
    with _lock:
        _hub["at"] = 0.0


_PATH_WORDS = {"settings": "the member's own Browser Use key (Settings → Browser, BYOK) — not metered by HyperC's "
                           "hub",
               "file": f"the member's own Browser Use key from a key file ({BYOK_FILE_ENV}=1, BYOK) — not metered by "
                       "HyperC's hub",
               "hub": "HyperC's hub (metered, charged to the member's HyperC wallet)",
               "": "none (no key of the member's own, HyperC's hub not serving them): the local browser"}
_path_said: list = [None]


def provider(wait: bool = False) -> str:
    k, src = _key_and_source()
    p = "own" if k else ("hub" if _hub_state(wait).get("ready") else "")
    path = (src or "settings") if p == "own" else p
    if _path_said[0] != path:
        _path_said[0] = path
        print(f"[cloud-browser] cloud browsers: {_PATH_WORDS.get(path, path)}", flush=True)
    return p



CLASSES = ("H", "P", "C", "R", "B")
CLASS_WAIT_S = {"H": 60, "P": 300, "C": 120, "R": 120, "B": 600}
CLASS_MINUTES = {"H": 60, "P": 60, "C": 20, "R": 20, "B": 20}
RECENT_S = 600
BEAT_S = 30
POLL_WAIT_S = 20
QUEUE_RETRY_S = 3
LOCAL_AFTER_S = 900
LEASE_FINAL = ("released", "expired", "left", "go_local", "failed", "not_found")
LEASE_WAITING = ("queued", "granting")


class CloudQueued(RuntimeError):
    """No cloud browser is free for this business yet: its lease waits in the hub's line (`position`, `eta_s`)."""

    def __init__(self, lease: str, position: int | None, eta_s: float | None, cls: str):
        self.lease, self.position, self.eta_s, self.cls = lease, position, eta_s, cls
        super().__init__(WORDS["queued"].format(position=position or "?", eta=_eta_words(eta_s)))


def _eta_words(eta_s: Any) -> str:
    try:
        e = float(eta_s)
    except (TypeError, ValueError):
        return "a few minutes"
    return f"{max(int(e), 1)} s" if e < 90 else f"{round(e / 60)} min"


_leases: dict[str, dict] = {}
_sid_lease: dict[str, str] = {}
_recent: dict[str, float] = {}
_go_local: dict[str, float] = {}
_lease_wake = threading.Event()
_lease_thread: list = [None]


def leases_on() -> bool:
    """This install's cloud browsers come from the hub's shared pool (cached verdict — never a network wait)."""
    return provider() == "hub" and bool(_hub_state().get("pool"))


def leased(bid: str | None) -> bool:
    with _lock:
        lse = _leases.get(str(bid))
        return bool(lse and lse["status"] == "active")


def lease_class(bid: str, initiator: str = "robot", pay: bool = False, script: bool = False) -> str:
    """The class a request of this business waits in: H the member, P the pay robot, B a collector or monitor, C a robot whose business held a lease in the last RECENT_S, R any other robot."""
    if initiator == "member":
        return "H"
    if pay:
        return "P"
    if script:
        return "B"
    return "C" if time.time() - _recent.get(str(bid), 0) < RECENT_S else "R"


def _lease_post(path: str, body: dict, k: str, bid: str | None = None, initiator: str = "robot",
                timeout: Any = HUB_TIMEOUT_S) -> httpx.Response:
    return httpx.post(f"{config.HUB_URL}{path}", headers=_hub_headers(k, bid, initiator), json=body, timeout=timeout)


UNASKED_S = 20
UNUSED_S = 60
FINAL_KEEP_S = 30
B_IDLE_S = 120


def _take_answer(bid: str, lse: dict, b: dict) -> dict:
    """The hub's word on a lease (an acquire's, a poll's): its status, place, session."""
    st = str(b.get("status") or "")
    lse.update(status=st or lse.get("status"), position=b.get("position"), eta_s=b.get("eta_s"))
    if b.get("session") and st == "active" and not lse.get("session"):
        lse.update(session=b["session"], used=False, granted_at=time.time())
    for k in ("idle_release_s", "max_hold_s"):
        if b.get(k) is not None:
            lse[k] = b[k]
    if b.get("error"):
        lse["error"] = str(b["error"])[:200]
    return lse


def _acquire(bid: str, cls: str, rung: str, wait_s: float, initiator: str) -> dict:
    """POST {HUB}/v1/browser/leases: the business's lease — active (its browser), queued (its place) or go_local."""
    k = _p34_key()
    if not k:
        raise CloudUnavailable("no_key")
    proxy = proxy_for(rung)
    body = {"business": str(bid)[:64], "install": _install(), "class": cls, "wait_s": int(max(wait_s, 0)),
            "minutes": CLASS_MINUTES.get(cls, 20), "proxy": proxy or "off", "captchas": captchas_for(bid),
            "profile": True, "screen": dict(SCREEN), "idem_key": _idem_key(bid)}
    try:
        r = _lease_post("/v1/browser/leases", body, k, bid, initiator, HUB_CREATE_TIMEOUT)
    except httpx.HTTPError as e:
        cool("hub_unavailable")
        raise CloudUnavailable("hub_unavailable", type(e).__name__) from None
    if r.status_code not in (200, 201, 202):
        if r.status_code == 503 and _hub_code(r) == "browser_disabled":
            with _lock:
                _hub["pool"] = False
            return _old_route(bid, rung, initiator)
        code, secs = _classify_hub(r)
        cool(code, secs, bid)
        raise CloudUnavailable(code, f"HTTP {r.status_code}")
    try:
        b = r.json() or {}
    except ValueError:
        b = {}
    now = time.time()
    if str(b.get("status") or "") == "go_local" or not b.get("lease"):
        return {"id": None, "status": "go_local", "position": b.get("position"), "eta_s": b.get("eta_s")}
    lse = {"id": str(b["lease"]), "status": "queued", "cls": cls, "rung": rung, "proxy": proxy, "key": k,
           "deadline": now + wait_s, "created": now, "session": None, "used": False, "idle_release_s": 900,
           "yield_by": None, "max_hold_s": None, "initiator": initiator, "asked_at": now}
    _take_answer(bid, lse, b)
    with _lock:
        _leases[str(bid)] = lse
    _lease_start_thread()
    return lse


def _idem_key(bid: str) -> str:
    who = hashlib.sha256(f"{_install()}:{bid}".encode()).hexdigest()[:32]
    return f"{who}:{int(time.time() // 30)}"


def _old_route(bid: str, rung: str, initiator: str) -> dict:
    return {"id": None, "status": "go_local", "position": None, "eta_s": None, "old_route": True}


def _leave(bid: str, why: str = "left") -> None:
    """The business's lease given back — queued: out of the line; active: its browser stopped (`release`)."""
    with _lock:
        lse = _leases.pop(str(bid), None)
    if not lse or not lse.get("id"):
        return
    try:
        httpx.delete(f"{config.HUB_URL}/v1/browser/leases/{lse['id']}", params={"reason": why},
                     headers=_hub_headers(lse.get("key") or _p34_key()), timeout=HUB_TIMEOUT_S)
    except httpx.HTTPError as e:
        print(f"[cloud-browser] lease not left ({type(e).__name__}): the hub expires it", flush=True)


def lease_ready(bid: str, rung: str, cls: str, initiator: str = "robot") -> dict:
    now = time.time()
    with _lock:
        cur = _leases.get(str(bid))
        if cur:
            cur["asked_at"] = now
        lse = dict(cur or {})
    if lse and lse.get("status") == "active" and not lse.get("used") and \
            RUNGS.index(lse.get("rung") or "cloud") < RUNGS.index(rung):
        _leave(bid, "moved")
        lse = {}
    if lse.get("status") == "active":
        return {"state": "active"}
    if lse.get("status") in LEASE_WAITING:
        if now >= lse.get("deadline", now):
            _leave(bid, "timeout")
            return {"state": "go_local", "waited": int(now - lse.get("created", now))}
        return {"state": "queued", "position": lse.get("position"), "eta_s": lse.get("eta_s"),
                "waited": int(now - lse.get("created", now)), "lease": lse.get("id")}
    if lse.get("status") in LEASE_FINAL:
        with _lock:
            _leases.pop(str(bid), None)
        if lse.get("status") == "go_local" or (lse.get("status") == "expired" and lse.get("reason") == "unpolled"):
            return {"state": "go_local", "waited": int(now - lse.get("created", now))}
    got = _acquire(bid, cls, rung, CLASS_WAIT_S.get(cls, 120), initiator)
    if got.get("old_route"):
        return {"state": "active"}
    if got["status"] == "active":
        return {"state": "active"}
    if got["status"] in LEASE_WAITING:
        return {"state": "queued", "position": got.get("position"), "eta_s": got.get("eta_s"), "waited": 0,
                "lease": got.get("id")}
    return {"state": "go_local", "waited": 0, "eta_s": got.get("eta_s")}


_pending_open: dict[str, str] = {}


def member_waits(bid: str, url: str | None) -> None:
    """The member's own open waits in the line (H): opened by itself once granted, while the Browser tab is open."""
    if url:
        _pending_open[str(bid)] = url


def touch(bid: str) -> str | None:
    with _lock:
        lse = _leases.get(str(bid))
        if not lse:
            return None
        lse["asked_at"] = time.time()
        if lse["status"] == "active" and not lse.get("used") and lse.get("cls") == "H":
            return _pending_open.pop(str(bid), None) or "about:blank"
    return None


def gave_up(bid: str) -> None:
    """Its wait ran out: this business's browser opens on this machine for LOCAL_AFTER_S."""
    _go_local[str(bid)] = time.time() + LOCAL_AFTER_S


def _lease_start(bid: str, profile: bool, initiator: str, rung: str, cls: str | None = None) -> dict:
    want = proxy_for(rung)
    with _lock:
        lse = _leases.get(str(bid))
        fresh = bool(lse and lse["status"] == "active" and not lse.get("used") and lse.get("session")
                     and RUNGS.index(lse.get("rung") or "cloud") >= RUNGS.index(rung))
        moving = bool(lse and lse["status"] == "active" and lse.get("used") and not fresh
                      and (lse.get("proxy") or "") != want)
        stale = bool(lse and lse["status"] == "active" and not fresh and not moving)
    if moving:
        sess = renew(bid, proxy=want, rung=rung)
        if sess is not None:
            return {**sess, "renewed": True}
        stale = True
    if stale:
        _leave(bid, "moved")
    if not fresh:
        with _lock:
            q = _leases.get(str(bid))
            if q:
                q["asked_at"] = time.time()
        if q and q["status"] in LEASE_WAITING:
            raise CloudQueued(q["id"], q.get("position"), q.get("eta_s"), q["cls"])
        cls = cls or lease_class(bid, initiator)
        got = _acquire(bid, cls, rung, CLASS_WAIT_S.get(cls, 120), initiator)
        if got["status"] in LEASE_WAITING:
            raise CloudQueued(got["id"], got.get("position"), got.get("eta_s"), cls)
        if got.get("old_route"):
            return _hub_start(bid, profile, initiator, rung)
        if got["status"] != "active":
            raise CloudUnavailable("hub_busy", "no cloud browser free")
    with _lock:
        lse = _leases[str(bid)]
        lse["used"] = True
        rung = lse.get("rung") or rung
        want = lse.get("proxy") or ""
        sess, k = dict(lse["session"]), lse["key"]
    sid, cdp = str(sess.get("id") or ""), sess.get("cdpUrl")
    if not sid or not cdp:
        _leave(bid, "failed_connect")
        raise CloudUnavailable("hub_unavailable", "no CDP address")
    with _lock:
        _hkeys[sid] = k
        _sid_lease[sid] = lse["id"]
    out = {**_started(bid, sid, str(cdp), sess, want, bool(sess.get("captchas")),
                      int(sess.get("minutes") or CLASS_MINUTES.get(lse["cls"], 20)), "hub", HUB_MARK,
                      asked=True, got=_profile_got(sess)),
           "rung": rung, "lease": lse["id"]}
    st = _hub_state()
    note_once("hub_first", WORDS["hub_first"].format(country=setting("country").upper(),
                                                     margin=f"{st['margin']:g}" if st.get("margin") else "HyperC's"),
              every=None)
    return out


def renew(bid: str, proxy: str | None = None, rung: str | None = None) -> dict | None:
    with _lock:
        lse = dict(_leases.get(str(bid)) or {})
    if lse.get("status") != "active" or not lse.get("id"):
        return None
    body: dict[str, Any] = {"minutes": CLASS_MINUTES.get(lse["cls"], 20)}
    if proxy is not None:
        body["proxy"] = proxy or "off"
    try:
        r = _lease_post(f"/v1/browser/leases/{lse['id']}/renew", body,
                        lse["key"], bid, lse.get("initiator") or "robot", HUB_CREATE_TIMEOUT)
        b = r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        b = None
    sess = (b or {}).get("session") if isinstance(b, dict) else None
    if not sess or not sess.get("cdpUrl"):
        return None
    old = (lse.get("session") or {}).get("id")
    with _lock:
        cur = _leases.get(str(bid))
        if cur:
            cur.update(session=sess, used=True)
            if proxy is not None:
                cur.update(proxy=proxy or "", rung=rung or cur.get("rung"))
        if old:
            _sid_lease.pop(old, None)
            _live.pop(old, None)
            _urls.pop(old, None)
            _skeys.pop(old, None)
            _hkeys.pop(old, None)
        _hkeys[str(sess["id"])] = lse["key"]
        _sid_lease[str(sess["id"])] = lse["id"]
    if old:
        _record_stop(old, "renewed", None, "hub")
    return {**_started(bid, str(sess["id"]), str(sess["cdpUrl"]), sess,
                       (proxy if proxy is not None else lse.get("proxy")) or "", bool(sess.get("captchas")),
                       int(sess.get("minutes") or 20), "hub", HUB_MARK, asked=True, got=_profile_got(sess)),
            "rung": rung or lse.get("rung") or "cloud", "lease": lse["id"], "renewed_from": old}


def idle_release(bid: str) -> float | None:
    """How long a leased browser may sit unused (the hub's answer: long while the pool has room, short while others wait); None for a browser that is no lease."""
    with _lock:
        lse = _leases.get(str(bid))
        if not lse or lse["status"] != "active":
            return None
        rel = float(lse.get("idle_release_s") or 900)
        return min(rel, B_IDLE_S) if lse.get("cls") == "B" else rel


def yield_due(bid: str) -> float | None:
    with _lock:
        lse = _leases.get(str(bid))
        return lse.get("yield_by") if lse and lse["status"] == "active" else None


def _lease_start_thread() -> None:
    with _lock:
        t = _lease_thread[0]
        if t is not None and t.is_alive():
            _lease_wake.set()
            return
        t = threading.Thread(target=_lease_loop, daemon=True, name="cloud-browser-leases")
        _lease_thread[0] = t
    t.start()


def _lease_loop() -> None:
    last_beat = 0.0
    while True:
        try:
            now = time.time()
            with _lock:
                ls = {b: dict(x) for b, x in _leases.items()}
                for b, x in ls.items():
                    if x["status"] in LEASE_FINAL and now - x.get("ended_at", now) > FINAL_KEEP_S:
                        _leases.pop(b, None)
            for b, x in ls.items():
                if x["status"] in LEASE_WAITING and now - x.get("asked_at", now) > UNASKED_S:
                    _leave(b, "gone")
                elif x["status"] == "active" and not x.get("used") and now - x.get("granted_at", now) > UNUSED_S:
                    _leave(b, "unused")
            with _lock:
                ls = {b: dict(x) for b, x in _leases.items()}
            queued = {b: x for b, x in ls.items() if x["status"] in LEASE_WAITING}
            active = {b: x for b, x in ls.items() if x["status"] == "active" and x.get("used")}
            if not queued and not active:
                untaken = any(x["status"] == "active" and not x.get("used") for x in ls.values())
                if _lease_wake.wait(min(BEAT_S, max(UNUSED_S / 3, 0.5)) if untaken else BEAT_S):
                    _lease_wake.clear()
                continue
            if active and time.time() - last_beat >= BEAT_S - 1:
                _beat(active)
                last_beat = time.time()
            room = max(1.0, BEAT_S - (time.time() - last_beat))
            if any(x["status"] == "active" and not x.get("used") for x in ls.values()):
                room = min(room, max(UNUSED_S / 3, 0.5))
            if queued:
                _poll(queued, min(POLL_WAIT_S, room))
            elif _lease_wake.wait(room):
                _lease_wake.clear()
        except Exception as e:
            print(f"[cloud-browser] lease loop: {type(e).__name__}", flush=True)
            time.sleep(5)


def _by_key(ls: dict[str, dict]) -> dict[str, list[tuple[str, dict]]]:
    out: dict[str, list] = {}
    for b, x in ls.items():
        out.setdefault(x.get("key") or "", []).append((b, x))
    return out


def _poll(queued: dict[str, dict], wait_s: float) -> None:
    for k, items in _by_key(queued).items():
        if not k:
            continue
        r = None
        try:
            r = _lease_post("/v1/browser/leases/poll", {"leases": [x["id"] for _, x in items], "wait_s": int(wait_s)},
                            k, timeout=wait_s + 15)
            got = {str(a.get("lease")): a for a in ((r.json() or {}).get("leases") or [])} if r.status_code == 200 \
                else None
        except (httpx.HTTPError, ValueError):
            got = None
        if got is None:
            if r is not None and getattr(r, "status_code", 0) in (401, 403, 404):
                with _lock:
                    for b, x in items:
                        cur = _leases.get(b)
                        if cur and cur["id"] == x["id"]:
                            cur.update(status="go_local", ended_at=time.time())
            time.sleep(min(wait_s, 5))
            continue
        with _lock:
            for b, x in items:
                a = got.get(x["id"])
                cur = _leases.get(b)
                if a and cur and cur["id"] == x["id"]:
                    _take_answer(b, cur, a)
                    if a.get("reason"):
                        cur["reason"] = a["reason"]
                    if cur["status"] in LEASE_FINAL:
                        cur["ended_at"] = time.time()


def _beat(active: dict[str, dict]) -> None:
    from . import browser
    for k, items in _by_key(active).items():
        if not k:
            continue
        body = {"leases": [{"lease": x["id"], **browser.lease_facts(b)} for b, x in items]}
        try:
            r = _lease_post("/v1/browser/leases/heartbeat", body, k)
            got = {str(a.get("lease")): a for a in ((r.json() or {}).get("leases") or [])} if r.status_code == 200 \
                else {}
        except (httpx.HTTPError, ValueError):
            continue
        ask = []
        with _lock:
            for b, x in items:
                a = got.get(x["id"])
                cur = _leases.get(b)
                if not a or not cur or cur["id"] != x["id"]:
                    continue
                cur.update(idle_release_s=a.get("idle_release_s") or cur.get("idle_release_s"),
                           yield_by=a.get("yield_by"), max_hold_s=a.get("max_hold_s"))
                if str(a.get("status") or "active") != "active":
                    cur["status"] = str(a.get("status"))
                elif a.get("yield_by"):
                    ask.append(b)
        for b in ask:
            browser.lease_yield(b)


def _lease_released(sid: str) -> str | None:
    """The lease of a cloud browser about to stop (its stop is the lease's release), popped; None for none."""
    with _lock:
        lid = _sid_lease.pop(sid, None)
        if not lid:
            return None
        for b, x in list(_leases.items()):
            if x.get("id") == lid:
                _leases.pop(b, None)
                _recent[b] = time.time()
        return lid


def _retry_after(r: httpx.Response) -> float | None:
    try:
        v = float(r.headers.get("Retry-After") or "")
    except (TypeError, ValueError):
        return None
    return min(max(v, 5.0), 600.0)


def _classify_hub(r: httpx.Response) -> tuple[str, float | None]:
    """A refusal of HyperC's hub → (cooldown code, seconds or None for the default)."""
    s = r.status_code
    try:
        b = r.json()
        e = b.get("error") if isinstance(b, dict) else None
        code = str(e.get("code") or "") if isinstance(e, dict) else ""
    except ValueError:
        code = ""
    if s in (401, 403):
        hub_changed()
        return "hub_auth", None
    if s == 402:
        return "wallet", None
    if s == 429:
        if code == "browser_rate_limited":
            return "rate", _retry_after(r) or 30.0
        return ("hub_limit" if code == "too_many_browsers" else "hub_busy"), _retry_after(r)
    if s in (400, 422):
        try:
            msg = str(((r.json() or {}).get("error") or {}).get("message") or "")
        except (ValueError, AttributeError):
            msg = ""
        print(f"[cloud-browser] HyperC's hub refused the request (HTTP {s}{', ' + code if code else ''}): "
              f"{redact(msg, limit=200)}", flush=True)
        return "hub_request", None
    if s == 404:
        hub_changed()
        return "hub_unavailable", 3600.0
    if code in ("browser_not_configured", "browser_disabled"):
        hub_changed()
    return "hub_unavailable", _retry_after(r)


def _hub_costs(b: Any) -> dict | None:
    """The hub's stop answer in the shape of Browser Use's session (what _record_stop reads), with its charge."""
    if not isinstance(b, dict):
        return None
    return {"finishedAt": b.get("stoppedAt"), "browserCost": b.get("browserCost"), "proxyUsedMb": b.get("proxyMb"),
            "proxyCost": b.get("proxyCost"), "charge": b.get("chargeUsd")}


def _list_hub(status: str = "active") -> list[dict] | None:
    k = _p34_key()
    if not k:
        return None
    try:
        r = httpx.get(f"{config.HUB_URL}/v1/browser/sessions", headers=_hub_headers(k), timeout=HUB_TIMEOUT_S,
                      params={"status": status, "install": _install(), "limit": "200"})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    try:
        items = (r.json() or {}).get("sessions") or []
    except (ValueError, AttributeError):
        return None
    return [i for i in items if isinstance(i, dict) and i.get("id")]



def setting(name: str):
    """The cloud browser's install settings, clamped: backend, proxy ('' = none), captchas, minutes."""
    if name == "backend":
        v = str(db.get_setting("browser_backend", "auto") or "auto")
        return v if v in BACKENDS else "auto"
    if name == "proxy":
        v = str(db.get_setting("cloud_browser_proxy", "auto") or "").lower()
        if v in ("off", "none", ""):
            return "off"
        return v if v == "auto" or v in PROXIES or re.fullmatch(r"[a-z]{2}", v) else "auto"
    if name == "country":
        v = str(db.get_setting("cloud_browser_country", "us") or "us").lower()
        return v if v in PROXIES or re.fullmatch(r"[a-z]{2}", v) else "us"
    if name == "captchas":
        return bool(db.get_setting("cloud_browser_captchas", False))
    if name == "minutes":
        try:
            m = int(db.get_setting("cloud_browser_session_minutes", 60))
        except (TypeError, ValueError):
            m = 60
        return min(max(m, SESSION_MINUTES[0]), SESSION_MINUTES[1])
    raise KeyError(name)


def check_setting(k: str, v: Any, who: dict) -> Any:
    try:
        out = validate_settings({k: v})[k]
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if who.get("agent") and not (k == "browser_backend" and out == "local"):
        raise HTTPException(403, WORDS["agent_refused"].format(who=who.get("label") or "an agent"))
    if k == "browser_backend" and out == MEMBER:
        _link().refuse_guest(who)
    return out


def _not_global(ip: ipaddress._BaseAddress) -> bool:
    return not ip.is_global or ip.is_multicast


def private_host(url: str | None, resolve: bool = False) -> str | None:
    if (os.environ.get("HCB_CLOUD_BROWSER_PRIVATE") or "").lower() == "allow":
        return None
    raw = psl.clean_url(url)
    if raw.lower().startswith(("about:", "data:", "blob:", "chrome-error:")) or not raw:
        return None
    _scheme, raw_h, _ok = psl.split_url(raw, "https")
    h = (psl.canon_host(raw_h) or raw_h.strip("[]")).strip(".").lower()
    if not h:
        return None
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        return h
    try:
        return h if _not_global(ipaddress.ip_address(h)) else None
    except ValueError:
        pass
    if re.fullmatch(r"(?:0x[0-9a-f]*|\d+)(?:\.(?:0x[0-9a-f]*|\d+)){0,3}", h):
        try:
            return h if _not_global(ipaddress.ip_address(socket.inet_aton(h))) else None
        except (OSError, ValueError):
            return h
    if "." not in h:
        return h
    if resolve:
        try:
            infos = socket.getaddrinfo(h, None, proto=socket.IPPROTO_TCP)
        except (OSError, UnicodeError):
            return None
        for info in infos:
            try:
                if _not_global(ipaddress.ip_address(info[4][0].split("%")[0])):
                    return h
            except ValueError:
                continue
    return None


def validate_settings(body: dict) -> dict:
    out: dict[str, Any] = {}
    if "browser_backend" in body:
        v = str(body["browser_backend"] or "").strip().lower()
        if v not in BACKENDS:
            raise ValueError(WORDS["backend_unknown"])
        out["browser_backend"] = v
    if "cloud_browser_proxy" in body:
        v = str(body["cloud_browser_proxy"] or "off").strip().lower()
        if v in ("", "none"):
            v = "off"
        if v not in ("off", "auto") and v not in PROXIES:
            raise ValueError(WORDS["proxy_unknown"])
        out["cloud_browser_proxy"] = v
    if "cloud_browser_country" in body:
        v = str(body["cloud_browser_country"] or "").strip().lower()
        if v not in PROXIES:
            raise ValueError(WORDS["proxy_unknown"])
        out["cloud_browser_country"] = v
    if "cloud_browser_captchas" in body:
        out["cloud_browser_captchas"] = bool(body["cloud_browser_captchas"])
    if "cloud_browser_session_minutes" in body:
        try:
            m = int(body["cloud_browser_session_minutes"])
        except (TypeError, ValueError):
            raise ValueError(WORDS["minutes_range"]) from None
        if not SESSION_MINUTES[0] <= m <= SESSION_MINUTES[1]:
            raise ValueError(WORDS["minutes_range"])
        out["cloud_browser_session_minutes"] = m
    return out



db.register_schema("""
CREATE TABLE IF NOT EXISTS browser_sites (
  site TEXT PRIMARY KEY,
  rung TEXT NOT NULL,
  reason TEXT,
  set_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  walls INTEGER NOT NULL DEFAULT 1
);
""")
db.ensure_column("browser_sites", "told_rung", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("browser_sites", "only", "INTEGER NOT NULL DEFAULT 0")
db.ensure_column("browser_sites", "by", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("browser_sites", "member_wall_at", "REAL")
db.ensure_column("browser_sites", "prev_rung", "TEXT NOT NULL DEFAULT ''")
LIVE_ROW = "(expires_at>? OR only=1)"

_SECOND = {"co", "com", "net", "org", "gov", "edu", "ac", "or", "ne", "go"}


def site_of(url: str | None) -> str:
    """The registrable domain of a URL as the browser's guards read it (browser.site: www.shop.example.co.uk → example.co.uk; a shared host's tenant — store-a.myshopify.com — a site of its own); '' for none."""
    from . import browser
    return browser.site(browser.host_of(str(url or "")))


SITE_NAMING = "browser_sites_naming"


def _named_now(key: str) -> str:
    h = psl.canon_host(key)
    if not h:
        return ""
    if "." in h and ":" not in h and psl.is_public_suffix(h):
        return ""
    return psl.etld1(h)


def migrate_site_names() -> dict:
    from . import site_limits
    want = "psl " + psl.version()
    if psl.error() or db.get_setting(SITE_NAMING, "") == want:
        return {}
    rank = {r: i for i, r in enumerate(SITE_RUNGS)}
    out = {"deleted": 0, "moved": 0}
    with db._write_lock:
        conn = db.connect()
        try:
            for r in conn.execute("SELECT site, rung, only, expires_at FROM browser_sites").fetchall():
                k = r[0]
                n = _named_now(k)
                if n == k:
                    continue
                if n:
                    there = conn.execute("SELECT rung, only, expires_at FROM browser_sites WHERE site=?",
                                         (n,)).fetchone()
                    if there is None:
                        conn.execute("UPDATE browser_sites SET site=? WHERE site=?", (n, k))
                        out["moved"] += 1
                        continue
                    if rank.get(r[1], -1) > rank.get(there[0], -1):
                        conn.execute("DELETE FROM browser_sites WHERE site=?", (n,))
                        conn.execute("UPDATE browser_sites SET site=?, only=?, expires_at=? WHERE site=?",
                                     (n, max(int(r[2] or 0), int(there[1] or 0)), max(r[3], there[2]), k))
                    else:
                        conn.execute("UPDATE browser_sites SET only=?, expires_at=? WHERE site=?",
                                     (max(int(r[2] or 0), int(there[1] or 0)), max(r[3], there[2]), n))
                        conn.execute("DELETE FROM browser_sites WHERE site=?", (k,))
                    out["moved"] += 1
                    continue
                conn.execute("DELETE FROM browser_sites WHERE site=?", (k,))
                out["deleted"] += 1
            for r in conn.execute("SELECT site, rung, until_at, hits FROM browser_site_limits").fetchall():
                k, rung = r[0], r[1]
                n = _named_now(k)
                if n == k:
                    continue
                if n:
                    there = conn.execute("SELECT until_at FROM browser_site_limits WHERE site=? AND rung=?",
                                         (n, rung)).fetchone()
                    if there is None:
                        conn.execute("UPDATE browser_site_limits SET site=? WHERE site=? AND rung=?", (n, k, rung))
                    else:
                        conn.execute("UPDATE browser_site_limits SET until_at=?, hits=hits+? WHERE site=? AND rung=?",
                                     (max(r[2], there[0]), int(r[3] or 0), n, rung))
                        conn.execute("DELETE FROM browser_site_limits WHERE site=? AND rung=?", (k, rung))
                    out["moved"] += 1
                else:
                    conn.execute("DELETE FROM browser_site_limits WHERE site=? AND rung=?", (k, rung))
                    out["deleted"] += 1
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    db.set_setting(SITE_NAMING, want)
    if out["deleted"] or out["moved"]:
        print(f"[cloud-browser] site rows named anew by the public suffix list: {out['moved']} moved, "
              f"{out['deleted']} deleted", flush=True)
    return out


def _site_key(site_or_url: str | None) -> str:
    """A site name or a URL as its registrable domain (`assign_site` passes a bare site, the browser a URL)."""
    v = str(site_or_url or "").strip()
    return site_of(v if "://" in v else f"https://{v}/") if v else ""


def site_row(url: str | None) -> dict | None:
    """This site's row while it holds — {site, rung, only, by, member_wall_at, walls, set_at} — or None."""
    s = site_of(url)
    if not s:
        return None
    r = db.q1(f"SELECT site, rung, only, by, member_wall_at, walls, set_at, told_rung, prev_rung FROM browser_sites "
              f"WHERE site=? AND {LIVE_ROW}", (s, time.time()))
    return dict(r) if r and r["rung"] in SITE_RUNGS else None


def site_rung(url: str | None) -> str:
    r = site_row(url)
    return r["rung"] if r else "local"


def walls_here(url: str | None) -> bool:
    """A bot wall is known to keep this machine's own browser off the site: its ladder row, or — a site on the member's computer — the rung it came from, or the wall that moved it there."""
    r = site_row(url)
    if not r:
        return False
    if r["rung"] == MEMBER:
        return r["by"] == "wall" or r["prev_rung"] in RUNGS[1:]
    return r["rung"] != "local"


def site_up(url: str, rung: str, reason: str, over_member: bool = False) -> None:
    """A bot wall on the rung below: the site opens on `rung` from now on (for SITE_DAYS)."""
    s = site_of(url)
    if not s or rung not in RUNGS[1:] or private_host(url):
        return
    now = time.time()
    keep = ("browser_sites.only=1 OR (browser_sites.expires_at>? AND (browser_sites.rung='residential' OR "
            f"(browser_sites.rung='member'{' AND excluded.rung=' + repr('cloud') if over_member else ''})))")
    db.x("INSERT INTO browser_sites(site, rung, reason, set_at, expires_at, by) VALUES(?,?,?,?,?,'wall') ON "
         f"CONFLICT(site) DO UPDATE SET rung=CASE WHEN {keep} THEN browser_sites.rung ELSE excluded.rung END, "
         f"by=CASE WHEN {keep} THEN browser_sites.by ELSE 'wall' END, reason=excluded.reason, set_at=excluded.set_at, "
         "expires_at=CASE WHEN browser_sites.only=1 THEN browser_sites.expires_at ELSE excluded.expires_at END, "
         "walls=browser_sites.walls+1, "
         "told_rung=CASE WHEN browser_sites.expires_at>? THEN browser_sites.told_rung ELSE '' END",
         (s, rung, str(reason)[:120], now, now + SITE_DAYS * 86400, now, now, now))


def site_member(site_or_url: str, choice: str = "member", by: str = "member", reason: str = "") -> None:
    s = _site_key(site_or_url)
    if not s or private_host(f"https://{s}/"):
        return
    now = time.time()
    if choice == "off":
        db.x("DELETE FROM browser_sites WHERE site=? AND rung=?", (s, MEMBER))
        return
    only = 1 if choice == "only" else 0
    exp = now + (ONLY_EXPIRES_S if only else SITE_DAYS * 86400)
    by = by if by in ("wall", "link") else "member"
    walls = 1 if by == "wall" else 0
    cur = db.q1("SELECT rung, prev_rung, only, expires_at FROM browser_sites WHERE site=?", (s,))
    live = bool(cur and (cur["only"] or float(cur["expires_at"]) > now))
    prev = cur["rung"] if live and cur["rung"] in RUNGS else \
        (cur["prev_rung"] if live and cur["rung"] == MEMBER and cur["prev_rung"] in RUNGS else "local")
    db.x("INSERT INTO browser_sites(site, rung, reason, set_at, expires_at, walls, only, by, prev_rung) "
         "VALUES(?,?,?,?,?,?,?,?,?) "
         "ON CONFLICT(site) DO UPDATE SET rung=excluded.rung, reason=excluded.reason, set_at=excluded.set_at, "
         "walls=browser_sites.walls+excluded.walls, prev_rung=excluded.prev_rung, "
         "only=CASE WHEN excluded.by IN ('wall', 'link') THEN browser_sites.only ELSE excluded.only END, "
         "by=CASE WHEN excluded.by IN ('wall', 'link') AND browser_sites.only=1 THEN browser_sites.by "
         "ELSE excluded.by END, "
         "expires_at=CASE WHEN excluded.by IN ('wall', 'link') AND browser_sites.only=1 THEN browser_sites.expires_at "
         "ELSE excluded.expires_at END, "
         "told_rung=CASE WHEN browser_sites.rung=excluded.rung AND browser_sites.expires_at>? THEN "
         "browser_sites.told_rung ELSE '' END",
         (s, MEMBER, str(reason or by)[:120], now, exp, walls, only, by, prev, now))
    _fallback_forget(s)


def site_member_wall(url: str, reason: str = "") -> None:
    """A bot wall on the member's own computer: remembered on the site's row (`member_wall_at`) — a later wall on a residential IP never moves it back there."""
    s = site_of(url)
    if s:
        db.x("UPDATE browser_sites SET member_wall_at=?, walls=walls+1, reason=? WHERE site=?",
             (time.time(), str(reason or "wall")[:120], s))


def site_told(url: str | None, rung: str) -> bool:
    s = site_of(url)
    if not s or rung not in SITE_RUNGS[1:]:
        return False
    with db._write_lock:
        conn = db.connect()
        cur = conn.execute(f"UPDATE browser_sites SET told_rung=? WHERE site=? AND rung=? AND {LIVE_ROW} AND "
                           "told_rung!=?", (rung, s, rung, time.time(), rung))
        conn.commit()
        return cur.rowcount > 0


FALLBACK_TOLD = "browser_link_fallback_told"


def fallback_told(url: str | None) -> bool:
    r = site_row(url)
    if not r or r["rung"] != MEMBER:
        return False
    with db._write_lock:
        st = db.get_setting(FALLBACK_TOLD, {})
        st = st if isinstance(st, dict) else {}
        if st.get(r["site"]) == r["set_at"]:
            return False
        st[r["site"]] = r["set_at"]
        db.set_setting(FALLBACK_TOLD, dict(list(st.items())[-200:]))
        return True


def _fallback_forget(site: str) -> None:
    st = db.get_setting(FALLBACK_TOLD, {})
    if isinstance(st, dict) and site in st:
        st.pop(site, None)
        db.set_setting(FALLBACK_TOLD, st)


WALL_TITLES = ("just a moment", "attention required! | cloudflare", "pardon our interruption", "robot or human",
               "are you a robot", "please verify you are a human", "checking your browser", "ddos-guard",
               "verifying you are human")
WALL_SOFT_TITLES = ("access denied", "security check", "request unsuccessful", "you have been blocked", "one more step")
WALL_TEXT = ("checking your browser before accessing", "enable javascript and cookies to continue",
             "verify you are human", "unusual traffic from your computer", "access to this page has been denied",
             "please complete the security check", "the requested url was rejected", "why have i been blocked",
             "press & hold to confirm you are")
WALL_SELECTORS = ("#challenge-form", "#cf-challenge-running", "#challenge-running", "#cf-please-wait",
                  "iframe[src*='captcha-delivery.com']", "#px-captcha", "iframe[src*='_Incapsula_Resource']",
                  "#ddg-captcha")
WALL_PROBE_JS = ("() => ({title: document.title || '', text: (document.body && document.body.innerText || '')"
                 ".slice(0, 3000), dom: !!document.querySelector(" + repr(", ".join(WALL_SELECTORS)) + "), "
                 "pw: !!document.querySelector('input[type=password]')})")


def wall_of(title: str, text: str, status: int | None = None, dom: bool = False, pw: bool = False) -> str:
    """Why a loaded page is a bot wall (a challenge, a block page) rather than the site — '' when it is not."""
    t, x = str(title or "").strip().lower(), str(text or "").lower()
    if pw:
        return ""
    if dom:
        return "challenge element"
    for w in WALL_TITLES:
        if t.startswith(w):
            return f"title: {w}"
    blocked = status in (403, 429, 503) and len(x) < 1500
    for w in WALL_SOFT_TITLES:
        if t.startswith(w) and blocked:
            return f"title: {w}"
    hits = [w for w in WALL_TEXT if w in x]
    if hits and blocked:
        return f"text: {hits[0]}"
    return ""


REFUSED_TITLES = ("error page | ebay",)
REFUSED_RELOADS = 2
REFUSED_WAIT_S = 3.0
REFUSED_BUDGET_S = 20.0


def refused_of(title: str | None, status: int | None) -> bool:
    """The loaded page is the site's error page for a refused visit (REFUSED_TITLES)."""
    return status == 403 and str(title or "").strip().lower().startswith(REFUSED_TITLES)


def signin_host(url: str | None) -> bool:
    """A site's own sign-in host (signin.ebay.com)."""
    return (urlparse(str(url or "")).hostname or "").startswith("signin.")


def _link() -> Any:
    """browser_link (the member's own computer), imported when first needed (it imports this module)."""
    from . import browser_link
    return browser_link


_LINK_STEP = re.compile(r"offer the member's own computer (?:first )?\(free\): `hcb browser link --site SITE --reason "
                        r"\"…\"`; else ")


def wall_note(key: str, bid: str | None = None, **kw: Any) -> str:
    text = WORDS[key].format(**kw)
    try:
        if bid != BOT_BID and _link().offered():
            return text
    except Exception:
        pass
    return _LINK_STEP.sub("", text)


GONE_WHYS = ("off", "not_entitled", "no_psl")


def link_why(bid: str | None) -> str:
    if str(bid or "") == BOT_BID:
        return "off"
    try:
        bl = _link()
        why = bl.why_not(str(bid or ""))
        if why == "offline" and not (bl.device_for(str(bid or "")) or {}).get("presence_known", True):
            return ""
        return why
    except Exception as e:
        print(f"[cloud-browser] Browser Link not asked: {type(e).__name__}", flush=True)
        return "off"


def _link_allowed(bid: str | None, url: str | None) -> bool | None:
    try:
        return _link().site_allowed(str(bid or ""), url or "") if url else None
    except Exception:
        return None


def member_first(bid: str | None, url: str | None = None) -> bool:
    if link_why(bid):
        return False
    if (_registration(bid) or {}).get("place", MEMBER) != MEMBER:
        return False
    try:
        if not _link().setting("browser_link_first"):
            return False
    except Exception:
        return False
    return _link_allowed(bid, url) is not False


def _held(url: str | None) -> bool:
    try:
        from . import site_limits
        return bool(url) and any(site_limits.active(url, r) for r in SITE_RUNGS)
    except Exception:
        return False


def fallback_rung(row: dict | None, url: str | None = None) -> str:
    prev = (row or {}).get("prev_rung")
    prev = prev if prev in RUNGS else "local"
    if (row or {}).get("by") == "wall" and not _held(url):
        return "residential"
    return prev


def member_place(bid: str | None, url: str | None = None, choice: str | None = None,
                 row: dict | None | bool = False) -> tuple[str, str]:
    if str(bid or "") == BOT_BID:
        return "", ""
    choice = choice or chosen(bid)
    if choice == "local" or (_registration(bid) or {}).get("place", MEMBER) != MEMBER:
        return "", ""
    if row is False:
        row = site_row(url) if url else None
    on_member = bool(row and row["rung"] == MEMBER)
    if not on_member and choice != MEMBER:
        return "", ""
    why = link_why(bid)
    if not why and on_member and not row.get("only") and _link_allowed(bid, url) is False:
        why = "denied"
    if not why:
        return MEMBER, ""
    if on_member and row.get("only"):
        return MEMBER, why
    if why in GONE_WHYS or why == "no_relay" and not _link_paired(bid):
        return ("fallback", why) if on_member else ("", "")
    if choice == MEMBER or why == "paused" or _held(url):
        return MEMBER, why
    try:
        wait = why != "denied" and _link().setting("browser_link_offline") == "wait"
    except Exception:
        wait = False
    return (MEMBER, why) if wait else ("fallback", why)


def member_site_waits(bid: str | None, url: str | None, row: dict | None | bool = False) -> str:
    if row is False:
        row = site_row(url) if url else None
    if not (row and row["rung"] == MEMBER):
        return ""
    place, why = member_place(bid, url, row=row)
    if place == MEMBER:
        return why or "offline"
    if why == "offline" and row.get("by") != "wall" and _link_allowed(bid, url) is not False:
        return why
    return ""


def rung_up(rung: str, bid: str | None, url: str | None = None, status: int | None = None) -> tuple[str, str]:
    choice = chosen(bid)
    if choice == "local":
        return "", "cap_local"
    if str(bid or "") == BOT_BID:
        return "", "cap_bot"
    mode = setting("proxy")
    member_ok = status != 429 and member_first(bid, url)
    if rung != MEMBER and not member_ok and url and member_site_waits(bid, url):
        return "", "cap_member"
    if rung == MEMBER:
        row = site_row(url) if url else None
        if choice == MEMBER or (row and row.get("only")):
            return "", "cap_member"
        return ("", "cap_off") if mode == "off" else ("residential", "")
    if rung == "residential":
        row = site_row(url) if url else None
        if member_ok and not (row and row.get("member_wall_at")):
            return MEMBER, ""
        return "", ""
    nxt = {"local": "cloud", "cloud": "residential"}.get(rung, "")
    if nxt == "cloud" and mode not in ("auto", "off"):
        nxt = "residential"
    if nxt == "residential" and member_ok:
        return MEMBER, ""
    if nxt == "residential" and mode == "off":
        return "", "cap_off"
    return nxt, ""


def proxy_for(rung: str) -> str:
    """The cloud browser's proxy on a rung: '' = none (Browser Use's own egress), else the residential IP's country."""
    mode = setting("proxy")
    if rung == "local" or mode == "off":
        return ""
    if mode != "auto":
        return mode
    return setting("country") if rung == "residential" else ""


def _cloud_off() -> bool:
    return (os.environ.get("HCB_CLOUD_BROWSER") or "").lower() in ("off", "0", "false", "no")


def rung_for(bid: str | None, url: str | None = None, wait: bool = False) -> tuple[str, str]:
    choice = chosen(bid)
    row = site_row(url) if url else None
    place, why = member_place(bid, url, choice, row)
    if place == MEMBER:
        return MEMBER, why
    if _cloud_off():
        return "local", "off"
    if choice == "local":
        return "local", "chosen"
    if str(bid or "") == BOT_BID:
        need = "cloud"
    else:
        need = row["rung"] if row and row["rung"] in RUNGS else "local"
        if place == "fallback":
            need = fallback_rung(row, url)
    if choice == "cloud" and need == "local":
        need = "cloud"
    if need == "cloud" and setting("proxy") not in ("auto", "off"):
        need = "residential"
    if need == "residential" and setting("proxy") == "off":
        need = "cloud"
    if need == "local":
        return "local", ("auto" if choice in ("auto", MEMBER) else "")
    if _go_local.get(str(bid), 0) > time.time() and not row:
        return "local", "queue"
    if not provider(wait):
        return "local", "no_key"
    c = cooldown(bid)
    if c:
        return "local", c["code"] or "error"
    return need, ""


def business_choice(bid: str | None) -> str:
    if not bid or bid == "_global":
        return ""
    try:
        b = db.business(bid)
    except Exception:
        b = None
    v = str(((b or {}).get("meta") or {}).get("browser_backend") or "")
    return v if v in BACKENDS else ""


BOT_BID = "bot"


def bot_choice() -> str:
    try:
        v = str(db.get_setting("bot.browser_backend", "local") or "local").strip().lower()
    except Exception:
        v = "local"
    return "cloud" if v == "cloud" else "local"


def member_choice(bid: str | None) -> str:
    if str(bid or "") == BOT_BID:
        return bot_choice()
    return business_choice(bid) or setting("backend")


def _registration(bid: str | None) -> dict | None:
    """While a registration has the business's browser: {place, captchas}, what the member picked for it in the dialog (registration_run.place_now) — else None."""
    if not bid or str(bid) == BOT_BID:
        return None
    try:
        from . import registration_run
        return registration_run.place_now(bid)
    except Exception as e:
        print(f"[cloud-browser] a registration's place was not read: {type(e).__name__}", flush=True)
        return None


def chosen(bid: str | None) -> str:
    """Where this business's browser opens now: a registration's own place while it has the browser, else the member's choice (member_choice)."""
    return (_registration(bid) or {}).get("place") or member_choice(bid)


def captchas_for(bid: str | None) -> bool:
    """Whether the cloud browser solves CAPTCHAs in this business's next session: a registration's own answer while it has the browser (that session alone: it is closed at the end), else the Settings one."""
    reg = _registration(bid)
    return bool(reg["captchas"]) if reg else setting("captchas")


def cooldown(bid: str | None = None) -> dict | None:
    """The cooldown that keeps the cloud from a browser now: the install's, else (with `bid`) that business's own."""
    now = time.time()
    with _lock:
        if _cool["until"] > now:
            return dict(_cool)
        c = _bcool.get(str(bid)) if bid else None
        if c and c["until"] > now:
            return dict(c)
    return None


def cool(code: str, seconds: float | None = None, bid: str | None = None) -> None:
    """No cloud browser for a while: install-wide (every new browser opens locally meanwhile) — or, for a refusal of one business's own request (BUSINESS_COOL) with its `bid`, that business's alone."""
    s = COOL_S.get(code, 300) if seconds is None else seconds
    until = time.time() + max(float(s), 1.0)
    with _lock:
        if bid and code in BUSINESS_COOL:
            c = _bcool.get(str(bid)) or {"until": 0.0}
            _bcool[str(bid)] = {"until": max(c["until"], until), "code": code}
            return
        _cool.update(until=max(_cool["until"], until), code=code)


def backend_for(bid: str | None, wait: bool = False, url: str | None = None) -> tuple[str, str]:
    rung, why = rung_for(bid, url, wait)
    if rung == MEMBER:
        return MEMBER, why
    return ("cloud", "") if rung != "local" else ("local", why)



SECRET_MIN = 6


def secret_values() -> list[str]:
    with _lock:
        caps = {u for us in _urls.values() for u in us}
    keys = {key()}
    for path in (KEY_FILE, WORKSPACE_KEY_FILE):
        keys.add(config.read_secret_file(path))
    return sorted({v for v in (*caps, *keys, *link_secrets()) if v and len(v) >= SECRET_MIN}, key=len, reverse=True)


def link_secrets() -> list[str]:
    """Browser Link's secrets (browser_link.secret_values) — none while that module was never loaded (no session, no pairing: nothing to mask)."""
    import sys
    m = sys.modules.get(f"{__package__}.browser_link")
    if m is None:
        return []
    try:
        return [v for v in m.secret_values() if v and len(v) >= SECRET_MIN]
    except Exception:
        return []


def key_changed() -> None:
    """The key was written or removed some other way than set_key (vault.put/delete of VAULT_NAME): read it again."""
    _kcache["at"] = 0.0


def redact(text: Any, *secrets: str | None, limit: int | None = 300) -> str:
    s = "" if text is None else str(text)
    for v in link_secrets():
        s = s.replace(v, "[browser link]")
    for v in (*secrets, *secret_values()):
        if v and len(v) >= SECRET_MIN:
            s = s.replace(v, "[cloud browser]")
    s = re.sub(r"[0-9a-f-]{36}\.cdp\.browser-use\.com", "[cloud browser]", s)
    s = re.sub(r"(wss?|https?)://live\.browser-use\.com\S*", "[cloud browser]", s)
    return s if limit is None else s[:limit]


def _detail(r: httpx.Response) -> Any:
    try:
        return r.json().get("detail")
    except Exception:
        return None


def _classify(r: httpx.Response) -> tuple[str, float | None]:
    """A refused request → (cooldown code, seconds or None for the default)."""
    s = r.status_code
    if s in (401, 403):
        d = _detail(r)
        if s == 403 and isinstance(d, str) and re.search(r"timeout|extension", d, re.I):
            return "request", None
        return "auth", None
    if s == 402:
        return "credits", None
    if s == 429:
        try:
            body = r.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and (body.get("error") == "rate_limited" or "limit_rps" in body):
            try:
                ra = float(r.headers.get("Retry-After") or body.get("retry_after_seconds") or 30)
            except (TypeError, ValueError):
                ra = 30.0
            return "rate", min(max(ra, 5.0), 600.0)
        return "concurrency", None
    if s in (404, 422):
        return "request", None
    return "error", None


def _iso(ts: Any) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _money(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _install() -> str:
    from .markets import install_id
    try:
        return install_id()
    except OSError:
        return "unknown"


def _labels(bid: str) -> dict:
    return {"hcb_app": "business-builder", "hcb_install": _install(), "hcb_business": str(bid)[:200]}


def _profile_file(bid: str) -> pathlib.Path:
    return config.HOME / "browser" / bid / "cloud-profile.json"


PROFILE_NOT_REFUSED = (401, 404, 408, 425, 429)


def profile_id(bid: str, create: bool = True) -> str | None:
    return _profile(bid, create)[0]


def _profile(bid: str, create: bool = True) -> tuple[str | None, bool]:
    f = _profile_file(bid)
    try:
        pid = (json.loads(f.read_text()) or {}).get("id")
        if pid:
            return str(pid), False
    except (OSError, ValueError, AttributeError):
        pass
    if not create:
        return None, False
    try:
        r = httpx.post(f"{BROWSER_USE_URL}/profiles", headers=_headers(), timeout=CREATE_TIMEOUT_S,
                       json={"name": f"hcb {bid}"[:100], "userId": f"{_install()}:{bid}"[:255]})
    except httpx.HTTPError as e:
        print(f"[cloud-browser] profile not created for {bid}: {type(e).__name__}", flush=True)
        return None, False
    if r.status_code not in (200, 201):
        print(f"[cloud-browser] profile not created for {bid}: HTTP {r.status_code}", flush=True)
        return None, 400 <= r.status_code < 500 and r.status_code not in PROFILE_NOT_REFUSED
    try:
        pid = str((r.json() or {}).get("id") or "")
    except (ValueError, AttributeError):
        pid = ""
    if not pid:
        return None, False
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps({"id": pid, "created_at": time.time()}))
    os.replace(tmp, f)
    return pid, False


def forget(bid: str) -> None:
    """A deleted business: its cloud browsers still recorded as running are stopped and its profile deleted, in the background (the profile's id is read now — the business's folder goes next)."""
    with _lock:
        _profiles.pop(str(bid), None)
    _drop_notes([f"no_profile:{bid}"])
    pid = profile_id(bid, create=False)
    rows = db.q("SELECT id, via FROM cloud_browser_sessions WHERE business_id=? AND status='active'", (bid,))
    hub_used = bool(db.q1("SELECT 1 FROM cloud_browser_sessions WHERE business_id=? AND via='hub' LIMIT 1", (bid,)))
    if not pid and not rows and not hub_used:
        return

    def run() -> None:
        for r in rows:
            stop(r["id"], "deleted", via=r.get("via"))
        if pid and key():
            try:
                httpx.delete(f"{BROWSER_USE_URL}/profiles/{pid}", headers=_headers(), timeout=STOP_TIMEOUT_S)
            except httpx.HTTPError as e:
                print(f"[cloud-browser] profile of {bid} not deleted: {type(e).__name__}", flush=True)
        k = _p34_key() if hub_used else ""
        if k:
            try:
                httpx.delete(f"{config.HUB_URL}/v1/browser/profiles", headers=_hub_headers(k, bid),
                             params={"install": _install(), "business": str(bid)[:64]}, timeout=HUB_TIMEOUT_S)
            except httpx.HTTPError as e:
                print(f"[cloud-browser] hub profile of {bid} not deleted: {type(e).__name__}", flush=True)

    t = threading.Thread(target=run, daemon=True, name="cloud-browser-forget")
    with _lock:
        _stops[:] = [x for x in _stops if x.is_alive()]
        _stops.append(t)
    t.start()


def start(bid: str, profile: bool = True, initiator: str = "robot", rung: str = "cloud",
          cls: str | None = None) -> dict:
    """A new cloud browser for this business: {id, cdp_url, timeout_at, proxy, captchas, started_at}."""
    prov = provider(wait=True)
    if prov == "hub" and _hub_state().get("pool"):
        return _lease_start(bid, profile, initiator, rung, cls)
    if prov == "hub":
        return _hub_start(bid, profile, initiator, rung)
    if not prov:
        raise CloudUnavailable("no_key")
    proxy = proxy_for(rung)
    minutes = setting("minutes")
    captchas = captchas_for(bid)
    body: dict[str, Any] = {
        "timeout": minutes,
        "proxyCountryCode": proxy or None,
        "browserScreenWidth": SCREEN["width"], "browserScreenHeight": SCREEN["height"],
        "allowResizing": True,
        "solveCaptchas": captchas,
        "enableRecording": False,
        "metadata": _labels(bid),
    }
    pid, refused = _profile(bid) if profile else (None, False)
    if pid:
        body["profileId"] = pid
    r = None
    for attempt in (1, 2):
        try:
            r = httpx.post(f"{BROWSER_USE_URL}/browsers", headers=_headers(), json=body, timeout=CREATE_TIMEOUT_S)
        except httpx.HTTPError as e:
            cool("error")
            raise CloudUnavailable("error", type(e).__name__) from None
        if r.status_code == 404 and "profileId" in body and attempt == 1:
            _profile_file(bid).unlink(missing_ok=True)
            pid, refused = _profile(bid)
            if pid:
                body["profileId"] = pid
            else:
                body.pop("profileId", None)
            continue
        break
    if r.status_code not in (200, 201):
        code, secs = _classify(r)
        cool(code, secs, bid)
        raise CloudUnavailable(code, f"HTTP {r.status_code}")
    s = r.json() or {}
    sid, cdp = str(s.get("id") or ""), s.get("cdpUrl")
    if not sid or not cdp:
        if sid:
            stop(sid, "failed_connect")
        cool("error")
        raise CloudUnavailable("error", "no CDP address")
    return {**_started(bid, sid, str(cdp), s, proxy, captchas, minutes, "own", key(), asked=bool(profile),
                       got=(True if pid else False if refused else None) if profile else None), "rung": rung}


HUB_CREATE_TIMEOUT = httpx.Timeout(connect=10, read=60, write=10, pool=10)


def _hub_start(bid: str, profile: bool, initiator: str = "robot", rung: str = "cloud") -> dict:
    k = _p34_key()
    if not k:
        raise CloudUnavailable("no_key")
    proxy, minutes, captchas = proxy_for(rung), setting("minutes"), captchas_for(bid)
    body = {"business": str(bid)[:64], "install": _install(), "minutes": minutes, "proxy": proxy or "off",
            "captchas": captchas, "profile": bool(profile), "screen": dict(SCREEN)}
    try:
        r = httpx.post(f"{config.HUB_URL}/v1/browser/sessions", headers=_hub_headers(k, bid, initiator), json=body,
                       timeout=HUB_CREATE_TIMEOUT)
    except httpx.HTTPError as e:
        cool("hub_unavailable")
        if isinstance(e, httpx.TimeoutException):
            with _lock:
                _sweep["at"] = min(_sweep["at"], time.time() - SWEEP_EVERY_S + 90)
        raise CloudUnavailable("hub_unavailable", type(e).__name__) from None
    if r.status_code not in (200, 201):
        code, secs = _classify_hub(r)
        cool(code, secs, bid)
        raise CloudUnavailable(code, f"HTTP {r.status_code}")
    try:
        s = r.json() or {}
    except ValueError:
        s = {}
    s = s if isinstance(s, dict) else {}
    sid, cdp = str(s.get("id") or ""), s.get("cdpUrl")
    if not sid or not cdp:
        if sid:
            with _lock:
                _hkeys[sid] = k
            stop(sid, "failed_connect", via="hub")
        cool("hub_unavailable")
        raise CloudUnavailable("hub_unavailable", "no CDP address")
    with _lock:
        _hkeys[sid] = k
    out = {**_started(bid, sid, str(cdp), s, proxy, captchas, minutes, "hub", HUB_MARK, asked=bool(profile),
                      got=_profile_got(s)), "rung": rung}
    st = _hub_state()
    note_once("hub_first", WORDS["hub_first"].format(country=setting("country").upper(),
                                                     margin=f"{st['margin']:g}" if st.get("margin") else "HyperC's"),
              every=None)
    return out


def _profile_got(s: dict) -> bool | None:
    v = s.get("profile") if isinstance(s, dict) else None
    return v if isinstance(v, bool) else None


def _profile_seen(bid: str, sid: str, asked: bool, got: bool | None, own: bool) -> None:
    from . import browser
    if not bid or bid in (browser.BOT_BID, "_global"):
        return
    with _lock:
        _profiles[str(bid)] = {"sid": sid, "asked": bool(asked), "got": got, "own": bool(own), "at": time.time()}
    if not asked or got is not False:
        return
    text = WORDS["no_profile_own" if own else "no_profile"]
    try:
        name = (db.business(bid) or {}).get("name") or bid
        if note_once(f"no_profile:{bid}", WORDS["no_profile_bell"].format(biz=name, words=text), every=86400,
                     business_id=bid):
            from . import vault
            events.emit("supervisor", vault.redact("browser: " + text), business_id=bid)
    except Exception as e:
        print(f"[cloud-browser] no-profile notice not given for {bid}: {type(e).__name__}", flush=True)


def profile_view(bid: str | None, open_kind: dict | None = None) -> dict:
    with _lock:
        p = dict(_profiles.get(str(bid or "")) or {})
    if not p or not p.get("asked") or p.get("got") is not False:
        return {}
    if open_kind and open_kind.get("kind") != "cloud":
        return {}
    return {"profile": False, "no_profile_short": WORDS["no_profile_short"],
            "no_profile": WORDS["no_profile_own" if p.get("own") else "no_profile"]}


def _started(bid: str, sid: str, cdp: str, s: dict, proxy: str, captchas: bool, minutes: int, via: str,
             stop_with: str, *, asked: bool | None = None, got: bool | None = None) -> dict:
    now = time.time()
    timeout_at = _iso(s.get("timeoutAt")) or _money(s.get("timeoutAt")) or now + minutes * 60
    caps = {str(u) for u in (cdp, s.get("liveUrl")) if u}
    caps |= {h for h in (urlparse(u).hostname for u in caps) if h and len(h.split(".")[0]) >= 20}
    with _lock:
        _live[sid] = now
        _urls[sid] = caps
        _skeys[sid] = stop_with
    try:
        db.insert("cloud_browser_sessions", {"id": sid, "business_id": bid, "started_at": now,
                                             "timeout_at": timeout_at, "status": "active", "proxy": proxy,
                                             "via": via})
    except Exception as e:
        print(f"[cloud-browser] session not recorded: {e}", flush=True)
    if asked is not None:
        _profile_seen(bid, sid, asked, got, via == "own")
    return {"id": sid, "cdp_url": cdp, "timeout_at": timeout_at, "proxy": proxy, "captchas": captchas,
            "started_at": now, "via": via}


VERIFY_MINUTES = 5
VERIFY_SUFFIX = ".verify"
_verifies: set[str] = set()


def verify_business(bid: str) -> str:
    return f"{str(bid)[:64 - len(VERIFY_SUFFIX)]}{VERIFY_SUFFIX}"


def verify_session(bid: str, rung: str = "cloud", initiator: str = "member") -> dict:
    if _cloud_off():
        raise CloudUnavailable("off")
    prov = provider(wait=True)
    if not prov:
        raise CloudUnavailable("no_key")
    vb = verify_business(bid)
    proxy, captchas, minutes = proxy_for(rung), setting("captchas"), VERIFY_MINUTES
    if prov == "hub":
        k = _p34_key()
        if not k:
            raise CloudUnavailable("no_key")
        body = {"business": vb, "install": _install(), "minutes": minutes, "proxy": proxy or "off",
                "captchas": captchas, "profile": False, "screen": dict(SCREEN)}
        try:
            r = httpx.post(f"{config.HUB_URL}/v1/browser/sessions", headers=_hub_headers(k, bid, initiator),
                           json=body, timeout=HUB_CREATE_TIMEOUT)
        except httpx.HTTPError as e:
            raise CloudUnavailable("hub_unavailable", type(e).__name__) from None
        if r.status_code not in (200, 201):
            raise CloudUnavailable(_classify_hub(r)[0], f"HTTP {r.status_code}")
        try:
            s = r.json() or {}
        except ValueError:
            s = {}
        s = s if isinstance(s, dict) else {}
        sid, cdp = str(s.get("id") or ""), s.get("cdpUrl")
        if sid:
            with _lock:
                _hkeys[sid] = k
        via, stop_with = "hub", HUB_MARK
    else:
        body = {"timeout": minutes, "proxyCountryCode": proxy or None,
                "browserScreenWidth": SCREEN["width"], "browserScreenHeight": SCREEN["height"], "allowResizing": True,
                "solveCaptchas": captchas, "enableRecording": False, "metadata": _labels(vb)}
        try:
            r = httpx.post(f"{BROWSER_USE_URL}/browsers", headers=_headers(), json=body, timeout=CREATE_TIMEOUT_S)
        except httpx.HTTPError as e:
            raise CloudUnavailable("error", type(e).__name__) from None
        if r.status_code not in (200, 201):
            raise CloudUnavailable(_classify(r)[0], f"HTTP {r.status_code}")
        try:
            s = r.json() or {}
        except ValueError:
            s = {}
        s = s if isinstance(s, dict) else {}
        sid, cdp = str(s.get("id") or ""), s.get("cdpUrl")
        via, stop_with = "own", key()
    if not sid or not cdp:
        if sid:
            stop(sid, "failed_connect", via=via)
        raise CloudUnavailable("hub_unavailable" if via == "hub" else "error", "no CDP address")
    out = {**_started(bid, sid, str(cdp), s, proxy, captchas, minutes, via, stop_with), "rung": rung}
    with _lock:
        _verifies.add(sid)
    return out


def verify_stop(sid: str | None, why: str = "verify", wait: bool = False) -> None:
    """Stop a verify's session once (the runner's close and the worker's probe close both ask: the second does nothing)."""
    if not sid:
        return
    with _lock:
        if sid not in _verifies:
            return
        _verifies.discard(sid)
    if wait:
        stop(sid, why)
    else:
        stop_async(sid, why)


def _record_stop(sid: str, why: str, s: dict | None, via: str | None = None) -> None:
    if s is None and (db.q1("SELECT status FROM cloud_browser_sessions WHERE id=?", (sid,)) or {}).get(
            "status") == "stopped":
        return
    s = s or {}
    fields = {"status": "stopped", "stopped_at": _iso(s.get("finishedAt")) or _money(s.get("finishedAt")) or
              time.time(), "stop_reason": why, "browser_cost": _money(s.get("browserCost")),
              "proxy_mb": _money(s.get("proxyUsedMb")), "proxy_cost": _money(s.get("proxyCost"))}
    if "charge" in s:
        fields["charge"] = _money(s.get("charge"))
    try:
        if db.q1("SELECT id FROM cloud_browser_sessions WHERE id=?", (sid,)):
            db.update("cloud_browser_sessions", "id", sid, fields)
        else:
            db.insert("cloud_browser_sessions", {"id": sid, "business_id": (s.get("metadata") or {}).get(
                "hcb_business"), "started_at": _iso(s.get("startedAt")) or time.time(),
                "timeout_at": _iso(s.get("timeoutAt")), "proxy": "", "via": via, **fields})
    except Exception as e:
        print(f"[cloud-browser] stop not recorded: {e}", flush=True)


def _via_of(sid: str) -> str | None:
    try:
        return (db.q1("SELECT via FROM cloud_browser_sessions WHERE id=?", (sid,)) or {}).get("via")
    except Exception:
        return None


def stop(sid: str, why: str, via: str | None = None) -> bool:
    """Stop a cloud browser (its unused minutes are refunded) and record its cost."""
    if not sid:
        return True
    with _lock:
        k = _skeys.get(sid)
        _live.pop(sid, None)
    if not k:
        k = HUB_MARK if (via or _via_of(sid)) == "hub" else key()
    if k == HUB_MARK:
        return _hub_stop(sid, why)
    if not k:
        return False
    try:
        r = httpx.patch(f"{BROWSER_USE_URL}/browsers/{sid}", headers=_headers(k), json={"action": "stop"},
                        timeout=STOP_TIMEOUT_S)
    except httpx.HTTPError as e:
        print(f"[cloud-browser] stop failed ({type(e).__name__}): the sweep retries", flush=True)
        with _lock:
            _retry[sid] = why
        return False
    if r.status_code == 404:
        _record_stop(sid, why, None)
    elif r.status_code in (200, 201):
        try:
            body = r.json()
        except ValueError:
            body = None
        _record_stop(sid, why, body if isinstance(body, dict) else None)
    else:
        print(f"[cloud-browser] stop refused (HTTP {r.status_code}): the sweep retries", flush=True)
        with _lock:
            _retry[sid] = why
        return False
    with _lock:
        _live.pop(sid, None)
        _urls.pop(sid, None)
        _skeys.pop(sid, None)
        _retry.pop(sid, None)
    return True


def _hub_stop(sid: str, why: str) -> bool:
    """`stop` of a cloud browser HyperC's hub started: DELETE …/sessions/<id> — its answer has the cost and the charge (None while Browser Use has not reported it: the hub charges it later)."""
    with _lock:
        k = _hkeys.get(sid) or _p34_key()
        lid = _sid_lease.get(sid)
    r = None
    if k:
        try:
            r = httpx.delete(f"{config.HUB_URL}/v1/browser/leases/{lid}" if lid else
                             f"{config.HUB_URL}/v1/browser/sessions/{sid}", headers=_hub_headers(k),
                             params={"reason": why}, timeout=HUB_TIMEOUT_S)
        except httpx.HTTPError as e:
            print(f"[cloud-browser] stop through HyperC failed ({type(e).__name__}): the sweep retries", flush=True)
    gone = r is not None and r.status_code == 404 and _hub_code(r) == "not_found"
    if lid and r is not None and r.status_code == 404 and not gone:
        with _lock:
            _sid_lease.pop(sid, None)
        return _hub_stop(sid, why)
    if r is None or not (r.status_code == 200 or gone):
        if r is not None:
            print(f"[cloud-browser] stop through HyperC refused (HTTP {r.status_code}): the sweep retries", flush=True)
            if r.status_code == 404:
                hub_changed()
        with _lock:
            _retry[sid] = why
        return False
    if gone:
        _record_stop(sid, why, None, "hub")
    else:
        try:
            body = r.json()
        except ValueError:
            body = None
        _record_stop(sid, why, _hub_costs(body), "hub")
    _lease_released(sid)
    with _lock:
        _live.pop(sid, None)
        _urls.pop(sid, None)
        _skeys.pop(sid, None)
        _hkeys.pop(sid, None)
        _retry.pop(sid, None)
    return True


def _hub_code(r: httpx.Response) -> str:
    try:
        e = (r.json() or {}).get("error")
        return str(e.get("code") or "") if isinstance(e, dict) else ""
    except (ValueError, AttributeError):
        return ""


def stop_live(why: str, timeout: float) -> None:
    """Every cloud browser this process started and has not stopped, stopped from the calling thread (in parallel, at most `timeout` s): the app stops while the browser worker is busy (browser.shutdown)."""
    with _lock:
        sids = list(_live)
    for sid in sids:
        stop_async(sid, why)
    wait_stops(timeout)


def stop_async(sid: str, why: str) -> threading.Thread | None:
    """`stop` off the browser worker's thread (it never waits on Browser Use); `wait_stops` joins them."""
    if not sid:
        return None
    t = threading.Thread(target=stop, args=(sid, why), daemon=True, name="cloud-browser-stop")
    with _lock:
        _stops[:] = [x for x in _stops if x.is_alive()]
        _stops.append(t)
    t.start()
    return t


def wait_stops(timeout: float) -> None:
    """The app stops: the stops in flight get up to `timeout` seconds (the rest are the next start's sweep's)."""
    end = time.time() + max(timeout, 0)
    with _lock:
        ts = list(_stops)
    for t in ts:
        t.join(max(end - time.time(), 0))


def _list_active() -> list[dict] | None:
    """This install's active cloud browsers at Browser Use (None: unknown — no key, an error)."""
    if not key():
        return None
    out: list[dict] = []
    page = 1
    while page <= 20:
        try:
            r = httpx.get(f"{BROWSER_USE_URL}/browsers", headers=_headers(), timeout=STOP_TIMEOUT_S,
                          params=[("filterBy", "active"), ("metadata", f"hcb_install={_install()}"),
                                  ("pageSize", "100"), ("pageNumber", str(page))])
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None
        body = r.json() or {}
        items = [i for i in (body.get("items") or []) if isinstance(i, dict)]
        out.extend(i for i in items if str(i.get("status") or "active") == "active"
                   and (i.get("metadata") or {}).get("hcb_install") == _install())
        if page * int(body.get("pageSize") or 100) >= int(body.get("totalItems") or 0) or not items:
            break
        page += 1
    return out


def running_rows(bid: str | None, now: float | None = None) -> list[dict]:
    """The ledger's cloud browsers still recorded as running within their time limit — {id, business_id, started_at} — of one business, or of every one (archive: an archived business's leftovers)."""
    now = time.time() if now is None else now
    where = "status='active' AND (timeout_at > ? OR (timeout_at IS NULL AND started_at > ?))"
    args: tuple = (now, now - SESSION_MINUTES[1] * 60)
    if bid:
        where += " AND business_id=?"
        args += (bid,)
    return db.q(f"SELECT id, business_id, started_at FROM cloud_browser_sessions WHERE {where} ORDER BY started_at",
                args)


def _listings() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if key():
        own = _list_active()
        if own is not None:
            out["own"] = own
    if _p34_key() and (_hub_state(wait=True).get("ready") or db.q1(
            "SELECT 1 FROM cloud_browser_sessions WHERE via='hub' AND status='active' LIMIT 1")):
        hub = _list_hub("active")
        if hub is not None:
            young = time.time() - HUB_ORPHAN_GRACE_S
            out["hub"] = [i for i in hub if str(i.get("status") or "active") == "active"
                          and (_money(i.get("startedAt")) or 0) < young]
    return out


def sweep(open_ids: set[str], since: float | None = None) -> dict:
    """Stop this install's cloud browsers that no open context holds (a crash or a restart left them running, billed and holding a slot), and close the ledger rows of those Browser Use no longer runs."""
    with _lock:
        retry = dict(_retry)
    for sid, why in retry.items():
        stop(sid, why)
    lists = _listings()
    if not lists:
        return {"ok": False, "stopped": 0}
    with _lock:
        held = set(open_ids) | {sid for sid, at in _live.items() if since is None or at >= since}
        held |= set(_verifies)
    stopped = 0
    for via, active in lists.items():
        ids = set()
        for s in active:
            sid = str(s.get("id") or "")
            ids.add(sid)
            if sid and sid not in held:
                if stop(sid, "orphan", via=via):
                    stopped += 1
        ended: dict[str, dict] | None = None
        for row in db.q("SELECT id FROM cloud_browser_sessions WHERE status='active' AND COALESCE(via, 'own')=?",
                        (via,)):
            if row["id"] in ids or row["id"] in held:
                continue
            if via == "hub":
                if ended is None:
                    ended = {str(i["id"]): i for i in (_list_hub("all") or [])}
                h = ended.get(row["id"])
                if h and str(h.get("status") or "") == "active":
                    continue
                _record_stop(row["id"], str((h or {}).get("stopReason") or "timeout") if h else "gone",
                             _hub_costs(h) if h else None, "hub")
                continue
            try:
                g = httpx.get(f"{BROWSER_USE_URL}/browsers/{row['id']}", headers=_headers(), timeout=STOP_TIMEOUT_S)
                body = g.json() if g.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                continue
            _record_stop(row["id"], "timeout" if body else "gone", body if isinstance(body, dict) else None)
        if via == "hub":
            _hub_charges()
    return {"ok": True, "stopped": stopped}


def _hub_charges() -> None:
    """The charges the hub made after its stop answered (Browser Use reported the cost later): onto the ledger."""
    rows = db.q("SELECT id FROM cloud_browser_sessions WHERE via='hub' AND status='stopped' AND charge IS NULL AND "
                "stopped_at > ?", (time.time() - 7 * 86400,))
    if not rows:
        return
    got = {str(i["id"]): i for i in (_list_hub("all") or [])}
    for row in rows:
        h = got.get(row["id"])
        if h and _money(h.get("chargeUsd")) is not None:
            try:
                db.update("cloud_browser_sessions", "id", row["id"], {"charge": _money(h.get("chargeUsd"))})
            except Exception as e:
                print(f"[cloud-browser] charge not recorded: {e}", flush=True)


def sweep_async(open_ids: set[str], force: bool = False) -> None:
    """`sweep` in the background, at most every SWEEP_EVERY_S (force: now — the worker's start)."""
    with _lock:
        pending = bool(_retry)
    off = (os.environ.get("HCB_CLOUD_BROWSER") or "").lower() in ("off", "0", "false", "no")
    if not (key() or _p34_key()) or (off and not pending and not db.q1(
            "SELECT 1 FROM cloud_browser_sessions WHERE status='active' LIMIT 1")):
        return
    with _lock:
        if _sweep["running"] or (not force and time.time() - _sweep["at"] < SWEEP_EVERY_S):
            return
        _sweep.update(running=True, at=time.time())

    since = time.time() - 1 if force else None

    def run() -> None:
        try:
            sweep(open_ids, since)
        except Exception as e:
            print(f"[cloud-browser] sweep failed: {type(e).__name__}", flush=True)
        finally:
            with _lock:
                _sweep["running"] = False

    threading.Thread(target=run, daemon=True, name="cloud-browser-sweep").start()



def _when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%H:%M UTC")


def why_words(code: str) -> str:
    return WORDS.get(f"why_{code}", WORDS["why_error"])


def fallback_line(code: str, until: float | None) -> str:
    return WORDS["fallback"].format(why=why_words(code), until=_when(until) if until else "it is back")


def costs(days: float = 7.0) -> dict:
    """The week's cloud browsers: on this install's key (Browser Use's costs, which its account pays) and through HyperC's hub (`hub_sessions`, `hub_charged`: the credits the hub charged the wallet)."""
    since = time.time() - days * 86400
    r = db.q1("SELECT COUNT(*) AS n, COALESCE(SUM(browser_cost),0) AS b, COALESCE(SUM(proxy_cost),0) AS p, "
              "COALESCE(SUM(proxy_mb),0) AS mb FROM cloud_browser_sessions WHERE started_at>=? AND "
              "COALESCE(via, 'own')!='hub'", (since,)) or {}
    h = db.q1("SELECT COUNT(*) AS n, COALESCE(SUM(charge),0) AS c FROM cloud_browser_sessions WHERE started_at>=? "
              "AND via='hub'", (since,)) or {}
    b, p = float(r.get("b") or 0), float(r.get("p") or 0)
    return {"sessions": int(r.get("n") or 0), "browser_usd": round(b, 4), "proxy_usd": round(p, 4),
            "proxy_mb": round(float(r.get("mb") or 0), 1), "usd": round(b + p, 4),
            "hub_sessions": int(h.get("n") or 0), "hub_charged": round(float(h.get("c") or 0), 6)}


def _week_words(cs: dict) -> str:
    own = WORDS["settings_line"].format(sessions=cs["sessions"], s="" if cs["sessions"] == 1 else "s", usd=cs["usd"],
                                        browser=cs["browser_usd"], proxy=cs["proxy_usd"], mb=cs["proxy_mb"])
    n = cs.get("hub_sessions") or 0
    if not n:
        return own
    hub = WORDS["settings_line_hub"].format(sessions=n, s="" if n == 1 else "s", charged=cs.get("hub_charged") or 0)
    return f"{own} · {hub}" if cs["sessions"] else hub


def describe(kind: str, proxy: str | None = None, captchas: bool | None = None, via: str | None = None,
             device: str | None = None) -> str:
    if kind == MEMBER:
        return WORDS["member_device"].format(device=device) if device else WORDS["member"]
    if kind != "cloud":
        return WORDS["local"]
    if proxy is None:
        proxy = proxy_for("cloud")
    parts = [WORDS["cloud"], WORDS["proxy"].format(country=proxy.upper()) if proxy else WORDS["no_proxy"]]
    if setting("captchas") if captchas is None else captchas:
        parts.append(WORDS["captchas_on"])
    if (provider() if via is None else via) == "hub":
        parts.append(WORDS["via_hub"])
    return " · ".join(parts)


def view(bid: str | None = None, open_kind: dict | None = None) -> dict:
    kind, why = backend_for(bid)
    c = cooldown(bid)
    cs = costs()
    out = {
        "choice": setting("backend"), "business_choice": business_choice(bid) if bid else "",
        "proxy": setting("proxy"), "country": setting("country"), "captchas": setting("captchas"),
        "minutes": setting("minutes"),
        "proxies": list(PROXIES), "backends": list(BACKENDS), "key": key_view(),
        "next": kind, "next_why": why, "next_why_words": why_words(why) if why and why != "chosen" else "",
        "cooldown": {"code": c["code"], "until": c["until"], "words": fallback_line(c["code"], c["until"])} if c else None,
        "week": cs, "week_words": _week_words(cs), "via": provider() if kind == "cloud" else "",
    }
    if open_kind:
        out["open"] = {"kind": open_kind.get("kind"), "since": open_kind.get("since"),
                       "words": describe(open_kind.get("kind") or "local", open_kind.get("proxy"),
                                         open_kind.get("captchas"), open_kind.get("via") or "",
                                         _device_name(bid, open_kind)),
                       "why": open_kind.get("why") or ""}
        if open_kind.get("kind") == "local" and open_kind.get("why") not in (None, "", "chosen", "off", "no_key", "auto"):
            out["open"]["why_words"] = why_words(open_kind["why"])
    out["line"] = (out["open"]["words"] if open_kind else
                   (describe("cloud") if kind == "cloud" else
                    describe(MEMBER, device=_device_name(bid, None)) if kind == MEMBER else
                    WORDS["auto_line"] if why == "auto" else WORDS["local"]))
    cur_kind = (open_kind or {}).get("kind") or kind
    code = ((open_kind or {}).get("why") if open_kind else why) or ""
    if cur_kind in ("cloud", MEMBER) or code in ("", "chosen", "auto"):
        out["why_line"] = ""
    elif c and code not in ("off", "no_key"):
        out["why_line"] = out["cooldown"]["words"]
    else:
        out["why_line"] = (out.get("open") or {}).get("why_words") or out["next_why_words"]
    out["note"] = WORDS["s_privacy"] if cur_kind == "cloud" else ""
    out["starting"] = WORDS["starting"] if kind == "cloud" and not open_kind and not leases_on() else ""
    if kind == "cloud" and not open_kind and leases_on():
        out["why_line"] = out.get("why_line") or WORDS["pool_closed"]
    out["sites"] = db.q(f"SELECT site, rung, set_at, expires_at, only, by FROM browser_sites WHERE {LIVE_ROW} ORDER BY "
                        "set_at DESC LIMIT 20", (time.time(),))
    return out


def _device_name(bid: str | None, open_kind: dict | None) -> str:
    """The member's computer that runs (or will run) this business's browser, by name — '' when none is known."""
    dev = (open_kind or {}).get("device")
    if isinstance(dev, dict) and dev.get("name"):
        return str(dev["name"])
    if isinstance(dev, str) and dev:
        return dev
    try:
        return str((_link().device_for(str(bid or "")) or {}).get("name") or "")
    except Exception:
        return ""


def settings_view() -> dict:
    """Settings → Browser: every word and value the card shows (app.js lays it out) — cached state, no network."""
    v = view(None)
    kv = v["key"]
    link = _link_view()
    return {**({"link": link} if link else {}),
        "title": WORDS["s_title"], "intro": WORDS["s_intro"], "line": v["line"],
        "next_why_words": v["next_why_words"], "cooldown_words": (v["cooldown"] or {}).get("words") or "",
        "week_words": v["week_words"], "privacy": WORDS["s_privacy"],
        "backend": {"key": "browser_backend", "label": WORDS["s_backend"], "tip": WORDS["s_backend_tip"],
                    "value": v["choice"], "options": [{"value": "auto", "label": WORDS["s_opt_auto"]},
                                                      {"value": "cloud", "label": WORDS["s_opt_cloud"]},
                                                      {"value": "local", "label": WORDS["s_opt_local"]}]},
        "proxy": {"key": "cloud_browser_proxy", "label": WORDS["s_proxy"], "tip": WORDS["s_proxy_tip"],
                  "value": v["proxy"], "options": [{"value": "auto", "label": WORDS["s_proxy_auto"]}]
                  + [{"value": c, "label": c.upper()} for c in PROXIES]
                  + [{"value": "off", "label": WORDS["s_proxy_off"]}]},
        "country": {"key": "cloud_browser_country", "label": WORDS["s_country"], "tip": WORDS["s_country_tip"],
                    "value": v["country"], "options": [{"value": c, "label": c.upper()} for c in PROXIES]},
        "captchas": {"key": "cloud_browser_captchas", "label": WORDS["s_captchas"], "tip": WORDS["s_captchas_tip"],
                     "value": v["captchas"]},
        "minutes": {"key": "cloud_browser_session_minutes", "label": WORDS["s_minutes"], "tip": WORDS["s_minutes_tip"],
                    "value": v["minutes"], "min": SESSION_MINUTES[0], "max": SESSION_MINUTES[1]},
        "key": {"label": WORDS["s_key"], "tip": WORDS["s_key_tip"], "set": kv["set"], "source": kv["source"],
                "save": WORDS["s_key_save"], "save_tip": WORDS["s_key_save_tip"],
                "placeholder": WORDS["s_key_set"] if kv["set"] else WORDS["s_key_unset"],
                "hub": kv["hub"],
                "note": WORDS["s_key_own"] if kv["source"] == "settings" else
                WORDS["s_key_from_file"] if kv["source"] == "file" else
                WORDS["s_key_hub_note"].format(margin=f"{kv['margin']:g}" if kv.get("margin") else "HyperC's margin")
                if kv["hub"] else ""},
    }


def _link_view() -> dict:
    try:
        return _link().settings_view()
    except Exception as e:
        print(f"[cloud-browser] Browser Link's card not drawn: {type(e).__name__}", flush=True)
        return {}


def business_view(bid: str) -> dict:
    from . import browser
    v = browser.backend_view(bid)
    choice = _choice_words(v["choice"])
    options = [{"value": "", "label": WORDS["b_default"].format(choice=choice)},
               {"value": "auto", "label": WORDS["s_opt_auto"]},
               {"value": "cloud", "label": WORDS["s_opt_cloud"]},
               {"value": "local", "label": WORDS["s_opt_local"]}]
    if v["business_choice"] == MEMBER or _link_paired(bid):
        options.append({"value": MEMBER, "label": WORDS["s_opt_member"]})
    return {"title": WORDS["b_title"], "label": WORDS["b_label"], "tip": WORDS["b_tip"], "save_label": WORDS["b_save"],
            "value": v["business_choice"], "line": v["line"], "note": WORDS["s_privacy"],
            "why": v.get("why_line") or "",
            **profile_view(bid, browser.backend_of(bid)),
            "options": options}


def _choice_words(choice: str) -> str:
    return {"cloud": WORDS["s_opt_cloud"], "auto": WORDS["s_opt_auto"], MEMBER: WORDS["s_opt_member"]}.get(
        choice, WORDS["s_opt_local"])


def _link_on() -> bool:
    try:
        return bool(_link().enabled())
    except Exception:
        return False


def _link_paired(bid: str | None) -> bool:
    """Browser Link is on and a computer is connected to it (cached rows: no call to the relay)."""
    try:
        return _link_on() and bool(_link().device_for(str(bid or "")))
    except Exception:
        return False


def set_business_backend(bid: str, value: Any, who: dict) -> str:
    v = str(value or "").strip().lower()
    if v not in ("", *BACKENDS):
        raise HTTPException(422, WORDS["backend_unknown"])
    if who.get("agent") and v != "local":
        raise HTTPException(403, WORDS["agent_refused"].format(who=who.get("label") or "an agent"))
    if v == MEMBER:
        _link().refuse_guest(who)
        if not _link().available():
            raise HTTPException(409, _link().unavailable_words())
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "no such business")
    db.merge_meta(bid, browser_backend=v)
    eff = v or setting("backend")
    kind, why = backend_for(bid)
    note = WORDS["b_said_local_now"].format(why=why_words(why)) if eff == "cloud" and kind == "local" else ""
    said = WORDS["b_said"].format(name=b["name"], choice=_choice_words(eff), note=note)
    events.emit("supervisor", said, business_id=bid)
    from . import browser
    browser.backend_changed(bid)
    manuals_changed(bid)
    return said


def manuals_changed(bid: str | None = None) -> None:
    def go() -> None:
        from . import businesses
        for b in ([db.business(bid)] if bid else db.businesses()):
            if b:
                try:
                    businesses.refresh_agent_files(b)
                except Exception as e:
                    print(f"[cloud-browser] AGENTS.md not rewritten for {b.get('id')}: {e}", flush=True)
    threading.Thread(target=go, daemon=True, name="cloud-browser-manuals").start()


def robot_view(bid: str | None) -> dict:
    """whoami's `browser` and `hcb browser control`'s `backend`: where the business's browser runs (or will open) — never a URL, an id or the key."""
    from . import browser
    ob = browser.backend_of(bid) if bid else None
    kind, why = (ob["kind"], ob.get("why") or "") if ob else backend_for(bid)
    proxy = (ob or {}).get("proxy") if ob else proxy_for("cloud")
    link = _link_facts(bid, ob, kind)
    if kind == MEMBER:
        dev = _device_name(bid, ob)
        words = WORDS["robot_member"].format(device=dev or WORDS["member"])
        return {"backend": kind, "open": bool(ob), "why": why, "words": words, **link}
    if kind == "cloud":
        words = WORDS["robot_cloud"].format(proxy=f", a {proxy.upper()} residential IP" if proxy else "",
                                            captchas=_captcha_words())
    elif why and why not in ("off", "chosen", "no_key", "auto"):
        words = WORDS["robot_fallback"].format(why=why_words(why))
    elif why == "auto":
        words = WORDS["robot_auto"]
    else:
        words = WORDS["robot_local"]
    return {"backend": kind, "open": bool(ob), "why": why if kind == "local" else "", "words": words, **link}


def _link_facts(bid: str | None, ob: dict | None, kind: str) -> dict:
    try:
        if not _link().available():
            return {}
        rung = (ob or {}).get("rung") or (kind if kind == MEMBER else rung_for(bid)[0])
        d = _link().device_for(str(bid or ""))
    except Exception:
        return {}
    state = "none" if not d else "paused" if d["online"] and d["paused"] else "online" if d["online"] else "offline"
    return {"rung": rung, "device": _device_name(bid, ob) if (d or kind == MEMBER) else "", "computer": state}


def _captcha_words() -> str:
    return WORDS["robot_captchas_cloud" if setting("captchas") else "robot_captchas_member"]


def agents_line(b: dict | None) -> str:
    bid = (b or {}).get("id")
    off = (os.environ.get("HCB_CLOUD_BROWSER") or "").lower() in ("off", "0", "false", "no")
    if member_choice(bid) == MEMBER and _link_on():
        return "- browser: " + WORDS["agents_member"]
    if off or member_choice(bid) == "local" or not provider():
        return "- browser: " + WORDS["robot_local"]
    if member_choice(bid) == "auto":
        return "- browser: " + WORDS["agents_auto"].format(captchas=_captcha_words())
    proxy = proxy_for("cloud")
    return "- browser: " + WORDS["agents_cloud"].format(proxy=f", a {proxy.upper()} residential IP" if proxy else "",
                                                       captchas=_captcha_words())


def note_once(code: str, text: str, every: float | None = NOTIFY_EVERY_S, business_id: str | None = None) -> bool:
    st = db.get_setting("cloud_browser_noted", {}) or {}
    if not isinstance(st, dict):
        st = {}
    if st.get(code) and (every is None or time.time() - float(st.get(code) or 0) < every):
        return False
    st[code] = time.time()
    db.set_setting("cloud_browser_noted", st)
    db.notify(business_id, "warn", text)
    return True


def _drop_notes(codes: list[str]) -> None:
    """note_once's marks `codes` removed from the `cloud_browser_noted` setting (a deleted business's own)."""
    try:
        st = db.get_setting("cloud_browser_noted", {}) or {}
        if isinstance(st, dict) and any(c in st for c in codes):
            db.set_setting("cloud_browser_noted", {k: v for k, v in st.items() if k not in codes})
    except Exception as e:
        print(f"[cloud-browser] bell marks not dropped: {type(e).__name__}", flush=True)


def stale_notes() -> list[str]:
    """The `no_profile:<bid>` bell marks (note_once, _profile_seen) of businesses that no longer exist."""
    st = db.get_setting("cloud_browser_noted", {}) or {}
    if not isinstance(st, dict):
        return []
    marks = [k for k in st if isinstance(k, str) and k.startswith("no_profile:")]
    if not marks:
        return []
    have = {r["id"] for r in db.q("SELECT id FROM businesses")}
    return [k for k in marks if k.split(":", 1)[1] not in have]


def review(now: float, apply: bool) -> list[dict]:
    """The state review's checks (reconcile.check_cloud_browser): [{check, problem, evidence, fix, applied}]."""
    out = []
    stale = [] if screen()["off"] else stale_notes()
    if stale:
        if apply:
            _drop_notes(stale)
        out.append({"check": "cloud_browser_stale_notes", "problem": WORDS["check_stale_notes"].format(n=len(stale)),
                    "evidence": f"{len(stale)} no_profile mark(s) of businesses that no longer exist: "
                                + ", ".join(k.split(":", 1)[1][:40] for k in stale[:5]),
                    "fix": "removed" if apply else "the next review removes them", "applied": apply})
    for f in findings():
        applied = False
        fix = "none — the browser runs locally meanwhile"
        if f["check"] == "cloud_browser_orphans" and apply:
            res = sweep(set())
            applied = bool(res.get("ok"))
            fix = "the sweep stopped them and recorded their cost" if applied else "the next sweep retries"
        elif f["check"] == "cloud_browser_no_key":
            fix = "the member adds a Browser Use key in Settings → Browser, or chooses the local browser"
        sc = screen()
        evidence = (f"choice {sc['choice']}, key {'set' if sc['key_set'] else 'not set'}, through HyperC "
                    f"{'yes' if sc['hub'] else 'no'}, cooldown "
                    f"{(sc['cooldown'] or {}).get('code') or 'none'}, {sc['orphan_rows']} row(s) running past their "
                    f"limit, {sc['week']['sessions']} session(s) in 7 days")
        out.append({"check": f["check"], "problem": f["text"], "evidence": evidence, "fix": fix, "applied": applied})
    return out


def screen() -> dict:
    """The state review's `cloud_browser` field: the facts behind its checks."""
    c = cooldown()
    late = db.q("SELECT id FROM cloud_browser_sessions WHERE status='active' AND timeout_at IS NOT NULL AND "
                "timeout_at < ?", (time.time() - 600,))
    return {"choice": setting("backend"), "key_set": bool(key()), "hub": provider() == "hub",
            "off": (os.environ.get("HCB_CLOUD_BROWSER") or "").lower() in ("off", "0", "false", "no"),
            "cooldown": {"code": c["code"], "until": c["until"]} if c else None,
            "orphan_rows": len(late), "week": costs()}


def _chose_cloud() -> bool:
    """The member chose the cloud browser themselves: Settings saved it, or a business's own choice."""
    if (db.get_setting("browser_backend", "") or "") == "cloud" and db.q1(
            "SELECT 1 FROM settings WHERE key='browser_backend'"):
        return True
    return any(((b.get("meta") or {}).get("browser_backend") == "cloud") for b in db.businesses())


def findings() -> list[dict]:
    s = screen()
    out = []
    if s["off"]:
        return out
    if s["choice"] == "cloud" and not s["key_set"] and not s["hub"] and _chose_cloud():
        out.append({"check": "cloud_browser_no_key", "level": "info", "text": WORDS["check_no_key"]})
    if s["cooldown"] and s["cooldown"]["code"] in ("auth", "credits", "request", "wallet", "hub_auth"):
        out.append({"check": "cloud_browser_unavailable", "level": "warn",
                    "text": WORDS["check_cooldown"].format(why=why_words(s["cooldown"]["code"]),
                                                           until=_when(s["cooldown"]["until"]))})
    if s["orphan_rows"]:
        n = s["orphan_rows"]
        out.append({"check": "cloud_browser_orphans", "level": "info",
                    "text": WORDS["check_orphans"].format(n=n, s="" if n == 1 else "s", its="its" if n == 1 else
                                                          "their", them="it" if n == 1 else "them")})
    return out
