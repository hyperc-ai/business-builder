"""The Chromium the robots drive with `hcb browser …` — and the member drives by hand from the Browser tab."""
from __future__ import annotations

import base64
import html
import itertools
import json
import inspect
import os
import queue
import ipaddress
import re
import secrets
import shutil
import signal
import threading
import time
import urllib.parse
import weakref
from concurrent.futures import Future
from typing import Any

from . import browser_engines, caller, cloud_browser, config, db, events, psl, site_limits

VIEWPORT = {"width": 1280, "height": 900}
VIEWPORTS = {"desktop": {"width": 1280, "height": 900}, "phone": {"width": 390, "height": 844}}
LAUNCH_ARGS = ["--no-sandbox", "--disable-dev-shm-usage"]
DESKTOP_UA_FORM = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
                   "Safari/537.36")
DESKTOP_DEVICE = "Desktop Chrome"
DESKTOP_FALLBACK_MAJOR = "153"
_seen_major: list[str] = [""]
BOT_BID = "bot"
BOT_IDLE_CLOSE = 300
BOT_HOLD_TTL_S = 5
MOBILE = {"viewport": {"width": 412, "height": 860}, "device_scale_factor": 1, "is_mobile": True, "has_touch": True}
MOBILE_DEVICE = "Pixel 7"
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 "
             "Mobile Safari/537.36")
NET_CACHE_S = 60
NET_CACHE_MAX = 512
NO_LAUNCH_CMDS = {"cast", "snap", "tabs", "persist", "close", "cu_shot"}
CU_MAX = (1280, 900)
CU_QUALITY = 60
CU_SCROLL_JS = "() => { const v = window.visualViewport; return v ? [v.pageLeft, v.pageTop] : [scrollX, scrollY]; }"
CU_SCROLL_SLACK = 2.0
VSIZE_S = 5.0
MOUSE_BUTTONS = ("left", "right", "middle")
DRAG_POINTS_MAX = 50
VIEWER_TTL = 15
HUMAN_IDLE = 600
IDLE_CLOSE = 900
LIVE_NTH = 6
LIVE_NTH_CLOUD = 1
CONNECT_TIMEOUT_MS = 30000
MEMBER_CONNECT_MS = 15000
REMOTE_KINDS = ("cloud", "member")
SIZE_TTL_S = 2.0
RUNG_RANK = {"local": 0, "cloud": 1, "residential": 2}
RETRY_SAFE = {"text", "elements", "shot", "snap", "cast", "tabs", "wait", "account_email", "pay_read", "cu_shot"}
READ_CMDS = ("shot", "text", "elements", "eval", "cu_shot")
JPEG_QUALITY = 65
SHOT_COPIES = 20
EVAL_TIMEOUT_MS = 30000
CAST_RETRY_S = 60
WAIT_MAX_S = 30
PERSIST_EVERY = 20
PERSIST_AFTER = 3
NAV_WAIT_S = 15
NAV_EVENTS = ("Page.frameStartedLoading", "Page.frameStartedNavigating", "Page.frameStoppedLoading")
NAV_PROBE_MS = 3000
SHUTDOWN_S = 5
WORKER_IDLE_S = 600
STUCK_S = 300
STUCK_KILL_GRACE_S = 30
WATCH_EVERY_S = 5
ROBOT_USE_KEEP_S = 3600
ROBOT_WHILE_HUMAN = {"control", "tabs", "handoff"}
PAYMENT_HOSTS = ["stripe.com", "stripe.network", "paypal.com", "paypalobjects.com", "braintreegateway.com",
                 "braintree-api.com", "adyen.com", "checkout.com", "klarna.com", "afterpay.com", "squareup.com",
                 "commerce.coinbase.com", "pay.coinbase.com", "authorize.net", "2checkout.com", "paddle.com",
                 "mollie.com", "worldpay.com"]
CARD_AUTOCOMPLETE = {"cc-number", "cc-exp", "cc-exp-month", "cc-exp-year", "cc-csc", "cc-name", "cc-type",
                     "cc-given-name", "cc-family-name"}
CARD_NAME_RE = re.compile(r"^(card[-_]?number|cardnumber|cc[-_]?(num|number|exp|csc|cvc)|cvc|cvv|cvc2|cvv2|csc)$",
                          re.I)
PAY_CHECK_TTL_S = 120


def _major(version: Any) -> str:
    s = str(version or "")
    m = re.search(r"Chrome/(\d+)", s) or re.match(r"(\d+)(?:\.|$)", s)
    return m.group(1) if m else ""


def desktop_ua(pw: Any = None) -> str:
    """The local desktop browser's user agent (DESKTOP_UA_FORM): the Chrome major a local launch reported, else the one Playwright's desktop descriptor names, else DESKTOP_FALLBACK_MAJOR."""
    major = _seen_major[0]
    if not major and pw is not None:
        try:
            major = _major((pw.devices.get(DESKTOP_DEVICE) or {}).get("user_agent"))
        except Exception:
            major = ""
    return DESKTOP_UA_FORM.format(major=major or DESKTOP_FALLBACK_MAJOR)


def note_launched(ctx: Any, ua: str) -> None:
    try:
        real = _major(ctx.browser.version) if ctx.browser is not None else ""
    except Exception:
        real = ""
    if not real:
        return
    if real != _major(ua):
        print(f"[browser] the local Chromium is Chrome {real} but its user agent said Chrome {_major(ua)}: the next "
              "browser names Chrome " + real, flush=True)
    _seen_major[0] = real


class HumanInControl(RuntimeError):
    """A robot command refused because the member drives the browser."""


class Temporary(RuntimeError):
    pass


class MemberConnecting(Temporary):

    def __init__(self, msg: str, retry_at: float = 0.0):
        super().__init__(msg)
        self.retry_at = float(retry_at or 0) or time.time() + MEMBER_RETRY_S


class MemberFront(Temporary):
    code = "member_front"

    def __init__(self, msg: str, retry_at: float = 0.0):
        super().__init__(msg)
        self.retry_at = float(retry_at or 0)


class SiteLimited(Temporary):

    def __init__(self, msg: str, retry_at: float = 0.0):
        super().__init__(msg)
        self.retry_at = float(retry_at or 0)


class Held(Temporary):
    pass


SITE_LIMIT_CMDS = {"open", "tab_new", "nav", "click", "mouse", "eval", "press", "key", "keys"}


_q: "queue.Queue[tuple[str, dict, Future]]" = queue.Queue()
_thread: threading.Thread | None = None
_lock = threading.Lock()

_cv = threading.Condition()
_frames: dict[str, dict] = {}
_casting: set[str] = set()
_cast_failed: dict[str, float] = {}
_forgotten: set[str] = set()
_viewers: dict[str, float] = {}
_last_use: dict[str, float] = {}
_last_cmd: dict[str, float] = {}
_busy: set[str] = set()
_doing: dict = {}
_stuck: dict[str, dict] = {}
_marks = itertools.count(1)
_run_ended: dict[str, float] = {}
RUN_END_RELEASE_S = 60
LOCAL_RELEASE_S = 180
HANDOFF_PIN_S = 600
PARKED_S = 1800
_pinned: dict[str, float] = {}
_parked: dict[str, dict] = {}
SWEEP_S = 30
_clock = threading.RLock()
_control: dict[str, dict] = {}
_robot_use: dict[str, dict[str, float]] = {}
_use_lock = threading.Lock()
_pay_mode: dict[str, dict] = {}
_site_guard: dict[str, dict] = {}
_pay_lock = threading.Lock()
_backends: dict[str, dict] = {}
_left: dict[tuple[str, str], dict] = {}
_switches: dict[str, int] = {}
_handed: dict[str, tuple[float, dict]] = {}
_handed_lock = threading.Lock()
_member_locks: dict[str, threading.Lock] = {}
_member_locks_guard = threading.Lock()
_recovering: dict[str, float] = {}
RECOVER_EVERY_S = 2.0
_tries: dict[str, dict] = {}
LINK_LOCK_WAIT_S = 10.0
MEMBER_RETRY_S = 3.0
_page_url: dict[str, str] = {}
_member_tabs: dict[str, tuple[list[str], bool]] = {}
_own: dict[str, "weakref.WeakSet"] = {}
EVAL_MARKET = ("refused: a robot never runs JavaScript of its own on {host}'s pages — the market's member-only forms "
               "(a payment, a top-up, a payout) are guarded, and a script's shared worker would send them unseen. Read "
               "the page with `hcb browser text` or `elements`, and act with `click` / `type`")
_member_handoff: dict[str, dict] = {}
_give_back_hook: list = []
_cmd_times: dict[str, list[float]] = {}
CMD_TIMES_KEEP = 500
_noted: dict[str, float] = {}
_close_log: list[tuple[str, str]] = []
BLIND_CMDS = {"mouse", "drag", "wheel", "key", "keys", "press", "type", "click", "eval"}
MANUAL_BLIND_S = 3
PAINT_CMDS = {"shot", "click", "mouse", "drag", "wheel", "press", "key", "keys", "type", "wait"}
BLANK_URLS = ("about:blank", "chrome://newtab/", "chrome://new-tab-page/")
MEMBER_TAB_S = 30
TID_TRIES = 3
NEW_TAB_MS = 10000
MEMBER_BG_TABS = True
_profiles: dict[str, dict] = {}
_stack_meta: dict[str, dict] = {}
_net_blocks: dict[str, list[str]] = {}
_net_cache: dict[str, tuple[str, float]] = {}
_net_lock = threading.Lock()
_hold = {"at": 0.0, "v": ("", "")}



def set_profile(bid: str, mobile: bool = True) -> None:
    _profiles[str(bid)] = {"mobile": bool(mobile)}


def profile_of(bid: str) -> dict:
    p = _profiles.get(str(bid))
    if p is not None:
        return dict(p)
    if bid == BOT_BID:
        try:
            v = db.get_setting("bot.browser_mobile", None)
        except Exception:
            v = None
        if isinstance(v, str):
            v = v.strip().lower() not in ("0", "false", "off", "no", "")
        return {"mobile": True if v is None else bool(v)}
    return {"mobile": False}


def bot_hold() -> str:
    now = time.time()
    if now - _hold["at"] < BOT_HOLD_TTL_S:
        kind, words = _hold["v"]
    else:
        try:
            from . import ram
            kind, words = ram.robot_start_hold()
        except Exception:
            kind, words = "", ""
        _hold.update(at=now, v=(kind or "", words or ""))
    return (words or kind or "") if kind else ""


_own_ips: dict[str, Any] = {"at": 0.0, "ips": set()}


def _own_addresses() -> set[str]:
    """This machine's own addresses (its host name's) — a public one is still the container itself."""
    import socket
    now = time.time()
    if now - _own_ips["at"] > 300:
        ips: set[str] = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None):
                ips.add(str(info[4][0]).split("%", 1)[0].lower())
        except OSError:
            pass
        _own_ips.update(at=now, ips=ips)
    return set(_own_ips["ips"])


def net_refusal(url: str | None) -> str:
    u = str(url or "").strip()
    if not re.match(r"^(?:https?|wss?)://", u, re.I):
        return ""
    host = host_of(re.sub(r"^ws", "http", u, flags=re.I))
    if not host:
        return "the address has no host"
    now = time.time()
    with _net_lock:
        hit = _net_cache.get(host)
    if hit and now - hit[1] < NET_CACHE_S:
        return hit[0]
    try:
        from . import websearch
        why = websearch.private_address(re.sub(r"^ws", "http", u, flags=re.I))
    except Exception as e:
        why = f"{host} could not be checked ({type(e).__name__})"
    if not why and host.strip("[]") in _own_addresses():
        why = f"{host} is this machine's own address"
    with _net_lock:
        if len(_net_cache) >= NET_CACHE_MAX:
            _net_cache.clear()
        _net_cache[host] = (why, now)
    return why


def _note_block(bid: str, why: str) -> None:
    lst = _net_blocks.setdefault(bid, [])
    if len(lst) < 20 and why not in lst:
        lst.append(why)


def take_net_blocks(bid: str) -> list[str]:
    return list(_net_blocks.pop(bid, None) or [])


def _quiet(bid: str | None) -> bool:
    """A browser whose lines never go into Business Builder's events (its console, its digest): the machine-wide one and the bot's — the bot's go to its own event table (`_bot_event`)."""
    return bid in (None, "_global", BOT_BID)


def _bot_event(state: str, why: str = "") -> None:
    """The bot's page hears of its browser (bot_events kind `browser` {state, bid, why}: opened | closed | note)."""
    try:
        from .bot import store
        store.emit(None, "browser", {"state": state, "bid": BOT_BID, "why": _masked(why)[:300]})
    except Exception as e:
        print(f"[browser] bot event not sent: {e}", flush=True)


def _state(bid: str | None, why: str = "", opened: bool | None = None) -> None:
    """The browser panel of `bid` changed: Business Builder's `state` event — or, for the bot's browser, its own."""
    if bid == BOT_BID:
        if opened is not None:
            _bot_event("opened" if opened else "closed", why)
        return
    if bid and bid != "_global":
        events.state(bid, "browser")



def _announce(bid: str, text: str, kind: str = "supervisor", *, once: bool = False, run_id: str | None = None) -> None:
    if bid == BOT_BID:
        _bot_event("note", text)
        return
    try:
        rids = [r["id"] for r in db.q("SELECT id FROM runs WHERE business_id=? AND status IN ('queued','running') "
                                      "ORDER BY id=? DESC, kind='main' DESC, created_at DESC", (bid, run_id or ""))]
    except Exception:
        rids = []
    if once:
        rids = rids[:1]
    try:
        for rid in rids or [None]:
            events.emit(kind, text, run_id=rid, business_id=bid)
        events.state(bid, "browser")
    except Exception as e:
        print(f"[browser] announce failed: {e}", flush=True)


def _member_present(bid: str) -> bool:
    h = _member_handoff.get(bid)
    if not h:
        return False
    try:
        from . import browser_link
        if browser_link.recent_input(bid, HUMAN_IDLE):
            return True
    except Exception:
        pass
    return h.get("mode") == "signin" and not h.get("inferred")


def control(bid: str) -> dict:
    with _clock:
        c = _control.get(bid)
        idle = bool(c and c["who"] == "human" and time.time() - c["last_input"] > HUMAN_IDLE)
    present = idle and _member_present(bid)
    with _clock:
        c = _control.get(bid)
        if c and c["who"] == "human" and time.time() - c["last_input"] > HUMAN_IDLE:
            if present:
                c["last_input"] = time.time()
                expired = False
            else:
                _control.pop(bid, None)
                expired = True
                if (_member_handoff.get(bid) or {}).get("inferred"):
                    _member_handoff.pop(bid, None)
                    _pinned.pop(bid, None)
        else:
            expired = False
    if expired:
        _post("persist", business_id=bid)
        _announce(bid, f"browser control is back with the robot (no manual input for {HUMAN_IDLE // 60} minutes)")
        return {"who": "robot", "since": None, "last_input": None}
    return dict(c) if c else {"who": "robot", "since": None, "last_input": None}


def take(bid: str, task: int | None = None) -> dict:
    """The member drives."""
    now = time.time()
    with _clock:
        c = _control.get(bid)
        if c and c["who"] == "human":
            c["last_input"] = now
            if task:
                c["task"] = task
            return dict(c)
        _control[bid] = {"who": "human", "since": now, "last_input": now, **({"task": task} if task else {})}
        out = dict(_control[bid])
    _announce(bid, "the member took control of the browser — the robot's browser commands wait until it is "
                   "given back", kind="user")
    return out


def release(bid: str, reason: str = "") -> dict:
    with _clock:
        had = _control.pop(bid, None)
    if had:
        _post("persist", business_id=bid)
        _announce(bid, "browser control is back with the robot" + (f" ({reason})" if reason else ""))
    return {"who": "robot", "since": None, "last_input": None}


def robot_may(cmd: str, bid: str | None) -> tuple[bool, str]:
    if not bid or cmd in ROBOT_WHILE_HUMAN:
        return True, ""
    c = control(bid)
    if c["who"] != "human":
        return True, ""
    mins = int((time.time() - c["since"]) // 60)
    return False, (f"the member is driving this business's browser (took control {mins} min ago). Browser commands "
                   "are paused — the member may be on a login, payment or 2FA screen. Do not retry in a loop: do "
                   "other work and check `hcb browser control` later, or end the run with `hcb blocked --reason "
                   "need_user --explain \"waiting for the member in the browser\"`. Control returns to you when the "
                   f"member gives it back or after {HUMAN_IDLE // 60} idle minutes.")



def _publish(bid: str, jpeg: bytes, w: int | None, h: int | None, url: str, title: str | None, source: str) -> dict:
    with _cv:
        prev = _frames.get(bid)
        f = {"seq": (prev["seq"] if prev else 0) + 1, "jpeg": jpeg, "w": w or VIEWPORT["width"],
             "h": h or VIEWPORT["height"], "url": url, "title": title if title is not None else (prev or {}).get("title", ""),
             "ts": time.time(), "source": source}
        _frames[bid] = f
        _cv.notify_all()
        return f


def frame_meta(bid: str) -> dict | None:
    f = _frames.get(bid)
    if not f:
        return None
    st = _stack_meta.get(bid) or {}
    return {**{k: v for k, v in f.items() if k != "jpeg"}, "depth": int(st.get("depth") or 1),
            "can_done": bool(st.get("can_done"))}


def stack_meta(bid: str) -> dict:
    st = _stack_meta.get(bid) or {}
    return {"depth": int(st.get("depth") or 1), "can_done": bool(st.get("can_done")),
            "count": int(st.get("count") or 0)}


def _shown(f: dict | None, after: int = -1) -> dict | None:
    return f if f and f["seq"] > after and f.get("jpeg") is not None else None


def _cast_down(bid: str) -> bool:
    t = _cast_failed.get(bid)
    if t is None:
        return False
    if time.time() - t > CAST_RETRY_S:
        _cast_failed.pop(bid, None)
        return False
    return True


def _try_cast_sync(bid: str) -> None:
    try:
        call("cast", business_id=bid, timeout=60)
    except TimeoutError:
        pass
    except Exception:
        _cast_failed[bid] = time.time()


def _need_snap(bid: str, f: dict | None, after: int) -> bool:
    if f is None:
        return True
    if _cast_down(bid):
        return time.time() - f["ts"] > 0.5
    return time.time() - f["ts"] > 30 and after >= f["seq"]


def wait_frame(bid: str, after: int = 0, timeout: float = 8.0) -> dict | None:
    """Blocking long-poll (robot/tests); the HTTP route uses `next_frame`."""
    if bid in _forgotten:
        return None
    _viewers[bid] = _last_use[bid] = time.time()
    if bid not in _casting and not _cast_down(bid):
        _try_cast_sync(bid)
    deadline = time.time() + timeout
    with _cv:
        while True:
            f = _frames.get(bid)
            if _shown(f, after):
                return f
            limit = deadline if (f and not _cast_down(bid)) else min(deadline, time.time() + 0.5)
            rem = limit - time.time()
            if rem <= 0:
                break
            _cv.wait(rem)
    if _need_snap(bid, f, after):
        try:
            call("snap", business_id=bid, timeout=60)
        except Exception:
            pass
    return _shown(_frames.get(bid))


def _viewer_grant(bid: str) -> None:
    try:
        url = cloud_browser.touch(bid)
    except Exception:
        url = None
    if url:
        _put("open", {"business_id": bid, "url": url, "manual": True}, Future(), start=True)


async def next_frame(bid: str, after: int = 0, timeout: float = 8.0) -> dict | None:
    import asyncio
    if bid in _forgotten:
        return None
    _viewers[bid] = _last_use[bid] = time.time()
    _viewer_grant(bid)
    if bid not in _casting and not _cast_down(bid):
        await asyncio.to_thread(_try_cast_sync, bid)
    start = time.time()
    while True:
        f = _frames.get(bid)
        if _shown(f, after):
            return f
        waited = time.time() - start
        if waited >= (timeout if (f and not _cast_down(bid)) else 0.5):
            break
        await asyncio.sleep(0.05)
    if _need_snap(bid, f, after) and bid not in _forgotten:
        try:
            await asyncio.to_thread(call, "snap", 60, business_id=bid)
        except Exception:
            pass
    return _shown(_frames.get(bid))



ELEMENTS_JS = """() => {
  const sel = 'a,button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[onclick],[tabindex]';
  const out = []; const seen = new Set();
  for (const el of document.querySelectorAll(sel)) {
    if (seen.has(el)) continue; seen.add(el);
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.right < 0 || r.top > innerHeight || r.left > innerWidth) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || +st.opacity === 0) continue;
    const t = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') ||
               el.getAttribute('name') || el.getAttribute('alt') || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
    out.push({tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '', text: t,
              href: el.tagName === 'A' ? (el.getAttribute('href') || '').slice(0, 200) : '',
              x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
              w: Math.round(r.width), h: Math.round(r.height)});
    if (out.length >= 150) break;
  }
  return out;   // never field values
}"""


EVAL_CHECK_JS = r"""(g) => {
  try {
    const hs = [];
    const add = (u) => {
      let a = '' + (u || '');
      if (a.slice(0, 5).toLowerCase() === 'blob:') a = a.slice(5);
      const i = a.indexOf('://');
      if (i < 0) return;
      a = a.slice(i + 3);
      const cut = ['/', '?', '#', '\\'];
      for (let k = 0; k < cut.length; k++) { const j = a.indexOf(cut[k]); if (j >= 0) a = a.slice(0, j); }
      a = a.slice(a.lastIndexOf('@') + 1);
      if (a.charAt(0) === '[') a = a.slice(0, a.indexOf(']') + 1);
      else if (a.indexOf(':') >= 0) a = a.slice(0, a.indexOf(':'));
      a = a.toLowerCase();
      while (a.length && a.charAt(a.length - 1) === '.') a = a.slice(0, -1);
      if (a) { hs[hs.length] = a; if (a.charAt(0) === '[') hs[hs.length] = a.slice(1, -1); }
    };
    const href = '' + location.href;
    add(href); add(location.origin); add('x://' + document.domain);
    if (!/^https?:/i.test(href)) add(document.baseURI);
    const under = (h, s) => h === s || (h.length > s.length && h.slice(h.length - s.length - 1) === '.' + s);
    const els = document.querySelectorAll('input, select, textarea');
    for (let i = 0; i < els.length; i++) {
      const e = els[i];
      const t = ('' + (e.getAttribute('autocomplete') || '')).toLowerCase().split(/\s+/);
      for (let k = 0; k < t.length; k++) if (t[k] && g.tokens.indexOf(t[k]) >= 0) return 'card';
      if (CARD_RE.test('' + (e.getAttribute('name') || '')) || CARD_RE.test('' + (e.id || ''))) return 'card';
    }
    const frs = document.querySelectorAll('iframe, frame');
    for (let i = 0; i < frs.length; i++) {
      const before = hs.length;
      add(frs[i].src);
      for (let j = before; j < hs.length; j++)
        for (let k = 0; k < g.pay.length; k++) if (under(hs[j], g.pay[k])) return 'frame ' + hs[j];
      hs.length = before;
    }
    for (let j = 0; j < hs.length; j++) {
      for (let k = 0; k < g.near.length; k++) {
        const s = g.near[k][1];
        if (under(hs[j], s) || (hs[j].indexOf('.') >= 0 && under(s, hs[j]))) return 'market ' + g.near[k][0];
      }
      for (let k = 0; k < g.pay.length; k++) if (under(hs[j], g.pay[k])) return 'processor ' + hs[j];
    }
    return '';
  } catch (e) {
    return 'unread';
  }
}""".replace("CARD_RE", "/" + CARD_NAME_RE.pattern + "/i")
EVAL_REFUSED = "hcb-eval-refused"
_EVAL_REFUSED = re.compile(EVAL_REFUSED + r" (card|frame|market|processor|unread)(?: (\S+))?")
EVAL_JS = """async ([src, ms, g]) => {
  if (g) { const why = (CHECK)(g); if (why) throw 'REFUSED ' + why; }
  const run = async () => { let v = (0, eval)(src); if (typeof v === 'function') v = v(); return await v; };
  return await Promise.race([run(), new Promise((_, r) => setTimeout(() => r(new Error(`eval timed out after ${ms / 1000} s`)), ms))]);
}""".replace("CHECK", EVAL_CHECK_JS).replace("REFUSED", EVAL_REFUSED)


PAY_READ_JS = """() => {
  const txt = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\\s+/g, ' ').trim();
  const all = sel => [...document.querySelectorAll(sel)];
  const num = s => { const m = String(s || '').replace(/,/g, '').match(/-?\\d+(?:\\.\\d+)?/); return m ? parseFloat(m[0]) : null; };
  const out = {url: location.href, title: document.title};
  out.guest_form = !!document.querySelector('input[name=auth]');
  out.terms_box = !!document.querySelector('form input[name=accept_terms]');
  out.code_field = !!document.querySelector('input[name=promocode]');
  out.not_your_cart = all('h2').some(h => /^Not your cart/i.test(txt(h)));
  out.pills = all('.pill').map(txt).slice(0, 40);
  out.trade_cart = out.pills.some(p => /^trade cart$/i.test(p));
  out.purchase = out.pills.some(p => /purchase/i.test(p)) || all('.flash.error').some(f => /Not a trade\\./.test(txt(f)));
  out.flash_ok = all('.flash.ok').map(txt);
  out.flash_error = all('.flash.error').map(txt);
  out.pay_button = txt(document.querySelector('form.payform button'));
  out.logged_out = !!document.querySelector('a[href="/login"]') && !document.querySelector('a[href="/logout"]');
  out.lines = []; out.table = false;
  for (const tb of all('table')) {
    const heads = [...tb.querySelectorAll('tr th')].map(txt);
    const iu = heads.findIndex(h => /^unit cost$/i.test(h)), iq = heads.findIndex(h => /^volume$/i.test(h));
    const im = heads.findIndex(h => /^market$/i.test(h));
    if (iu < 0 || iq < 0) continue;
    out.table = true;
    for (const tr of tb.querySelectorAll('tr')) {
      const tds = [...tr.querySelectorAll('td')];
      const mono = tr.querySelector('.mono');
      if (!mono || tds.length < heads.length) continue;
      out.lines.push({key: txt(mono), qty: num(txt(tds[iq])), unit_cost: num(txt(tds[iu])),
                      market: im >= 0 ? txt(tds[im]) : '', stale: tr.classList.contains('stale') ||
                      [...tr.querySelectorAll('.pill')].some(p => /stale/i.test(txt(p)))});
      if (out.lines.length >= 1200) break;
    }
    break;
  }
  out.closes = {};
  for (const el of all('[data-countdown]')) {
    const prev = el.previousSibling ? (el.previousSibling.textContent || '') : '';
    const m = prev.match(/([A-Za-z0-9_-]+) #\\d+ in\\s*$/);
    const t = parseFloat(el.getAttribute('data-countdown'));
    if (m && isFinite(t)) out.closes[m[1]] = t;
  }
  return out;
}"""
CARD_PAGE_JS = """([tokens, nameRe]) => {
  const ac = new Set(tokens), re = new RegExp(nameRe, 'i');
  for (const e of document.querySelectorAll('input, select, textarea')) {
    const t = String(e.getAttribute('autocomplete') || '').toLowerCase().split(/\\s+/);
    if (t.some(x => ac.has(x)) || re.test(e.getAttribute('name') || '') || re.test(e.id || '')) return true;
  }
  return false;
}"""
_EMAIL_INPUT = re.compile(r"<input\b[^>]*\bname=[\"']?email[\"']?[^>]*>", re.I)
_VALUE_ATTR = re.compile(r"\bvalue=(?:\"([^\"]*)\"|'([^']*)')", re.I)


ACCOUNT_FETCH_JS = """async (u) => {
  const r = await fetch(u, {credentials: 'include', redirect: 'follow'});
  return r.ok ? await r.text() : '';
}"""


def _same_origin(a: str | None, b: str | None) -> bool:
    pa, pb = urllib.parse.urlsplit(a or ""), urllib.parse.urlsplit(b or "")
    return bool(pa.scheme and pa.netloc) and (pa.scheme, pa.netloc.lower()) == (pb.scheme, pb.netloc.lower())


def account_email(ctx, url: str, page=None, server: bool = True) -> str | None:
    try:
        if page is not None and _same_origin(page.url, url):
            text = page.evaluate(ACCOUNT_FETCH_JS, url) or ""
        elif not server:
            return None
        else:
            r = ctx.request.get(url, timeout=15000, max_redirects=3)
            text = r.text() if r.ok else ""
    except Exception:
        return None
    m = _EMAIL_INPUT.search(text)
    v = _VALUE_ATTR.search(m.group(0)) if m else None
    val = html.unescape((v.group(1) if v.group(1) is not None else v.group(2)) if v else "").strip()
    return val or None


def _cookie_file(bid: str):
    return config.HOME / "browser" / bid / "session-cookies.json"


def _all_cookie_file(bid: str):
    """Every cookie of the business's browser (not only the session ones): a cloud browser has no profile on this disk, and a login carries over between the cloud and the local browser through it."""
    return config.HOME / "browser" / bid / "cookies.json"


def _live_cookie(c: dict, now: float) -> bool:
    e = c.get("expires", -1)
    return e in (-1, None) or e < 0 or e > now


def site(host: str | None) -> str:
    return psl.etld1((host or "").strip().lower())


def host_of(url: str | None) -> str:
    return psl.url_host(url)


def same_site(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and site(a) == site(b)


def near_site(a: str | None, b: str | None) -> bool:
    if same_site(a, b):
        return True
    if not (a and b and psl.error()):
        return False
    x, y = str(a).strip().lower().rstrip("."), str(b).strip().lower().rstrip(".")
    return bool(x and y) and (x == y or x.endswith("." + y) or y.endswith("." + x))


def payment_host(host: str | None) -> bool:
    """A payment processor's site (PAYMENT_HOSTS: the host itself or one under it)."""
    h = (host or "").strip().lower().rstrip(".")
    return bool(h) and any(h == p or h.endswith("." + p) for p in PAYMENT_HOSTS)


def eval_guard(bid: str) -> dict:
    with _pay_lock:
        hosts = [h for h in ((_site_guard.get(bid) or {}).get("host"), (_pay_mode.get(bid) or {}).get("host")) if h]
    near: list[list[str]] = []
    for h in hosts:
        h_ = str(h).strip().lower().rstrip(".")
        if not h_:
            continue
        for s in dict.fromkeys((h_, site(h_) or h_)):
            near.append([h_, s])
    return {"near": near, "pay": list(PAYMENT_HOSTS), "tokens": sorted(CARD_AUTOCOMPLETE)}


def eval_checked(js: str, g: dict) -> str:
    src = js.strip()
    if re.match(r"^(async)?\s*function(\s|\()", src):
        src = f"({src})"
    return (f"(() => {{ const why = ({EVAL_CHECK_JS})({json.dumps(g)}); "
            f"if (why) throw '{EVAL_REFUSED} ' + why; }})();\n{src}")


def eval_refusal(e: BaseException) -> ValueError | None:
    """EVAL_CHECK_JS's refusal (its marker in Playwright's error) as the robot's answer, else None."""
    m = _EVAL_REFUSED.search(str(e))
    if not m:
        return None
    why, h = m.group(1), m.group(2) or ""
    if why == "market":
        return ValueError(EVAL_MARKET.format(host=h))
    if why == "frame":
        return ValueError(f"refused: the page holds a payment processor's frame ({h}) — a robot never evaluates "
                          "JavaScript there; read the page with `hcb browser text` or `elements`")
    if why == "processor":
        return ValueError(f"refused: the page is a payment processor's ({h}) — a robot never acts on one (a payment "
                          "is the member's): go back or open another page, or tell the member")
    return ValueError("refused: the page holds card fields — a robot never evaluates JavaScript on it; read it with "
                      "`hcb browser text` or `elements`")


def card_field(attrs: dict) -> str | None:
    """Why typing into this field is refused (a card's number, expiry, code or name — or any field on a payment processor's page), or None."""
    ac = {t for t in str(attrs.get("autocomplete") or "").lower().split() if t}
    if ac & CARD_AUTOCOMPLETE:
        return "it is a card field (autocomplete " + sorted(ac & CARD_AUTOCOMPLETE)[0] + ")"
    for k in ("name", "id"):
        v = str(attrs.get(k) or "").strip()
        if v and CARD_NAME_RE.match(v):
            return f"it is a card field ({k} “{v}”)"
    host = host_of(attrs.get("href"))
    if payment_host(host):
        return f"it is on a payment processor's page ({host})"
    return None


CARD_REFUSAL = ("refused: {why}. A robot never types card data or into a payment processor's page — a payment is "
                "the member's (`hcb blocked --reason need_user`), or, under autopilot with the member's consent, only "
                "the app's pay robot pays, with the checkout code from the Vault.")



_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
_aborts: dict[str, list[str]] = {}
_NOT_A_LOGIN = ("auth", "accept_terms", "password2", "display_name")


def pay_mode(bid: str, state: dict | None) -> None:
    with _pay_lock:
        if state is None:
            _pay_mode.pop(bid, None)
            return
        cur = _pay_mode.get(bid) or {}
        keep = {k: cur[k] for k in ("ok", "aborted", "posted", "stale") if k in cur
                and cur.get("run_id") == state.get("run_id")}
        _pay_mode[bid] = {"aborted": [], **state, "pay_rx": re.compile(state["pay_re"]), **keep}


def end_pay_mode(bid: str, run_id: str | None) -> dict | None:
    """The guard of the pay robot `run_id` ends (autopay.after_run): {posted, ok} of its run — None when the business's browser was not in that run's pay mode (another run's stays)."""
    with _pay_lock:
        pm = _pay_mode.get(bid)
        if not pm or not run_id or pm.get("run_id") != run_id:
            return None
        _pay_mode.pop(bid, None)
        return {"posted": pm.get("posted"), "ok": pm.get("ok")}


def pay_checked(bid: str, run_id: str, page_path: str, sig: str) -> None:
    """The app's pay check of this cart passed (autopay.pay_check): the pay form's POST may go out for PAY_CHECK_TTL_S — unless something invalidates it first (pay_invalidate)."""
    with _pay_lock:
        pm = _pay_mode.get(bid)
        if pm and pm.get("run_id") == run_id:
            pm["ok"] = {"at": time.time(), "path": page_path.rstrip("/"), "sig": sig}
            pm.pop("stale", None)


def pay_invalidate(why: str, *, bid: str | None = None, host: str | None = None) -> int:
    n = 0
    with _pay_lock:
        for k, pm in _pay_mode.items():
            if (bid is not None and k == bid) or (host and near_site(host, pm.get("host"))):
                if pm.pop("ok", None):
                    n += 1
                pm["stale"] = why
    return n


def pay_state(bid: str) -> dict | None:
    with _pay_lock:
        pm = _pay_mode.get(bid)
        return {k: v for k, v in pm.items() if k not in ("code", "pay_rx")} if pm else None


def site_guard(bid: str, state: dict | None) -> None:
    if not state or not state.get("host") or not state.get("paths"):
        with _pay_lock:
            _site_guard.pop(bid, None)
        return
    paths = "|".join(f"(?:{p})" for p in state["paths"])
    host = str(state["host"]).lower()
    cur = _site_guard.get(bid)
    if cur and cur["host"] == host and cur["paths"] == paths:
        return
    js = rf"^https?://(?:[^/?#@]*@)?(?:[^/?#:@]*\.)?{re.escape(host)}(?::\d+)?(?:{paths})/?(?:[?#]|$)"
    with _pay_lock:
        _site_guard[bid] = {"host": host, "paths": paths, "rx": re.compile(rf"^(?:{paths})/?$"), "js": js}


def guard_pattern(bid: str) -> re.Pattern:
    hosts = "|".join(re.escape(h.lower()) for h in PAYMENT_HOSTS)
    parts = [rf"^[a-z][a-z0-9+.-]*://(?:[^/?#@]*@)?(?:[^/?#:@]*\.)?(?:{hosts})(?::\d+)?(?:[/?#]|$)"]
    sg = _site_guard.get(bid)
    if sg:
        parts.append(sg["js"])
    return re.compile("|".join(f"(?:{p})" for p in parts), re.I)


def _maybe_posted(bid: str, why: str) -> None:
    with _pay_lock:
        pm = _pay_mode.get(bid)
        if pm is not None and not pm.get("posted"):
            pm["posted"] = {"at": time.time(), "path": why, "maybe": True}


def take_pay_aborts(bid: str) -> list[str]:
    """The requests the guard aborted since the last call (their reasons — never a value): the pay robot's, else any other robot's."""
    with _pay_lock:
        pm = _pay_mode.get(bid)
        out = list(_aborts.pop(bid, None) or [])
        if pm:
            out, pm["aborted"] = list(pm.get("aborted") or []) + out, []
        return out


def _human(bid: str) -> bool:
    with _clock:
        c = _control.get(bid)
        return bool(c and c["who"] == "human")


def _fields(body: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(body or "", keep_blank_values=True)


def _one(form: dict, k: str) -> str:
    return str((form.get(k) or [""])[0]).strip()


def _pay_post_refusal(pm: dict, body: str, path: str) -> str | None:
    """Why a POST to the market's pay path is aborted (the pay robot's form), or None."""
    form = _fields(body)
    code = _one(form, pm.get("code_param") or "promocode")
    want = str(pm.get("code") or "")
    if not want or not secrets.compare_digest(code.encode(), want.encode()):
        return "the checkout code field does not hold the Vault's checkout code"
    if any(_one(form, k) for k in ("number", "exp", "cvc", "cardnumber", "cvv")):
        return "the form carries card data"
    if "auth" in form or _one(form, "password") or _one(form, "email"):
        return "it is the page's register-or-log-in form (the robot logs in on the login page only)"
    if "accept_terms" in form:
        return "it ticks a terms box (new terms are the member's to accept)"
    ok = pm.get("ok") or {}
    if not ok and pm.get("stale"):
        return f"the cart may have changed since the app's pay check ({pm['stale']}) — nothing was paid"
    if not ok or time.time() - float(ok.get("at") or 0) > PAY_CHECK_TTL_S:
        return f"no pay check of this cart in the last {PAY_CHECK_TTL_S} s (`hcb trade pay-check`)"
    if path.rstrip("/") != str(ok.get("path") or "") + "/pay":
        return "it pays another cart than the one the app checked"
    return None


def _login_refusal(pm: dict, body: str) -> str | None:
    """Why the pay robot's POST to the site's login page is aborted (A3: the Vault's account, a plain login), or None."""
    form = _fields(body)
    if any(k in form for k in _NOT_A_LOGIN):
        return "it is not the site's plain login form (it opens an account or accepts terms)"
    want = str(pm.get("user") or "").strip().lower()
    got = (_one(form, "email") or _one(form, "username")).lower()
    if not want:
        return "the Vault login has no username: the app cannot tell which account it logs in to"
    if got != want:
        return "it logs in to another account than the Vault login's"
    return None


def _guard_refusal(bid: str, url: str, method: str, nav: bool, body: str) -> str | None:
    """Why the guard aborts this request of a robot-driven context, or None (the module's docstring)."""
    if not url.lower().startswith(("http://", "https://")):
        return None
    host = host_of(url)
    path = urllib.parse.urlsplit(url).path
    pm = _pay_mode.get(bid)
    if payment_host(host):
        return f"a payment processor ({host})" if pm or nav else None
    if pm:
        if not same_site(host, pm.get("host")):
            if nav:
                return f"a page off {pm.get('host')} ({host})"
            return f"a request off {pm.get('host')} that sends data ({host})" if method not in _SAFE_METHODS else None
        if method in _SAFE_METHODS:
            return None
        if pm.get("login_path") and path.rstrip("/") == str(pm["login_path"]).rstrip("/"):
            return _login_refusal(pm, body)
        if pm["pay_rx"].search(path):
            why = _pay_post_refusal(pm, body, path)
            if why is None:
                pm["posted"] = {"at": time.time(), "path": path}
            return why
        return f"the pay robot sends only the site's login form and the checked pay form (not {path})"
    sg = _site_guard.get(bid)
    if sg and method not in _SAFE_METHODS and near_site(host, sg["host"]) and sg["rx"].search(path):
        return (f"only the member sends this form on {sg['host']} (a payment, new terms, a grant, a top-up) — or the "
                "app's pay robot after the app's check")
    return None


def _blank_url(url: str | None) -> bool:
    """about:blank (any case, any query or fragment) or a new tab's empty URL — the program's cdp blankDoc."""
    u = (url or "").split("#", 1)[0].split("?", 1)[0].strip().lower()
    return u in ("", "about:blank")


def _robots_page(bid: str, pg: Any) -> bool:
    if (_backends.get(bid) or {}).get("kind") != cloud_browser.MEMBER:
        return True
    own = _own.get(bid)
    if own is None or pg is None:
        return False
    if pg in own:
        return True
    try:
        op = pg.opener()
    except Exception:
        return False
    return op is not None and op in own


def _robots_request(bid: str, request: Any) -> bool:
    if (_backends.get(bid) or {}).get("kind") != cloud_browser.MEMBER:
        return True
    try:
        pg = request.frame.page
    except Exception:
        return True
    return _robots_page(bid, pg)


def _guard_route(bid: str):
    def handle(route, request) -> None:
        why = None
        try:
            if not _human(bid) and _robots_request(bid, request):
                method = str(request.method or "GET").upper()
                body = (request.post_data or "") if method not in _SAFE_METHODS else ""
                nav = request.is_navigation_request()
                with _pay_lock:
                    why = _guard_refusal(bid, request.url, method, nav, body)
                    if why:
                        pm = _pay_mode.get(bid)
                        if pm is not None:
                            pm.setdefault("aborted", []).append(why)
                        else:
                            lst = _aborts.setdefault(bid, [])
                            if len(lst) < 20:
                                lst.append(why)
        except Exception as e:
            why = f"the request could not be checked ({type(e).__name__})"
        if why:
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass
            return
        try:
            route.continue_()
        except Exception:
            pass
    return handle


def _put(cmd: str, args: dict, fut: Future, start: bool) -> bool:
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            if not start:
                return False
            _thread = threading.Thread(target=_worker, daemon=True, name="browser")
            _thread.start()
            threading.Thread(target=_watchdog, args=(_thread,), daemon=True, name="browser-watchdog").start()
        _q.put((cmd, args, fut))
    return True


def _post(cmd: str, **args: Any) -> None:
    """Queue a housekeeping command for the worker without waiting for it (never starts the worker: with no worker there is no context to act on)."""
    _put(cmd, args, Future(), start=False)


def shutdown(timeout: float = SHUTDOWN_S) -> None:
    """The app stops: every open context saves its session cookies and closes (Chromium writes its profile)."""
    fut: Future = Future()
    if not _put("shutdown", {}, fut, start=False):
        return
    try:
        fut.result(timeout=timeout)
    except Exception:
        cloud_browser.stop_live("shutdown", 2)
        browser_engines.kill_all("shutdown")


def _retire(idle: bool = False) -> bool:
    global _thread
    with _lock:
        if idle and not _q.empty():
            return False
        if _thread is threading.current_thread():
            _thread = None
    return True



def _mark(bid: str | None, cmd: str = "") -> int:
    """The worker starts a piece of work on one business's browser (a command, a close, its upkeep) — or, None, ends it: what the watchdog sees, and since when."""
    global _doing
    n = next(_marks)
    _doing = {"bid": bid, "cmd": cmd, "since": time.time(), "n": n, "t": threading.get_ident()} if bid else {}
    return n


def _span(s: float) -> str:
    return f"{s / 60:.0f} min" if s >= 120 else f"{s:.0f} s"


def _held_note(bid: str | None) -> str:
    """A busy worker's words for a command that waited behind it: what holds it, for how long — never which other business."""
    d = _doing
    held = time.time() - d["since"] if d else 0.0
    if held < 60:
        return ""
    whose = "this business's page" if d.get("bid") == (bid or "_global") else "another browser's page"
    return (f" — {whose} has held it {_span(held)} without an answer (the app closes a page that holds it "
            f"{STUCK_S // 60} min: try again in a few minutes)")


def _stuck_words(st: dict) -> str:
    done = {"tabs": "the app closed this business's tabs on the member's computer (its window and logins stay there) — "
                    "the next `hcb browser` command opens a new one",
            "link": "the app ended this business's link to the member's computer (its window stays there) — the next "
                    "`hcb browser` command connects again; if it cannot, the member closes that tab on the computer",
            }.get(st.get("member") or "", "the app closed this business's browser (logins kept) — the next `hcb "
                                          "browser` command opens a fresh one")
    return (f"`{st.get('cmd') or 'a command'}` got no answer from the page for {_span(st['at'] - st['since'])} (a page "
            "that never finished loading, or its own script holding it) and held the shared browser every business "
            f"uses: {done}")


def _chromium(bid: str) -> tuple[list[int], dict[int, str]]:
    d = config.HOME / "browser" / bid
    udd = re.compile(r"(?:^|\s)--user-data-dir=(?:" + "|".join(re.escape(h) for h in {str(d), os.path.realpath(d)}) +
                     r")(?:/[^/\s]+)?(?:\s|$)")
    me = os.getuid()
    kids: dict[int, list[int]] = {}
    lines: dict[int, str] = {}
    roots: list[int] = []
    for n in os.listdir("/proc"):
        if not n.isdigit():
            continue
        pid = int(n)
        try:
            if os.stat(f"/proc/{pid}").st_uid != me:
                continue
            with open(f"/proc/{pid}/stat", "rb") as fh:
                ppid = int(fh.read().rsplit(b")", 1)[1].split()[1])
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                line = " ".join(x.decode("utf-8", "replace") for x in fh.read().split(b"\0") if x)
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(pid)
        lines[pid] = line
        if udd.search(line) and not _TYPE_ARG.search(line):
            roots.append(pid)
    desc: dict[int, str] = {}
    todo = list(roots)
    while todo:
        for c in kids.get(todo.pop(), []):
            if c not in desc and c not in roots:
                desc[c] = lines.get(c, "")
                todo.append(c)
    return roots, desc


_TYPE_ARG = re.compile(r"(?:^|\s)--type=")
_RENDERER_ARG = re.compile(r"(?:^|\s)--type=renderer(?:\s|$)")


def _kill(pids) -> int:
    n = 0
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
            n += 1
        except (ProcessLookupError, PermissionError):
            pass
    return n


def _watchdog(worker: threading.Thread) -> None:
    """The worker's guard (one per worker, ending with it)."""
    while worker.is_alive():
        time.sleep(WATCH_EVERY_S)
        try:
            _watch_once(worker.ident)
        except Exception as e:
            print(f"[browser] watchdog: {type(e).__name__}: {e}", flush=True)


def _watch_once(worker: int | None = None) -> str:
    d = _doing
    if not d or (worker is not None and d.get("t") != worker):
        return ""
    now = time.time()
    if now - d["since"] < STUCK_S:
        return ""
    bid = d["bid"]
    st = _stuck.get(bid)
    if st is None or st.get("n") != d["n"]:
        st = {"cmd": d["cmd"], "since": d["since"], "n": d["n"], "at": now, "step": 0, "sid": None}
    elif now - st["at"] < STUCK_KILL_GRACE_S or st["step"] >= 3:
        return ""
    held = _span(now - d["since"])
    first = st["step"] == 0
    b = _backends.get(bid) or {}
    if st["step"] >= 2:
        st.update(step=3, at=now)
        print(f"[browser] {bid}: `{d['cmd']}` still holds the browser worker {held} after its browser was stopped — "
              "every business's browser waits: restart the app", flush=True)
        return "told"
    if b.get("kind") == "cloud":
        if _doing.get("n") != d["n"]:
            return ""
        st.update(step=2, at=now, sid=b.get("sid"))
        _stuck[bid] = st
        cloud_browser.stop_async(b.get("sid"), "stuck")
        what = "cloud"
    elif b.get("kind") == cloud_browser.MEMBER:
        ids, alone = _member_tabs.get(bid) or ([], False)
        if _doing.get("n") != d["n"]:
            return ""
        st.update(step=1, at=now, member="tabs")
        _stuck[bid] = st
        if not (first and ids and all(ids) and _close_member_tabs(str(b.get("sid") or ""), ids, alone)):
            st.update(step=2, at=time.time(), member="link")
            _end_session(str(b.get("sid") or ""), "stuck")
        what = "member_" + st["member"]
    else:
        roots, desc = _chromium(bid)
        tabs = [p for p, line in desc.items() if _RENDERER_ARG.search(line)]
        if _doing.get("n") != d["n"]:
            return ""
        if first and tabs:
            st.update(step=1, at=now)
            _stuck[bid] = st
            _kill(tabs)
            what = "tabs"
        else:
            st.update(step=2, at=now)
            _stuck[bid] = st
            what = "browser" if _kill([*roots, *desc]) else "none"
    print(f"[browser] {bid}: `{d['cmd']}` held the browser worker {held} without an answer — {STUCK_DONE[what]}",
          flush=True)
    if first and bid != "_global":
        _announce(bid, _stuck_words(st))
    return what


STUCK_DONE = {"tabs": "its tabs killed", "browser": "its browser killed", "cloud": "its cloud browser stopped",
              "member_tabs": "its robots' tabs on the member's computer closed",
              "member_link": "its link to the member's computer ended",
              "none": "no process of its browser found"}


def _worker() -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        while True:
            _, _, fut = _q.get()
            fut.set_exception(RuntimeError("playwright is not installed (pip install playwright && "
                                           "playwright install --with-deps chromium)"))
    from . import aio_wait
    aio_wait.install()
    pw = sync_playwright().start()
    with _cv:
        _casting.clear()
    _backends.clear()
    contexts: dict[str, Any] = {}
    routed: dict[str, Any] = {}
    who_now = ["robot"]
    cls_now: list = [None]
    run_now: list = [None]
    cmd_now = [""]
    based: dict[str, tuple[Any, Any]] = {}
    pages: dict[str, Any] = {}
    casts: dict[str, tuple[Any, Any]] = {}
    titles: dict[str, str] = {}
    last = {"title": 0.0, "sweep": 0.0, "persist": 0.0, "active": time.time()}
    written: dict[str, tuple] = {}
    soon: dict[str, float] = {}
    kinds: dict[str, dict] = {}
    vsz: dict[Any, tuple[float, dict]] = {}
    seen: dict[str, tuple[list[str], int]] = {}
    reloaded: dict[str, float] = {}
    refreshed: set[str] = set()
    spent: dict[str, float] = {}
    stuck_closed: set[str] = set()
    last_cmd = _last_cmd
    limited_now: dict[str, list[dict]] = {}
    net_w: dict[str, list] = {}
    stacks: dict[str, list] = {}
    openers: dict[Any, Any] = {}
    net_s: dict[Any, Any] = {}
    guarded_net: set[str] = set()
    closed_cur: dict[str, Any] = {}
    tids: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
    tid_tries: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
    seen_ids: dict[str, tuple[list[str], str]] = {}
    unfronted: dict[str, Any] = {}
    came_from: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
    left_first: "weakref.WeakSet" = weakref.WeakSet()
    told: dict[str, list[str]] = {}
    lost_now: dict[str, bool] = {}
    blind_why: dict[str, str] = {}
    cur_gone: dict[str, tuple] = {}

    def on_429(bid: str, url: str, status: int, retry_after: Any) -> None:
        try:
            if any(h.get("url") == url for h in limited_now.get(bid, [])):
                return
            h = site_limits.record(url, status, retry_after, rung=rung_of(bid),
                                   business_id=bid if not _quiet(bid) else "")
            if not h:
                return
            limited_now.setdefault(bid, []).append({**h, "url": url})
            if h["new"] and not _quiet(bid):
                events.emit("supervisor", site_limits.console(h), business_id=bid, run_id=run_now[0])
        except Exception as e:
            print(f"[browser] {bid} 429 not recorded: {cloud_browser.redact(e)}", flush=True)

    def net_watch(bid: str, pg) -> None:
        try:
            pg.wait_for_function("true", polling=100, timeout=NAV_PROBE_MS).dispose()
            cdp = pg.context.new_cdp_session(pg)
        except Exception:
            return

        def on_resp(p, bid=bid) -> None:
            try:
                r = p.get("response") or {}
                status = int(r.get("status") or 0)
                if status not in site_limits.STATUSES or str(p.get("type") or "").lower() not in \
                        site_limits.RESOURCE_TYPES:
                    return
                hdrs = {str(k).lower(): v for k, v in (r.get("headers") or {}).items()}
                on_429(bid, str(r.get("url") or ""), status, hdrs.get("retry-after"))
            except Exception as e:
                print(f"[browser] {bid} response not read: {cloud_browser.redact(e)}", flush=True)

        try:
            cdp.on("Network.responseReceived", on_resp)
            cdp.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0})
        except Exception:
            try:
                cdp.detach()
            except Exception:
                pass
            return
        net_w.setdefault(bid, []).append(cdp)

    def net_unwatch(bid: str) -> None:
        for cdp in net_w.pop(bid, []):
            try:
                cdp.detach()
            except Exception:
                pass

    def site_hold(bid: str, cmd: str, a: dict, pg=None) -> dict | None:
        if cmd in ("open", "tab_new"):
            url = a.get("url")
            if not url:
                return None
            return site_limits.active(url, hold_rung(bid, url))
        if cmd in SITE_LIMIT_CMDS and pg is not None:
            try:
                url = pg.url
            except Exception:
                return None
            return site_limits.active(url, rung_of(bid)) if url else None
        return None

    def hold_rung(bid: str, url: str) -> str:
        was = rung_of(bid) if bid in contexts else None
        if was == cloud_browser.MEMBER and stays_on_member(bid, url):
            return cloud_browser.MEMBER
        place, _why = cloud_browser.member_place(bid, url)
        if place == cloud_browser.MEMBER:
            return cloud_browser.MEMBER
        rung = was if was and was != cloud_browser.MEMBER else (
            "cloud" if cloud_browser.chosen(bid) == "cloud" else "local")
        need = cloud_browser.site_rung(url)
        if place == "fallback":
            need = cloud_browser.fallback_rung(cloud_browser.site_row(url), url)
        if RUNG_RANK.get(need, 0) > RUNG_RANK.get(rung, 0):
            rung = need
        return rung

    def follow(bid: str, p) -> None:
        if on_member(bid):
            if not _robots_page(bid, p):
                return
            adopt(bid, p)
            first_doc(p)
        track(bid, p)
        was = pages.get(bid)
        if was is not None and was is not p:
            came_from[p] = was
        pages[bid] = p
        note_stack(bid)

    def track(bid: str, p) -> None:
        if p is None:
            return
        st = stacks.setdefault(bid, [])
        if p in st:
            return
        try:
            op = p.opener()
        except Exception:
            op = None
        if op is not None and not ours(bid, op):
            op = None
        if op is not None and op is not p and op not in st and not op.is_closed():
            track(bid, op)
        openers[p] = op if (op is not None and op is not p) else None
        st.append(p)
        try:
            p.on("close", lambda _pg=None, bid=bid, p=p: untrack(bid, p))
        except Exception:
            pass
        if bid in guarded_net:
            net_page(bid, p)

    def back_of(bid: str, p):
        op = openers.get(p)
        if op is not None and not op.is_closed():
            return op
        st = stacks.get(bid) or []
        if p in st:
            for q in reversed(st[:st.index(p)]):
                if not q.is_closed():
                    return q
        return None

    def successor(bid: str, p):
        nxt = back_of(bid, p) if p is not None else None
        if nxt is not None:
            return nxt
        try:
            live = [q for q in live_pages(bid) if q is not p] if bid in contexts else []
        except Exception:
            live = []
        return live[-1] if live else None

    def untrack(bid: str, p) -> None:
        cur = pages.get(bid) is p
        nxt = successor(bid, p) if cur else None
        st = stacks.get(bid) or []
        if p in st:
            st.remove(p)
        op = openers.pop(p, None)
        for q, o in list(openers.items()):
            if o is p:
                openers[q] = op
        net_s.pop(p, None)
        vsz.pop(p, None)
        if cur:
            closed_cur.setdefault(bid, p)
            if nxt is not None and not nxt.is_closed():
                pages[bid] = nxt
            else:
                pages.pop(bid, None)
        if bid in contexts:
            note_stack(bid)

    def depth_of(bid: str, p) -> int:
        st = [q for q in (stacks.get(bid) or []) if not q.is_closed()]
        return st.index(p) + 1 if p in st else 1

    def note_stack(bid: str) -> None:
        cur = pages.get(bid)
        if cur is None or cur.is_closed():
            _stack_meta.pop(bid, None)
            return
        live = [q for q in (stacks.get(bid) or []) if not q.is_closed()]
        _stack_meta[bid] = {"depth": depth_of(bid, cur), "can_done": back_of(bid, cur) is not None,
                            "count": len(live)}

    def net_page(bid: str, p) -> None:
        if p in net_s or p.is_closed():
            return
        try:
            s = p.context.new_cdp_session(p)
        except Exception:
            return

        def paused(ev, s=s, bid=bid) -> None:
            rid = ev.get("requestId")
            url = str((ev.get("request") or {}).get("url") or "")
            try:
                why = net_refusal(url)
            except Exception as e:
                why = f"the request could not be checked ({type(e).__name__})"
            try:
                if why:
                    _note_block(bid, why)
                    s.send("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"})
                else:
                    s.send("Fetch.continueRequest", {"requestId": rid})
            except Exception:
                pass

        try:
            s.on("Fetch.requestPaused", paused)
            s.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
        except Exception:
            try:
                s.detach()
            except Exception:
                pass
            return
        net_s[p] = s

    def net_route(bid: str):
        def handle(route, request) -> None:
            try:
                why = net_refusal(request.url)
            except Exception as e:
                why = f"the request could not be checked ({type(e).__name__})"
            if why:
                _note_block(bid, why)
                try:
                    route.abort("blockedbyclient")
                except Exception:
                    pass
                return
            try:
                route.continue_()
            except Exception:
                pass
        return handle

    def net_frames(bid: str, refuse: bool = True) -> None:
        pg = pages.get(bid)
        if pg is None or pg.is_closed():
            return
        try:
            why = next((w for f in pg.frames if (w := net_refusal(f.url))), "")
        except Exception:
            return
        if why:
            try:
                pg.goto("about:blank", wait_until="commit", timeout=10000)
            except Exception:
                pass
            _note_block(bid, why)
            if refuse:
                raise ValueError(f"refused: {why} — the bot's browser opens public pages only")

    def cookie_files(bid: str) -> tuple[Any, Any]:
        k = kinds.get(bid) or {}
        if k.get("engine") == "cdp":
            return None, None
        e = k.get("eng")
        if k.get("engine") in browser_engines.OWNED and e is not None and e.profile is not None:
            return e.profile / "session-cookies.json", None
        return _cookie_file(bid), _all_cookie_file(bid)

    def first_doc(p) -> None:
        def on_nav(f, p=p) -> None:
            try:
                if f.parent_frame is None and not _blank_url(f.url):
                    left_first.add(p)
            except Exception:
                pass

        try:
            if not _blank_url(p.url):
                left_first.add(p)
            p.on("framenavigated", on_nav)
        except Exception:
            pass

    def adopt(bid: str, p):
        """`p` is a robots' page on the member's computer (`_own`); off it every page is."""
        if on_member(bid):
            _own.setdefault(bid, weakref.WeakSet()).add(p)
        return p

    def ours(bid: str, p) -> bool:
        return not on_member(bid) or _robots_page(bid, p)

    def live_pages(bid: str) -> list:
        """The business's open pages the robots may use (`ours`: on the member's computer never the member's own tabs)."""
        return [p for p in contexts[bid].pages if not p.is_closed() and ours(bid, p)]

    def new_page(bid: str):
        """A new robots' tab."""
        if on_member(bid):
            p = bg_page(bid)
            if p is not None:
                adopt(bid, p)
                track(bid, p)
                front(bid, p)
                return p
            if not may_front(bid):
                raise waits_front(bid)
        p = adopt(bid, contexts[bid].new_page())
        track(bid, p)
        return p

    def bg_page(bid: str):
        ctx = contexts[bid]
        if not MEMBER_BG_TABS:
            return None
        from . import browser_link
        try:
            had = {id(x) for x in ctx.pages}
            with ctx.expect_page(timeout=NEW_TAB_MS) as info:
                tid = browser_link.open_tab(str((kinds.get(bid) or {}).get("sid") or ""))
                if not tid:
                    raise RuntimeError("the computer opened no tab")
            p = info.value
        except Exception:
            return None
        if tid and tid_of(bid, p, probe=False) != tid:
            p = next((x for x in ctx.pages if id(x) not in had and not x.is_closed() and
                      tid_of(bid, x, probe=False) == tid), None)
        if p is None or not tid:
            return None
        tids[p] = tid
        return p

    def theirs(bid: str) -> int:
        """How many open tabs of the business's window on the member's computer are the member's own."""
        return len([p for p in contexts[bid].pages if not p.is_closed()]) - len(live_pages(bid))

    def may_front(bid: str) -> bool:
        if theirs(bid) <= 0 or who_now[0] != "robot":
            return True
        from . import browser_link
        return browser_link.away(bid, MEMBER_TAB_S) or browser_link.front_allowed(bid)

    def waits_front(bid: str) -> Temporary:
        from . import browser_link
        W, device = cloud_browser.WORDS, _device_name(bid)
        if not browser_link.idle_unknown(bid):
            return Temporary(W["member_tab_front"].format(device=device))
        until = browser_link.front_declined(bid)
        if until:
            return MemberFront(W["member_front_no"].format(device=device, until=time.strftime(
                "%H:%M", time.localtime(until))), retry_at=until)
        return MemberFront(W["member_front"].format(device=device))

    def tid_of(bid: str, p, probe: bool = True) -> str:
        t = tids.get(p)
        if t is not None:
            return t
        if tid_tries.get(p, 0) >= TID_TRIES:
            return ""
        t = ""
        try:
            if probe and not chrome_blank(bid, p):
                p.wait_for_function("true", polling=100, timeout=NAV_PROBE_MS).dispose()
            cdp = contexts[bid].new_cdp_session(p)
            try:
                tree = (cdp.send("Page.getFrameTree") or {}).get("frameTree") or {}
                t = str((tree.get("frame") or {}).get("id") or "")
            finally:
                try:
                    cdp.detach()
                except Exception:
                    pass
        except Exception:
            t = ""
        if not t:
            tid_tries[p] = tid_tries.get(p, 0) + 1
            return ""
        tids[p] = t
        return t

    def spare(bid: str):
        if not on_member(bid):
            return None
        every = [p for p in contexts[bid].pages if not p.is_closed()]
        if len(every) == 1 and (every[0].url or "about:blank") in BLANK_URLS:
            return adopt(bid, every[0])
        return None

    def restore_cookies(bid: str, ctx) -> None:
        if (kinds.get(bid) or {}).get("kind") == cloud_browser.MEMBER:
            return
        now = time.time()
        sess_f, all_f = cookie_files(bid)
        files = [f for f in (all_f, sess_f) if f is not None and f.exists()]
        for cf in sorted(files, key=lambda f: f.stat().st_mtime):
            try:
                ctx.add_cookies([c for c in json.loads(cf.read_text()) if _live_cookie(c, now)])
            except Exception as e:
                print(f"[browser] cookies not restored for {bid} from {cf.name}: {e}", flush=True)

    def migrate_profile(bid: str, d) -> None:
        af = _all_cookie_file(bid)
        if af.exists() or not any((d / p).exists() for p in ("Default/Cookies", "Default/Network/Cookies")):
            return
        try:
            c = pw.chromium.launch_persistent_context(str(d), headless=True,
                                                      args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                now = time.time()
                every = [x for x in c.cookies() if _live_cookie(x, now)]
            finally:
                c.close()
            if every:
                tmp = af.with_name(af.name + ".tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(json.dumps(every))
                os.replace(tmp, af)
        except Exception as e:
            print(f"[browser] local logins not carried to the cloud for {bid}: {cloud_browser.redact(e)}", flush=True)

    def launch_cloud(bid: str, profile: bool = True, rung: str = "cloud", sess: dict | None = None):
        """A cloud browser for the business on `rung` (cloud_browser.start — or `sess`, one already started) and Playwright connected to it: its context."""
        sess = sess or cloud_browser.start(bid, profile=profile, initiator=who_now[0], rung=rung, cls=cls_now[0])
        try:
            br = pw.chromium.connect_over_cdp(sess["cdp_url"], timeout=CONNECT_TIMEOUT_MS)
            if not br.contexts:
                br.close()
                raise RuntimeError("the cloud browser has no context")
        except Exception as e:
            cloud_browser.stop_async(sess["id"], "failed_connect")
            cloud_browser.cool("connect")
            print(f"[browser] cloud browser not reached for {bid}: {cloud_browser.redact(e, sess['cdp_url'])}",
                  flush=True)
            raise cloud_browser.CloudUnavailable("connect") from None
        k = {"kind": "cloud", "sid": sess["id"], "browser": br, "timeout_at": sess["timeout_at"],
             "proxy": sess["proxy"], "captchas": sess.get("captchas"), "dead": False, "closing": False, "vp": {},
             "why": "", "via": sess.get("via") or "own", "rung": sess.get("rung") or rung,
             "started": time.time()}

        def gone(*_a, k=k, bid=bid) -> None:
            k["dead"] = True
            if not k["closing"]:
                _maybe_posted(bid, "unknown — the cloud browser's connection ended while the pay guard was on")

        br.on("disconnected", gone)
        kinds[bid] = k
        return br.contexts[0]

    def launch_member(bid: str, url: str | None = None, sess: dict | None = None):
        """The business's browser on the member's own computer (Browser Link) and Playwright attached to it: its default context — the window of that business's Chrome profile there."""
        from . import browser_link
        sess = sess or take_handed(bid)
        if sess is None:
            raise connecting(bid, url)
        dev = dict(sess.get("device") or {})
        try:
            br = pw.chromium.connect_over_cdp(sess["cdp_url"], timeout=MEMBER_CONNECT_MS, **_member_cdp_kw(pw))
            if not br.contexts:
                br.close()
                raise RuntimeError("the member's browser has no window")
        except (TypeError, AttributeError) as e:
            browser_link.stop(sess["id"], "failed_connect")
            print(f"[browser] attaching to the member's computer failed in the app for {bid}: "
                  f"{type(e).__name__}: {cloud_browser.redact(e)}", flush=True)
            raise RuntimeError(f"the app could not attach to the member's computer ({type(e).__name__}) — an app "
                               "error, not the computer's: tell the member (`hcb blocked --reason cant`)") from None
        except Exception as e:
            browser_link.stop(sess["id"], "failed_connect")
            print(f"[browser] the member's computer not reached for {bid}: {cloud_browser.redact(e)}", flush=True)
            raise browser_link.Unavailable(browser_link.WORDS["no_stream"].format(
                device=dev.get("name") or "?")) from None
        k = {"kind": cloud_browser.MEMBER, "sid": sess["id"], "browser": br, "timeout_at": 0, "proxy": "",
             "captchas": None, "dead": False, "closing": False, "vp": {}, "sizes": {}, "why": "", "via": "link",
             "rung": cloud_browser.MEMBER, "device": dev, "window": dict(sess.get("window") or {}),
             "started": time.time()}

        def gone(*_a, k=k, bid=bid) -> None:
            k["dead"] = True
            b_ = _backends.get(bid)
            if b_ is not None and b_.get("sid") == k["sid"]:
                b_["dead"] = True
            if not k["closing"]:
                _maybe_posted(bid, "unknown — the link to the member's computer ended while the pay guard was on")

        br.on("disconnected", gone)
        kinds[bid] = k
        return br.contexts[0]

    def connecting(bid: str, url: str | None) -> BaseException:
        failed = member_failed(bid)
        if failed is not None:
            return failed
        recover_later(bid, who_now[0], url, new=True)
        if who_now[0] != "robot":
            return MemberConnecting(cloud_browser.WORDS["member_connecting_manual"])
        return MemberConnecting(cloud_browser.WORDS["member_connecting_cmd"].format(device=_device_name(bid)))

    def fell_back(bid: str, code: str) -> None:
        """One console line per business per cooldown: its browser runs locally (a missing key says nothing — the community edition has none; Settings and the Browser tab show it)."""
        if code in ("no_key", "off", "chosen", "auto", ""):
            return
        c = cloud_browser.cooldown(bid)
        until = c["until"] if c else time.time() + 300
        if _noted.get(bid, 0) > time.time() or bid == "_global":
            return
        _noted[bid] = until
        line = cloud_browser.fallback_line(code, until)
        _announce(bid, line)
        if code in ("auth", "credits", "wallet", "hub_auth"):
            try:
                cloud_browser.note_once(code, line)
            except Exception as e:
                print(f"[browser] fallback not notified: {e}", flush=True)

    def launch_engine(bid: str, mobile: bool) -> tuple[Any, str]:
        try:
            p = browser_engines.pick(mobile=mobile, hold=bot_hold())
        except Exception as ex:
            print(f"[browser] {bid}: no engine chosen ({type(ex).__name__}) — the shell opens", flush=True)
            return None, ""
        if p.name == "shell":
            return None, p.note
        e = None
        try:
            e = browser_engines.start(p.name, bid, size=p.size)
            if p.name == "cdp":
                br = pw.chromium.connect_over_cdp(e.ws_url, timeout=CONNECT_TIMEOUT_MS, headers=e.headers or None)
                if not br.contexts:
                    br.close()
                    raise RuntimeError("the external browser has no context")
                k: dict[str, Any] = {"kind": "local", "remote": True, "browser": br, "dead": False, "closing": False,
                                     "vp": {}}
                br.on("disconnected", lambda *_a, k=k: k.update(dead=True))
                ctx = br.contexts[0]
            else:
                ctx = pw.chromium.launch_persistent_context(str(e.profile), **browser_engines.launch_kwargs(e))
                k = {"kind": "local"}
        except Exception as ex:
            why = browser_engines.redact(cloud_browser.redact((str(ex) or type(ex).__name__).splitlines()[0]))
            browser_engines.stop(e, "failed")
            browser_engines.failed(p.name, why)
            print(f"[browser] {bid}: the {p.name} engine did not start ({why}) — the shell opens instead", flush=True)
            W = browser_engines.note_words
            return None, W("shell_instead", engine=browser_engines.label(p.name), why=W("why_failed"))
        k.update(engine=p.name, eng=e, driver=p.driver, why="", rung="local", touch=False, mobile=False)
        kinds[bid] = k
        return ctx, ""

    def drop_restored(bid: str, ctx) -> None:
        try:
            keep = next((p for p in ctx.pages if p.url == "about:blank"), None) or ctx.new_page()
            for p in [q for q in ctx.pages if q is not keep]:
                p.close()
        except Exception as e:
            print(f"[browser] {bid}: the tabs its profile restored not closed: {type(e).__name__}", flush=True)

    def launch(bid: str, profile: bool = True, url: str | None = None, rung: str | None = None,
               sess: dict | None = None) -> None:
        d = config.HOME / "browser" / bid
        d.mkdir(parents=True, exist_ok=True)
        if rung is None:
            rung, why = cloud_browser.rung_for(bid, url, wait=True)
            if url and rung != cloud_browser.MEMBER:
                member_fallback(bid, url, rung)
        else:
            why = ""
        ctx = None
        if rung == cloud_browser.MEMBER:
            ctx = launch_member(bid, url, sess)
        elif rung != "local":
            migrate_profile(bid, d)
            try:
                ctx = launch_cloud(bid, profile, rung, sess)
            except cloud_browser.CloudUnavailable as e:
                why = e.code
                fell_back(bid, e.code)
        elif why not in ("off", "chosen", "no_key", "auto", ""):
            fell_back(bid, why)
        mobile = bool(profile_of(bid).get("mobile"))
        note = ""
        if ctx is None and bid == BOT_BID:
            ctx, note = launch_engine(bid, mobile)
        if ctx is None:
            opts: dict[str, Any] = {"viewport": dict(VIEWPORT), "user_agent": desktop_ua(pw)}
            if mobile:
                try:
                    ua = (pw.devices.get(MOBILE_DEVICE) or {}).get("user_agent") or MOBILE_UA
                except Exception:
                    ua = MOBILE_UA
                opts = {**{k: (dict(v) if isinstance(v, dict) else v) for k, v in MOBILE.items()}, "user_agent": ua}
            ctx = pw.chromium.launch_persistent_context(str(d), headless=True, args=list(LAUNCH_ARGS), **opts)
            note_launched(ctx, opts["user_agent"])
            kinds[bid] = {"kind": "local", "why": why, "rung": "local", "touch": mobile, "mobile": mobile}
        if bid in stuck_closed and kinds[bid]["kind"] != cloud_browser.MEMBER:
            stuck_closed.discard(bid)
            drop_restored(bid, ctx)
        if bid in (BOT_BID,):
            ctx.route("**/*", net_route(bid))
            guarded_net.add(bid)
        ctx.on("page", lambda p, bid=bid: follow(bid, p))
        contexts[bid] = ctx
        restore_cookies(bid, ctx)
        with _pay_lock:
            pm = _pay_mode.get(bid)
            if pm is not None and pm.pop("ok", None):
                pm["stale"] = "a new browser opened"
        k = kinds[bid]
        _backends[bid] = {"kind": k["kind"], "since": time.time(), "proxy": k.get("proxy"), "why": k.get("why") or "",
                          "captchas": k.get("captchas"), "via": k.get("via") or "", "rung": k.get("rung") or "local",
                          "sid": k.get("sid"),
                          **({"device": (k.get("device") or {}).get("name") or "", "dead": False}
                             if k["kind"] == cloud_browser.MEMBER else {})}
        if bid == BOT_BID:
            _backends[bid].update(engine=k.get("engine") or ("cloud" if k["kind"] == "cloud" else "shell"),
                                  touch=bool(k.get("touch")), note=note)
        for p in live_pages(bid):
            track(bid, p)
        _state(bid, k.get("kind") or "local", opened=True)
        if note:
            _bot_event("note", note)

    def member_fallback(bid: str, url: str, rung: str) -> None:
        try:
            place, why = cloud_browser.member_place(bid, url)
            if place != "fallback" or not cloud_browser.fallback_told(url):
                return
            W = cloud_browser.WORDS
            from . import browser_link
            words = browser_link.WORDS.get(why) if why in ("off", "not_paired", "no_relay") else None
            _announce(bid, W["member_fallback"].format(site=cloud_browser.site_of(url), why=(
                words or {"offline": "it is offline", "paused": "Browser Link is paused there",
                          "denied": "you did not allow the site there",
                          "not_entitled": "this account's plan does not include Browser Link",
                          "no_psl": "this app needs repairing: its list of public suffixes did not load"}.get(why, why)),
                next=W.get(f"where_{rung}", W["where_local"])), once=True, run_id=run_now[0])
        except Exception as e:
            print(f"[browser] {bid} fallback not told: {cloud_browser.redact(e)}", flush=True)

    def vp_of(bid: str, pg) -> None:
        k = kinds.get(bid)
        if not k or k["kind"] != "cloud" or pg in k["vp"]:
            return
        try:
            pg.set_viewport_size(dict(VIEWPORT))
            k["vp"][pg] = dict(VIEWPORT)
        except Exception:
            pass

    def vsize(pg) -> dict:
        vs = pg.viewport_size
        if vs:
            return vs
        hit = vsz.get(pg)
        if hit and time.time() - hit[0] < VSIZE_S:
            return dict(hit[1])
        try:
            v = pg.evaluate("() => [innerWidth, innerHeight]")
            if v and int(v[0]) > 0 and int(v[1]) > 0:
                size = {"width": int(v[0]), "height": int(v[1])}
                vsz[pg] = (time.time(), size)
                return dict(size)
        except Exception:
            pass
        return dict(hit[1]) if hit else dict(VIEWPORT)

    def cloud_dead(bid: str) -> bool:
        """A remote browser (a cloud one, or the member's computer) whose connection ended under it."""
        k = kinds.get(bid)
        if not k or (k["kind"] not in REMOTE_KINDS and not k.get("remote")):
            return False
        if k["kind"] == cloud_browser.MEMBER and (bid in _handed or member_link_dead(bid)):
            return True
        try:
            return bool(k["dead"]) or not k["browser"].is_connected()
        except Exception:
            return True

    def rung_of(bid: str) -> str:
        return (kinds.get(bid) or {}).get("rung") or "local"

    def climb(bid: str, rung: str, url: str | None = None) -> None:
        was = rung_of(bid) if bid in contexts else None
        if rung == cloud_browser.MEMBER:
            sess = take_handed(bid)
            if sess is None:
                raise connecting(bid, url)
        elif rung != "local":
            sess = cloud_browser.start(bid, initiator=who_now[0], rung=rung, cls=cls_now[0],
                                       profile=(kinds.get(bid) or {}).get("kind") != "cloud")
        else:
            sess = None
        if sess and sess.get("renewed"):
            (kinds.get(bid) or {})["stopped"] = True
        away = was is not None and place_of(was) != place_of(rung)
        try:
            if away:
                park_place(bid, "moved")
                _switches[bid] = _switches.get(bid, 0) + 1
            else:
                close(bid, why="moved")
        except Exception as e:
            print(f"[browser] {bid} not closed before its move: {cloud_browser.redact(e)}", flush=True)
        launch(bid, rung=rung, sess=sess, url=url)
        if away:
            unpark_place(bid)

    def climbed(bid: str, urls: list[str], was: str, rung: str, label: str) -> None:
        now_on = rung_of(bid)
        if now_on != rung and (rung not in RUNG_RANK or now_on not in RUNG_RANK or RUNG_RANK[now_on] < RUNG_RANK[rung]):
            return
        if not [u for u in urls if cloud_browser.site_told(u, rung)]:
            return
        W = cloud_browser.WORDS
        _announce(bid, W["climbed"].format(site=label, where=W[f"where_{was}"], next=W[f"where_{rung}"],
                                           days=cloud_browser.SITE_DAYS), once=True, run_id=run_now[0])

    def place_of(rung: str | None) -> str:
        """Where a rung's browser runs: the member's own computer, or HyperC's side (this machine, the cloud)."""
        return cloud_browser.MEMBER if rung == cloud_browser.MEMBER else "hyperc"

    def target(bid: str, url: str, was: str) -> str:
        if was == cloud_browser.MEMBER and stays_on_member(bid, url):
            return was
        need, _why = cloud_browser.rung_for(bid, url, wait=True)
        if need == cloud_browser.MEMBER or was == cloud_browser.MEMBER:
            return need
        return need if RUNG_RANK.get(need, 0) > RUNG_RANK.get(was, 0) else was

    def page_for(bid: str, url: str | None = None):
        if bid in _forgotten:
            raise RuntimeError("this business was deleted")
        cur = pages.get(bid) if bid in contexts else None
        if cur is not None and not cur.is_closed():
            try:
                cur.wait_for_timeout(0)
            except Exception:
                pass
        if bid in contexts and rung_of(bid) == cloud_browser.MEMBER and cloud_dead(bid):
            if handed(bid):
                reopen(bid, "dropped")
            else:
                member_left(bid, url)
        if url and bid in contexts and bid not in _pay_mode and not cloud_dead(bid):
            was = rung_of(bid)
            need = target(bid, url, was)
            if need != was:
                try:
                    climb(bid, need, url)
                except cloud_browser.CloudUnavailable as e:
                    fell_back(bid, e.code)
                else:
                    climbed(bid, [url], was, need, cloud_browser.site_of(url) or url)
        if bid in contexts and cloud_dead(bid):
            reopen(bid, "dropped")
        k = kinds.get(bid) or {}
        if (bid in contexts and k.get("kind") == "cloud" and bid in _pay_mode and bid not in routed
                and k["timeout_at"] - time.time() < cloud_browser.PAY_RENEW_S):
            reopen(bid, "renewed")
        if bid not in contexts:
            p = _parked.get(bid)
            if p and not url and time.time() - p["at"] < PARKED_S:
                launch(bid, rung=p["rung"] if p["rung"] != "local" else None)
                unpark(bid)
            else:
                _parked.pop(bid, None)
                launch(bid, url=url, rung=cloud_browser.MEMBER if not url and handed(bid) else None)
                unpark_place(bid)
        elif (bid, place_of(rung_of(bid))) in _left or bid in _parked:
            if url:
                _left.pop((bid, place_of(rung_of(bid))), None)
                _parked.pop(bid, None)
                if lost_now.pop(bid, None):
                    lost(bid)
            elif (bid, place_of(rung_of(bid))) in _left:
                unpark_place(bid)
            else:
                unpark(bid)
        cur = pages.get(bid)
        gone = closed_cur.get(bid) or (cur if cur is not None and cur.is_closed() else None)
        if gone is not None or cur is None or not ours(bid, cur):
            live = live_pages(bid)
            if cur is None or cur.is_closed() or not ours(bid, cur):
                cur = (successor(bid, gone) if gone is not None else None) or (
                    live[-1] if live else (spare(bid) or new_page(bid)))
                pages[bid] = cur
            closed_cur.pop(bid, None)
            front(bid, cur)
            if gone is not None:
                back = opener_of(bid, gone)
                back = back if back is cur else None
                tab_closed(bid, back, bool(live))
        track(bid, pages[bid])
        note_stack(bid)
        note_member(bid)
        vp_of(bid, pages[bid])
        return pages[bid]

    def tab_closed(bid: str, back, kept: bool) -> None:
        if bid == BOT_BID:
            return
        W = cloud_browser.WORDS
        if back is not None:
            said = W["popup_closed"].format(url=back.url)

            def refusal(cmd: str) -> str:
                return W["popup_closed_cmd"].format(url=back.url, cmd=cmd)
        else:
            where = W["tab_closed_member"].format(device=_device_name(bid)) if on_member(bid) else ""
            now = W["tab_closed_other"].format(url=pages[bid].url) if kept else W["tab_closed_new"]
            said = W["tab_closed"].format(where=where, now=now)

            def refusal(cmd: str) -> str:
                return W["tab_closed_cmd"].format(where=where, now=now, cmd=cmd)
        if who_now[0] == "robot" and cmd_now[0] in BLIND_CMDS:
            raise Temporary(refusal(cmd_now[0]))
        told.setdefault(bid, []).append(said)
        if who_now[0] != "robot":
            cur_gone[bid] = (said, refusal)

    def opener_of(bid: str, gone):
        """The page that was current when the closed popup `gone` took over (`came_from`), or its own opener's, while it is still open and the robots' — else None."""
        p, n = came_from.get(gone), 0
        while p is not None and n < 8 and (p.is_closed() or not ours(bid, p)):
            p, n = came_from.get(p), n + 1
        if p is None or p.is_closed() or not ours(bid, p) or bid not in contexts or p not in contexts[bid].pages:
            return None
        return p

    def note_member(bid: str) -> None:
        """The robots' tabs on the member's computer, by target id, for the watchdog (another thread): it closes them when a command's page never answers."""
        if on_member(bid):
            _member_tabs[bid] = ([tid_of(bid, p) for p in live_pages(bid)], theirs(bid) <= 0)

    def front(bid: str, pg) -> None:
        if (kinds.get(bid) or {}).get("kind") == cloud_browser.MEMBER:
            if not may_front(bid):
                unfronted[bid] = pg
                return
            unfronted.pop(bid, None)
            try:
                pg.bring_to_front()
            except Exception:
                pass

    def behind(bid: str, pg) -> None:
        if theirs(bid) <= 0 and unfronted.get(bid) is not pg:
            return
        if chrome_blank(bid, pg):
            hidden = True
        else:
            try:
                hidden = pg.wait_for_function("() => document.visibilityState", polling=100,
                                              timeout=NAV_PROBE_MS).json_value() == "hidden"
            except Exception:
                return
        if not hidden:
            unfronted.pop(bid, None)
            return
        if not may_front(bid):
            raise waits_front(bid)
        front(bid, pg)

    def in_page(bid: str, pg):
        """The page that fetches the app's own account reads itself (a cloud browser's, the member's computer's), else None."""
        return pg if (kinds.get(bid) or {}).get("kind") in REMOTE_KINDS else None

    def size_of(bid: str, pg) -> dict:
        k = kinds.get(bid) or {}
        if k.get("kind") != cloud_browser.MEMBER:
            return vsize(pg)
        hit = k["sizes"].get(pg)
        if hit and time.time() - hit[0] < SIZE_TTL_S:
            return hit[1]
        if chrome_blank(bid, pg):
            size = blank_view(bid, pg)[0]
        else:
            try:
                v = pg.evaluate("() => [innerWidth, innerHeight]")
                size = {"width": int(v[0]), "height": int(v[1])}
                if size["width"] <= 0 or size["height"] <= 0:
                    raise ValueError("no size")
            except Exception:
                size = window_size(bid)
        k["sizes"][pg] = (time.time(), size)
        return size

    def window_size(bid: str) -> dict:
        w = (kinds.get(bid) or {}).get("window") or {}
        return {"width": int(w.get("width") or VIEWPORT["width"]), "height": int(w.get("height") or
                                                                                  VIEWPORT["height"])}

    def title_of(pg, bid: str = "") -> str:
        if bid and chrome_blank(bid, pg):
            return ""
        try:
            return pg.title()
        except Exception:
            return ""

    def chrome_blank(bid: str, pg) -> bool:
        if not on_member(bid):
            return False
        try:
            if not _blank_url(pg.url):
                return False
            return pg in left_first or pg.opener() is None and came_from.get(pg) is None
        except Exception:
            return False

    def blank_view(bid: str, pg, shots: tuple = ()) -> tuple[dict, list[bytes]]:
        cdp = pg.context.new_cdp_session(pg)
        try:
            m = cdp.send("Page.getLayoutMetrics") or {}
            v = m.get("cssLayoutViewport") or m.get("layoutViewport") or {}
            size = {"width": int(v.get("clientWidth") or 0), "height": int(v.get("clientHeight") or 0)}
            data = [base64.b64decode(cdp.send("Page.captureScreenshot", dict(s))["data"]) for s in shots]
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
        if size["width"] <= 0 or size["height"] <= 0:
            size = window_size(bid)
        return size, data

    def cast_stop(bid: str) -> None:
        c = casts.pop(bid, None)
        with _cv:
            _casting.discard(bid)
        if c:
            try:
                c[1].send("Page.stopScreencast")
                c[1].detach()
            except Exception:
                pass

    def cast_start(bid: str) -> None:
        pg = page_for(bid)
        cur = casts.get(bid)
        if cur and cur[0] is pg and not pg.is_closed():
            return
        cast_stop(bid)
        cdp = pg.context.new_cdp_session(pg)

        def on_frame(p, bid=bid, pg=pg, cdp=cdp):
            try:
                cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]})
            except Exception:
                pass
            md = p.get("metadata") or {}
            dw, dh = int(md.get("deviceWidth") or 0), int(md.get("deviceHeight") or 0)
            if dw > 0 and dh > 0 and pg in vsz:
                vsz[pg] = (time.time(), {"width": dw, "height": dh})
            _publish(bid, base64.b64decode(p["data"]), dw or None, dh or None, pg.url, titles.get(bid), "screencast")

        cdp.on("Page.screencastFrame", on_frame)
        vw = size_of(bid, pg)
        nth = LIVE_NTH_CLOUD if (kinds.get(bid) or {}).get("kind") == "cloud" else LIVE_NTH
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": JPEG_QUALITY, "maxWidth": vw["width"],
                                          "maxHeight": vw["height"], "everyNthFrame": nth})
        casts[bid] = (pg, cdp)
        titles[bid] = title_of(pg, bid)
        _cast_failed.pop(bid, None)
        with _cv:
            _casting.add(bid)
        try:
            snap(bid)
        except Exception:
            pass

    def snap(bid: str) -> dict:
        pg = page_for(bid)
        if chrome_blank(bid, pg):
            vw, (jpeg,) = blank_view(bid, pg, ({"format": "jpeg", "quality": JPEG_QUALITY},))
        else:
            vw = size_of(bid, pg)
            jpeg = None
        titles[bid] = title_of(pg, bid)
        f = _publish(bid, jpeg or pg.screenshot(type="jpeg", quality=JPEG_QUALITY), vw["width"], vw["height"],
                     pg.url, titles[bid], "screenshot")
        return {k: v for k, v in f.items() if k != "jpeg"}

    def save_session(bid: str) -> None:
        ctx = contexts.get(bid)
        soon.pop(bid, None)
        if ctx is None or bid in _forgotten or cloud_dead(bid) or \
                (kinds.get(bid) or {}).get("kind") == cloud_browser.MEMBER:
            return
        cf, af = cookie_files(bid)
        if cf is None and af is None:
            return
        try:
            now = time.time()
            every = [c for c in ctx.cookies() if _live_cookie(c, now)]
            sess = [c for c in every if c.get("expires", -1) in (-1, None) or c["expires"] < 0]
            data = (json.dumps(sess), json.dumps(every if af is not None else []))
            if written.get(bid) == data and cf.exists() == bool(sess) and (af is None or af.exists() == bool(every)):
                return
            for f, cookies, text in ((cf, sess, data[0]), (af, every, data[1])):
                if f is None:
                    continue
                if cookies:
                    tmp = f.with_name(f.name + ".tmp")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "w") as fh:
                        fh.write(text)
                    os.replace(tmp, f)
                else:
                    f.unlink(missing_ok=True)
            written[bid] = data
        except Exception as e:
            print(f"[browser] session cookies not saved for {bid}: {cloud_browser.redact(e)}", flush=True)

    def guard(bid: str) -> None:
        if bid not in contexts:
            return
        cur = based.get(bid)
        if bid in _site_guard or bid in _pay_mode:
            pat = guard_pattern(bid)
            if cur is None or cur[0].pattern != pat.pattern:
                if cur is not None:
                    try:
                        contexts[bid].unroute(cur[0], cur[1])
                    except Exception:
                        pass
                fn = _guard_route(bid)
                contexts[bid].route(pat, fn)
                based[bid] = (pat, fn)
        elif cur is not None:
            based.pop(bid, None)
            try:
                contexts[bid].unroute(cur[0], cur[1])
            except Exception:
                pass
        on = bid in _pay_mode
        if on and bid not in routed:
            fn = _guard_route(bid)
            contexts[bid].route("**/*", fn)
            routed[bid] = fn
        elif not on:
            pay_off(bid)

    def market_eval(bid: str, pg) -> None:
        with _pay_lock:
            hosts = [h for h in ((_site_guard.get(bid) or {}).get("host"), (_pay_mode.get(bid) or {}).get("host"))
                     if h]
        if not hosts:
            return
        try:
            seen_hosts = {host_of(pg.url), host_of(str(pg.evaluate("() => String(self.origin)") or ""))}
        except Exception:
            raise Temporary("the page is loading: run `eval` again in a moment (nothing to fix in your command)") \
                from None
        for h in hosts:
            if any(x and near_site(x, h) for x in seen_hosts):
                raise ValueError(EVAL_MARKET.format(host=h))

    def pay_off(bid: str) -> None:
        fn = routed.pop(bid, None)
        if fn is None:
            return
        try:
            contexts[bid].unroute("**/*", fn)
        except Exception:
            pass
        spent[bid] = time.time()

    def attrs_of(el) -> dict:
        return el.evaluate("e => ({autocomplete: e.getAttribute('autocomplete') || '', name: e.getAttribute('name') "
                           "|| '', id: e.id || '', href: e.ownerDocument.location.href})")

    def no_card(el) -> None:
        why = card_field(attrs_of(el))
        if why:
            raise ValueError(CARD_REFUSAL.format(why=why))

    def no_processor(pg, cmd: str) -> None:
        """A robot never acts on a payment processor's page it reached (a link, a redirect): no click, key, typing or script there — reading it, going back or opening another page stay."""
        if cmd in ("click", "mouse", "press", "key", "keys", "type", "eval", "drag"):
            h_ = host_of(pg.url)
            if payment_host(h_):
                raise ValueError(f"refused: the page is a payment processor's ({h_}) — a robot never acts on one (a "
                                 "payment is the member's): go back or open another page, or tell the member")

    def no_card_focus(pg) -> None:
        """A robot's key press: never into a card field (a digit at a time is still card data)."""
        el = focused_element(pg)
        if el is not None:
            no_card(el)

    def no_card_page(pg) -> None:
        """A robot's `eval`: never on a page with a card field or a payment processor's frame (a script could fill one in)."""
        for fr in pg.frames:
            h_ = host_of(fr.url)
            if payment_host(h_):
                raise ValueError(f"refused: the page holds a payment processor's frame ({h_}) — a robot never "
                                 "evaluates JavaScript there; read the page with `hcb browser text` or `elements`")
        try:
            card = pg.evaluate(CARD_PAGE_JS, [sorted(CARD_AUTOCOMPLETE), CARD_NAME_RE.pattern])
        except Exception:
            card = True
        if card:
            raise ValueError("refused: the page holds card fields — a robot never evaluates JavaScript on it; read it "
                             "with `hcb browser text` or `elements`")

    def dots(el) -> None:
        try:
            el.evaluate("e => { e.style.setProperty('-webkit-text-security', 'disc', 'important'); "
                        "e.setAttribute('data-hcb-masked', '1'); }")
        except Exception:
            pass

    def close(bid: str, keep_session: bool = True, why: str = "closed", sync_stop: bool = False,
              end_link: bool = True) -> bool:
        cast_stop(bid)
        guarded = bid in routed or bid in based or bid in _pay_mode
        routed.pop(bid, None)
        based.pop(bid, None)
        if bid in contexts and on_member(bid):
            leave(bid, why)
        if bid in contexts:
            if keep_session:
                save_session(bid)
            ctx = contexts.pop(bid)
            k = kinds.get(bid) or {}
            if k.get("kind") == "cloud":
                if (guarded and not k.get("dead")) or sync_stop:
                    try:
                        k["stopped"] = cloud_browser.stop(k.get("sid"), why)
                    except Exception as e:
                        print(f"[browser] cloud stop not recorded for {bid}: {cloud_browser.redact(e)}", flush=True)
                        k["stopped"] = False
                    _close_log.append((bid, "stop"))
                    if guarded and not k["stopped"] and not k.get("dead"):
                        _maybe_posted(bid, "unknown — the cloud browser could not be stopped before it closed")
                k["closing"] = True
            elif k.get("kind") == cloud_browser.MEMBER:
                k["closing"] = True
                if guarded and bid in _pay_mode and not k.get("dead"):
                    _maybe_posted(bid, "unknown — the member's computer was detached while the pay guard was on")
                if end_link:
                    end_member(k, why)
            try:
                if k.get("kind") in REMOTE_KINDS:
                    _close_log.append((bid, "disconnect"))
                    k["browser"].close()
                elif k.get("remote"):
                    k["closing"] = True
                    k["browser"].close()
                else:
                    ctx.close()
            except Exception:
                pass
            del _close_log[:-50]
        k = kinds.pop(bid, None) or {}
        if k.get("eng") is not None:
            browser_engines.stop(k["eng"], why)
        if k.get("kind") == "cloud" and not k.get("stopped"):
            cloud_browser.stop_async(k.get("sid"), why)
        for p in stacks.pop(bid, None) or []:
            openers.pop(p, None)
            net_s.pop(p, None)
            vsz.pop(p, None)
        guarded_net.discard(bid)
        _stack_meta.pop(bid, None)
        closed_cur.pop(bid, None)
        if k.get("kind") == cloud_browser.MEMBER and end_link and bid not in contexts:
            end_member(k, why)
        if _backends.pop(bid, None) is not None and bid not in _forgotten and bid != "_global":
            try:
                _state(bid, why, opened=False)
            except Exception:
                pass
        seen.pop(bid, None)
        seen_ids.pop(bid, None)
        unfronted.pop(bid, None)
        _page_url.pop(bid, None)
        _member_tabs.pop(bid, None)
        reloaded.pop(bid, None)
        refreshed.discard(bid)
        spent.pop(bid, None)
        pages.pop(bid, None)
        _own.pop(bid, None)
        titles.pop(bid, None)
        written.pop(bid, None)
        soon.pop(bid, None)
        _cast_failed.pop(bid, None)
        with _cv:
            f = _frames.get(bid)
            if f is not None and f.get("jpeg") is not None:
                _frames[bid] = {**f, "jpeg": None}
        return bool(k.get("stopped"))

    def park(bid: str, why: str) -> None:
        remember(bid)
        urls, cur = seen.get(bid) or ([], 0)
        tabs = [u for u in urls if re.match(r"^https?://", u or "", re.I)][:8]
        if tabs:
            _parked[bid] = {"tabs": tabs, "cur": min(cur, len(tabs) - 1), "rung": rung_of(bid), "at": time.time()}
        close(bid, why=why)

    def unpark(bid: str) -> None:
        """The business's first command after its leased browser went back: its tabs again on the new browser."""
        p = _parked.pop(bid, None)
        if not p or bid not in contexts:
            return
        opened, loaded = [], ""
        try:
            for j, u in enumerate(p["tabs"]):
                live = live_pages(bid)
                pg = live[0] if j == 0 and live else new_page(bid)
                vp_of(bid, pg)
                try:
                    pg.goto(_reload_url(u), wait_until="domcontentloaded" if j == p["cur"] else "commit", timeout=30000)
                    if j == p["cur"]:
                        loaded = pg.url
                except Exception:
                    pass
                opened.append(pg)
        except Exception:
            if not opened:
                keep_tabs(bid, p["tabs"], p["cur"], p.get("since") or p["at"])
                raise
            loaded = ""
        if opened:
            pages[bid] = opened[min(p["cur"], len(opened) - 1)]
            front(bid, pages[bid])
        reloaded[bid] = time.time()
        if lost_now.pop(bid, None):
            lost(bid, loaded)

    def end_member(k: dict, why: str) -> None:
        try:
            from . import browser_link
            browser_link.stop(k.get("sid") or "", why)
        except Exception as e:
            print(f"[browser] the member's link not ended: {cloud_browser.redact(e)}", flush=True)

    def leave(bid: str, why: str) -> None:
        """The business's browser leaves its place: the robots' tabs there kept for that place (`_left`) — on the member's computer with their target ids (`ids`, `cur_id`), by which `take_again` knows them."""
        remember(bid)
        urls, cur = seen.get(bid) or ([], 0)
        tabs = [u for u in urls if re.match(r"^https?://", u or "", re.I)][:8]
        ids, cur_id = seen_ids.get(bid) or ([], "") if on_member(bid) else ([], "")
        ids = [i for i in ids if i]
        if tabs or ids:
            _left[(bid, place_of(rung_of(bid)))] = {"tabs": tabs, "cur": max(0, min(cur, len(tabs) - 1)),
                                                    "ids": ids, "cur_id": cur_id,
                                                    "rung": rung_of(bid), "at": time.time(), "why": why}

    def park_place(bid: str, why: str) -> None:
        leave(bid, why)
        close(bid, why=why)

    def take_again(bid: str, ids: list[str], cur_id: str, urls: list[str]):
        want = [i for i in ids if i]
        if not want:
            return None, False
        every = [x for x in contexts[bid].pages if not x.is_closed()]
        every.sort(key=lambda x: 0 if x.url in urls else 1)
        taken: dict[str, Any] = {}
        for x in every:
            if len(taken) == len(set(want)):
                break
            t = tid_of(bid, x, probe=False)
            if t and t in want and t not in taken:
                taken[t] = adopt(bid, x)
        if not taken:
            return None, False
        for i in want:
            if i in taken:
                track(bid, taken[i])
        if cur_id and cur_id in taken:
            return taken[cur_id], False
        return next(taken[i] for i in reversed(want) if i in taken), bool(cur_id)

    def lost(bid: str, url: str = "") -> None:
        told.setdefault(bid, []).append(cloud_browser.WORDS["member_tab_lost"].format(
            device=_device_name(bid), again=f" at {url}" if url else ""))

    def lost_cur(bid: str, cur) -> None:
        said = cloud_browser.WORDS["member_tab_lost_cur"].format(device=_device_name(bid), url=cur.url)
        told.setdefault(bid, []).append(said)
        reloaded[bid] = time.time()
        blind_why[bid] = said

    def unpark_place(bid: str) -> None:
        if bid not in contexts:
            return
        p = _left.pop((bid, place_of(rung_of(bid))), None)
        if not p:
            return
        if on_member(bid):
            cur, gone_cur = take_again(bid, p.get("ids") or [], p.get("cur_id") or "", p["tabs"])
            if cur is not None:
                pages[bid] = cur
                front(bid, cur)
                if gone_cur:
                    lost_cur(bid, cur)
                return
            if p.get("ids"):
                lost_now[bid] = True
        if time.time() - p["at"] > PARKED_S or not p["tabs"]:
            if lost_now.pop(bid, None):
                lost(bid)
            return
        ctx = contexts[bid]
        have = [x for x in ctx.pages if not x.is_closed() and re.match(r"^https?://", x.url or "", re.I)]
        if have and not on_member(bid):
            want = p["tabs"][p["cur"]]
            pages[bid] = next((x for x in have if x.url == want), have[-1])
            front(bid, pages[bid])
            return
        _parked[bid] = {**p, "at": time.time(), "since": p["at"]}
        unpark(bid)

    def keep_tabs(bid: str, tabs: list[str], cur: int, at: float) -> None:
        if on_member(bid):
            _left[(bid, cloud_browser.MEMBER)] = {"tabs": tabs, "cur": cur, "ids": [], "cur_id": "",
                                                  "rung": cloud_browser.MEMBER, "at": at, "why": "kept"}
        else:
            _parked[bid] = {"tabs": tabs, "cur": cur, "rung": rung_of(bid), "at": at}

    def remember(bid: str) -> None:
        """Its tabs' URLs and the current one (Playwright's cached URLs — no round trip): what a new cloud session reopens when the old one ends (a drop forgets its pages before anyone can ask them)."""
        ctx = contexts.get(bid)
        if ctx is None:
            return
        try:
            live = live_pages(bid)
            if not live and cloud_dead(bid):
                return
            cur = next((i for i, p in enumerate(live) if p is pages.get(bid)), len(live) - 1)
            seen[bid] = ([p.url for p in live], max(cur, 0))
            if live:
                _page_url[bid] = live[max(cur, 0)].url
            if on_member(bid):
                pg = closed_cur.get(bid) or pages.get(bid)
                if pg is not None and pg in live and not cloud_dead(bid):
                    tid_of(bid, pg)
                seen_ids[bid] = ([tids.get(p) or "" for p in live], (tids.get(pg) or "") if pg is not None else "")
        except Exception:
            pass

    def reopen(bid: str, why: str) -> None:
        was_cloud = (kinds.get(bid) or {}).get("kind") == "cloud"
        was_rung = rung_of(bid)
        dev = ((kinds.get(bid) or {}).get("device") or {}).get("name") or "?"
        if not cloud_dead(bid):
            remember(bid)
        urls, cur = seen.get(bid) or ([], 0)
        tabs = [(i, u) for i, u in enumerate(urls) if re.match(r"^https?://", u or "", re.I)][:8]
        current = next((j for j, (i, _) in enumerate(tabs) if i == cur), 0)
        if was_rung == cloud_browser.MEMBER:
            if reopen_member(bid, tabs, current, seen_ids.get(bid) or ([], "")):
                return
        else:
            sess = cloud_browser.renew(bid) if why == "renewed" and cloud_browser.leased(bid) else None
            if sess is not None:
                (kinds.get(bid) or {})["stopped"] = True
                close(bid, keep_session=True, why=why)
                launch(bid, rung=was_rung, sess=sess)
            else:
                stopped = close(bid, keep_session=(why == "renewed"), why=why, sync_stop=True)
                launch(bid, profile=stopped or not was_cloud, rung=was_rung if was_cloud else None)
        reopen_tabs(bid, tabs, current)
        W = cloud_browser.WORDS
        _announce(bid, W["member_dropped"].format(device=dev) if was_rung == cloud_browser.MEMBER else
                  W[why] if why in ("renewed", "dropped") else W["dropped"])

    def reopen_member(bid: str, tabs: list, current: int, ids: tuple[list[str], str]) -> bool:
        k = kinds.get(bid) or {}
        sid, dev = k.get("sid") or "", (k.get("device") or {}).get("name") or ""
        sess = take_handed(bid)
        if sess is None:
            member_left(bid, None)
            raise Temporary(cloud_browser.WORDS["member_reconnecting"].format(device=dev or "?"))
        close(bid, keep_session=False, why="dropped", end_link=sess.get("id") != sid)
        launch(bid, rung=cloud_browser.MEMBER, sess=sess)
        _left.pop((bid, cloud_browser.MEMBER), None)
        guard(bid)
        cur, gone_cur = take_again(bid, ids[0], ids[1], [u for _, u in tabs])
        if cur is None:
            if any(ids[0]):
                lost_now[bid] = True
            return False
        pages[bid] = cur
        front(bid, pages[bid])
        if gone_cur:
            lost_cur(bid, cur)
        _announce(bid, cloud_browser.WORDS["member_dropped"].format(device=dev or "?"))
        return True

    def member_left(bid: str, url: str | None, cmd: str = "", manual: bool = False) -> None:
        take_handed(bid)
        manual = manual or who_now[0] != "robot"
        poll = (cmd or cmd_now[0]) in ("cast", "snap")
        W = cloud_browser.WORDS
        dev = ((kinds.get(bid) or {}).get("device") or {}).get("name") or "?"
        during = f" before `{cmd}` finished" if cmd else ""
        lock = member_lock(bid)
        started = True
        if lock.acquire(blocking=False):
            try:
                cur = url or page_url(bid)
                need = member_target(bid, cur)
                if need != cloud_browser.MEMBER:
                    if url:
                        try:
                            climb(bid, need, url)
                        except cloud_browser.CloudUnavailable as e:
                            fell_back(bid, e.code)
                            climb(bid, "local", url)
                        member_fallback(bid, url, rung_of(bid))
                        return
                    park_place(bid, "moved")
                    site = cloud_browser.site_of(cur) if cur else ""
                    raise Temporary(W["member_moved_manual"] if manual else W["member_moved_cmd"].format(
                        device=dev, during=during, site=site or "its page", url=_http(cur) or "URL"))
            finally:
                lock.release()
            started = recover_later(bid, "member" if manual else "robot", new=not poll)
        if not started and not member_dropped(bid):
            failed = member_failed(bid)
            if failed is not None:
                raise failed
            if manual:
                raise Temporary(W["member_ended_manual"].format(device=dev))
        raise Temporary(W["member_reconnecting_manual"] if manual else
                        W["member_reconnecting_cmd"].format(device=dev, during=during))

    def reopen_tabs(bid: str, tabs: list, current: int) -> None:
        """A new browser's tabs: those of the one it replaces, the same one current, the guard routes in place before any page loads; the robot's next input waits for a look at the page (`reloaded`)."""
        guard(bid)
        opened, loaded = [], ""
        try:
            for j, (_, u) in enumerate(tabs):
                live = live_pages(bid)
                p = live[0] if j == 0 and live else new_page(bid)
                vp_of(bid, p)
                try:
                    p.goto(_reload_url(u), wait_until="domcontentloaded" if j == current else "commit", timeout=30000)
                    if j == current:
                        loaded = p.url
                except Exception:
                    pass
                opened.append(p)
        except Exception:
            if not opened and tabs:
                keep_tabs(bid, [u for _, u in tabs], min(current, len(tabs) - 1), time.time())
                raise
            loaded = ""
        if lost_now.pop(bid, None):
            lost(bid, loaded)
        if opened:
            pages[bid] = opened[min(current, len(opened) - 1)]
            front(bid, pages[bid])
            for p in [p for p in live_pages(bid) if p not in opened and p.url == "about:blank"]:
                try:
                    p.close()
                except Exception:
                    pass
        reloaded[bid] = time.time()

    def refresh(bid: str) -> None:
        spent.pop(bid, None)
        old = live_pages(bid) if bid in contexts else []
        if not old:
            return
        vp = (kinds.get(bid) or {}).get("vp")
        cur = pages.get(bid)
        opened: list = []
        try:
            for p in old:
                n = new_page(bid)
                opened.append(n)
                k_ = kinds.get(bid) or {}
                try:
                    if k_.get("kind") != cloud_browser.MEMBER and not k_.get("engine"):
                        n.set_viewport_size(p.viewport_size or dict(VIEWPORT))
                    if vp is not None:
                        vp[n] = n.viewport_size
                    if re.match(r"^https?://", p.url or "", re.I):
                        n.goto(_reload_url(p.url), wait_until="domcontentloaded" if p is cur else "commit",
                               timeout=30000)
                except Exception:
                    pass
        except Exception:
            for n in opened:
                try:
                    n.close()
                except Exception:
                    pass
                if vp is not None:
                    vp.pop(n, None)
            if cur is not None:
                pages[bid] = cur
            if closed_cur.get(bid) in opened:
                closed_cur.pop(bid, None)
            raise
        for p in old:
            try:
                p.close()
            except Exception:
                pass
            if vp is not None:
                vp.pop(p, None)
        pages[bid] = next((n for p, n in zip(old, opened) if p is cur), opened[-1])
        closed_cur.pop(bid, None)
        reloaded[bid] = time.time()
        refreshed.add(bid)
        remember(bid)

    def run_over(bid: str, now: float) -> bool:
        k, ended = kinds.get(bid) or {}, _run_ended.get(bid, 0)
        return k.get("kind") == "local" and not k.get("script") and k.get("eng") is None and not k.get("remote") and \
            bid != BOT_BID and \
            ended > last_cmd.get(bid, now) and now - max(ended, _last_use.get(bid, 0)) > LOCAL_RELEASE_S and \
            bid not in casts and bid not in _control and bid not in _pay_mode and not pinned(bid) and \
            not robot_used(bid, IDLE_CLOSE) and not awaited(bid)

    def pumped() -> list[str]:
        return [b_ for b_ in based if on_member(b_) and b_ in contexts]

    def pump_page(bid: str):
        p = pages.get(bid)
        if p is not None and not p.is_closed():
            return p
        return next((x for x in contexts[bid].pages if not x.is_closed()), None) \
            if bid in contexts and on_member(bid) else None

    def maintain() -> None:
        now = time.time()
        for bid in list(casts):
            _mark(bid, "live view")
            if now - _viewers.get(bid, 0) > VIEWER_TTL:
                cast_stop(bid)
                continue
            pg = pages.get(bid)
            if pg is None or pg.is_closed() or casts[bid][0] is not pg:
                was_, (who_now[0], cmd_now[0]) = (who_now[0], cmd_now[0]), ("member", "cast")
                try:
                    cast_start(bid)
                except Exception:
                    cast_stop(bid)
                finally:
                    who_now[0], cmd_now[0] = was_
        for bid in [b_ for b_ in routed if b_ not in _pay_mode]:
            _mark(bid, "upkeep")
            pay_off(bid)
        if now - last["sweep"] > SWEEP_S:
            last["sweep"] = now
            for bid in list(_control):
                control(bid)
            for bid in [b_ for b_ in contexts if (kinds.get(b_) or {}).get("eng") is not None]:
                _mark(bid, "upkeep")
                bad = browser_engines.health(kinds[bid]["eng"])
                if bad:
                    print(f"[browser] {bid}: {bad} — closed", flush=True)
                    close(bid, keep_session=False, why="engine")
            for bid in list(contexts):
                _mark(bid, "upkeep")
                rel = cloud_browser.idle_release(bid) if (kinds.get(bid) or {}).get("kind") == "cloud" else None
                if rel is not None:
                    idle = now - last_cmd.get(bid, now)
                    ended = _run_ended.get(bid, 0) > last_cmd.get(bid, now) and \
                        now - _run_ended.get(bid, 0) > RUN_END_RELEASE_S
                    if bid not in _control and bid not in _pay_mode and not pinned(bid) and (idle > rel or ended):
                        park(bid, "idle")
                        _run_ended.pop(bid, None)
                        continue
                    if _run_ended.get(bid, 0) > last_cmd.get(bid, now):
                        continue
                elif run_over(bid, now):
                    close(bid, why="idle")
                    _run_ended.pop(bid, None)
                    continue
                elif bid not in casts and now - _last_use.get(bid, now) > \
                        (BOT_IDLE_CLOSE if bid == BOT_BID else IDLE_CLOSE) and bid not in _control:
                    close(bid, why="idle")
                    continue
                if bid in spent and bid not in casts and bid not in _control and bid not in _pay_mode and \
                        not pinned(bid) and not cloud_dead(bid) and now - last_cmd.get(bid, 0) > cloud_browser.QUIET_S \
                        and not robot_used(bid, 120):
                    try:
                        refresh(bid)
                    except Exception as e:
                        print(f"[browser] {bid} not refreshed after its pay robot: {cloud_browser.redact(e)}",
                              flush=True)
            for bid, k in list(kinds.items()):
                if k.get("kind") != "cloud" or bid not in contexts:
                    continue
                _mark(bid, "upkeep")
                try:
                    left = k["timeout_at"] - now
                    length = max(k["timeout_at"] - k.get("started", k["timeout_at"] - 3600), 60)
                    early = cloud_browser.RENEW_EARLY_S * min(1.0, length / 3600)
                    before = cloud_browser.RENEW_BEFORE_S * min(1.0, length / 1200)
                    member = _control.get(bid) or {}
                    quiet = now - max(last_cmd.get(bid, 0), member.get("last_input") or 0) > cloud_browser.QUIET_S
                    if cloud_dead(bid):
                        if bid in casts:
                            reopen(bid, "dropped")
                    elif bid in _pay_mode:
                        pass
                    elif left < early and bid not in casts and not member and not pinned(bid) and \
                            now - _last_use.get(bid, now) > IDLE_CLOSE / 2:
                        close(bid, why="idle")
                    elif left < before or (left < early and quiet):
                        reopen(bid, "renewed")
                except Exception as e:
                    print(f"[browser] cloud browser not replaced for {bid}: {cloud_browser.redact(e)}", flush=True)
            cloud_browser.sweep_async({k["sid"] for k in kinds.values() if k.get("kind") == "cloud"})
        for bid, at in list(soon.items()):
            if now - at >= PERSIST_AFTER:
                _mark(bid, "upkeep")
                save_session(bid)
        if now - last["persist"] > PERSIST_EVERY:
            last["persist"] = now
            for bid in list(contexts):
                _mark(bid, "upkeep")
                save_session(bid)
        netted = [b_ for b_ in guarded_net if b_ in contexts and b_ in pages]
        member_guarded = pumped()
        if not casts and not routed and not netted and not member_guarded:
            return
        if casts and now - last["title"] > 2:
            last["title"] = now
            for bid, (pg, _) in casts.items():
                _mark(bid, "live view")
                titles[bid] = title_of(pg, bid)
        _mark(None)
        pump = next(iter(casts.values()))[0] if casts else next(
            (p for b_ in [*routed, *netted, *member_guarded] if (p := pump_page(b_)) is not None), None)
        try:
            if pump is not None:
                pump.wait_for_timeout(25)
        except Exception:
            pass

    def xy(pg, a: dict, kx: str = "x", ky: str = "y", kfx: str = "fx", kfy: str = "fy", bid: str = "") -> \
            tuple[float, float]:
        if kfx in a:
            vw = size_of(bid, pg)
            return float(a[kfx]) * vw["width"], float(a[kfy]) * vw["height"]
        return float(a[kx]), float(a[ky])

    def path_of(pg, raw: Any, bid: str = "") -> list[tuple[float, float]]:
        """A drag's path ([[fx, fy], …] fractions of the viewport, or [{x, y}, …] / [{fx, fy}, …]) as viewport pixels: 2..DRAG_POINTS_MAX points."""
        if not isinstance(raw, list) or not 2 <= len(raw) <= DRAG_POINTS_MAX:
            raise ValueError(f"a drag path has 2 to {DRAG_POINTS_MAX} points")
        out = []
        for pt in raw:
            if isinstance(pt, dict):
                out.append(xy(pg, pt, bid=bid))
            elif isinstance(pt, (list, tuple)) and len(pt) == 2:
                out.append(xy(pg, {"fx": pt[0], "fy": pt[1]}, bid=bid))
            else:
                raise ValueError("a drag path's point is [fx, fy] or {x, y}")
        return out

    def jpeg_size(data: bytes) -> tuple[int, int] | None:
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                return None
            m = data[i + 1]
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            seg = int.from_bytes(data[i + 2:i + 4], "big")
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + seg
        return None

    def cu_shot(bid: str, pg, a: dict) -> dict:
        try:
            mw = min(max(int(a.get("max_w") or CU_MAX[0]), 160), 1920)
            mh = min(max(int(a.get("max_h") or CU_MAX[1]), 160), 1920)
            q = min(max(int(a.get("quality") or CU_QUALITY), 20), 90)
        except (TypeError, ValueError):
            raise ValueError("max_w, max_h and quality are numbers") from None
        data = None
        css = size_of(bid, pg)
        try:
            cdp = pg.context.new_cdp_session(pg)
            try:
                vv = (cdp.send("Page.getLayoutMetrics") or {}).get("cssVisualViewport") or {}
                cw = float(vv.get("clientWidth") or css["width"])
                ch = float(vv.get("clientHeight") or css["height"])
                s = min(1.0, mw / cw, mh / ch)
                r = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": q, "clip": {
                    "x": float(vv.get("pageX") or 0), "y": float(vv.get("pageY") or 0), "width": cw, "height": ch,
                    "scale": s}})
                data = base64.b64decode(r["data"])
                css = {"width": int(round(cw)), "height": int(round(ch))}
            finally:
                try:
                    cdp.detach()
                except Exception:
                    pass
        except Exception:
            data = pg.screenshot(type="jpeg", quality=q)
        w, h = jpeg_size(data) or (css["width"], css["height"])
        try:
            sx, sy = (float(v) for v in pg.evaluate(CU_SCROLL_JS))
        except Exception:
            sx = sy = None
        return {"jpeg_b64": base64.b64encode(data).decode("ascii"), "w": w, "h": h, "vw": css["width"],
                "vh": css["height"], "scale": round(w / max(1, css["width"]), 4), "sx": sx, "sy": sy,
                "url": pg.url, "title": title_of(pg, bid)}

    def scroll_guard(pg, a: dict) -> None:
        at = a.get("at_scroll")
        if at is None:
            return
        try:
            ax, ay = float(at[0]), float(at[1])
        except (TypeError, ValueError, IndexError, KeyError):
            raise ValueError("at_scroll is the screenshot's [x, y] scroll offset") from None
        cx, cy = (float(v) for v in pg.evaluate(CU_SCROLL_JS))
        if abs(cx - ax) > CU_SCROLL_SLACK or abs(cy - ay) > CU_SCROLL_SLACK:
            raise ValueError("the page scrolled since your last screenshot — take a screenshot again before aiming")

    def nav_watch(pg, probe: bool = True) -> dict:
        """Before a robot's click or key: notes the main-frame navigation it starts (a form submit), so `settle` waits for that page — the old document's load state is already reached and says nothing about it."""
        w: dict[str, Any] = {"pg": pg, "committed": False, "cdp": None, "ev": [], "main": None}

        def on_nav(f) -> None:
            if f == pg.main_frame:
                w["committed"] = True

        w["on"] = [("framenavigated", on_nav)]
        try:
            if probe:
                pg.wait_for_function("true", polling=100, timeout=NAV_PROBE_MS).dispose()
            cdp = pg.context.new_cdp_session(pg)
            try:
                for ev in NAV_EVENTS:
                    cdp.on(ev, lambda p, ev=ev: w["ev"].append((ev, p.get("frameId"), p.get("navigationType"))))
                cdp.send("Page.enable")
            except Exception:
                try:
                    cdp.detach()
                except Exception:
                    pass
                raise
            w["cdp"] = cdp
        except Exception:
            w.update(reqs=[], ended=set())

            def on_req(r) -> None:
                try:
                    if r.is_navigation_request() and r.frame == pg.main_frame:
                        w["reqs"].append(r)
                except Exception:
                    pass

            def on_end(r) -> None:
                w["ended"].add(id(r))

            w["on"] += [("request", on_req), ("requestfinished", on_end), ("requestfailed", on_end)]
        for ev, fn in w["on"]:
            pg.on(ev, fn)
        return w

    def navigating(w: dict) -> bool:
        if "reqs" in w:
            return bool(w["reqs"]) and not all(id(r) in w["ended"] for r in w["reqs"])
        if not w["ev"]:
            return False
        if w["main"] is None:
            w["main"] = w["cdp"].send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        on = False
        for ev, fid, typ in w["ev"]:
            if fid == w["main"] and typ not in ("sameDocument", "historySameDocument"):
                on = ev != "Page.frameStoppedLoading"
        return on

    def unwatch(w: dict | None) -> None:
        for ev, fn in (w or {}).get("on", []):
            try:
                w["pg"].remove_listener(ev, fn)
            except Exception:
                pass
        if w and w.get("cdp") is not None:
            try:
                w["cdp"].detach()
            except Exception:
                pass
        if w:
            w["on"], w["cdp"] = [], None

    def settled(pg, action, bid: str = "") -> None:
        """A robot's click or key, then `settle` on the navigation it started."""
        w = nav_watch(pg, probe=not (bid and chrome_blank(bid, pg)))
        try:
            action()
        except Exception:
            unwatch(w)
            raise
        settle(pg, w=w)

    def settle(pg, ms: int = 400, w: dict | None = None) -> None:
        """After a robot's click or key: the navigation it started has loaded (a form submit's begins a moment after the key; its response may take seconds) and the page's scripts had a moment to fill it in."""
        def nav() -> None:
            end = time.time() + NAV_WAIT_S
            try:
                while (w and not w["committed"] and time.time() < end and not pg.is_closed()
                       and navigating(w)):
                    pg.wait_for_timeout(100)
            finally:
                unwatch(w)

        try:
            for step in (lambda: pg.wait_for_timeout(150), nav,
                         lambda: pg.wait_for_load_state("domcontentloaded", timeout=4000),
                         lambda: pg.wait_for_load_state("networkidle", timeout=2000),
                         lambda: pg.wait_for_timeout(ms)):
                try:
                    step()
                except Exception:
                    if pg.is_closed():
                        return
        finally:
            unwatch(w)

    def focused_element(pg):
        """The element that has the keyboard focus, inside embedded frames too (an iframe's own focused element), or None."""
        fr = pg.main_frame
        for _ in range(8):
            el = fr.evaluate_handle("() => document.activeElement").as_element()
            if el is None:
                return None
            if el.evaluate("e => e.tagName") not in ("IFRAME", "FRAME"):
                return el
            inner = el.content_frame()
            if inner is None:
                return el
            fr = inner
        return None

    def control_of(el):
        """The element a fill types into: a <label>'s own control (Playwright retargets a label's fill to it — the card and vault checks must see that one), else the element itself."""
        try:
            return el.evaluate_handle("e => (e.tagName === 'LABEL' && e.control) ? e.control : e").as_element() or el
        except Exception:
            return el

    def fill_checked(pg, selector: str, text: str) -> None:
        for attempt in (1, 2):
            el = control_of(pg.wait_for_selector(selector, state="attached", timeout=15000))
            no_card(el)
            try:
                el.fill(text, timeout=15000)
                return
            except Exception as e:
                if attempt == 2 or "not attached" not in str(e).lower():
                    raise

    def vault_guard(a: dict, el) -> None:
        """A vault value goes only into a page of the entry's own site: checked on the very element it is typed into (its document's host — an embedded frame's own)."""
        want = a.get("expect_host")
        if not want:
            return
        host = host_of(el.evaluate("e => e.ownerDocument.location.href"))
        if not same_site(host, want):
            raise ValueError(f"refused: the field is on {host or 'a page without a site (about:blank)'}, but the vault "
                             f"entry “{a.get('vault_name') or ''}” is for {want} — a vault value is typed only on its "
                             "own site. Open that site's login page, or ask the member to correct the entry's URL on "
                             "the Vault page.")

    def vault_field_guard(a: dict, el) -> None:
        if a.get("vault_field") != "secret":
            return
        kind = el.evaluate("e => e.tagName === 'INPUT' ? String(e.type || '').toLowerCase() : e.tagName.toLowerCase()")
        if kind != "password":
            raise ValueError(f"refused: a password is typed only into a password field (input type=password), and "
                             f"this field is {kind or 'not one'} — pick the password field, or type the username with "
                             "field=username")

    def vault_failed(e: Exception, value: str) -> RuntimeError:
        msg = (str(e) or type(e).__name__).split("Call log:", 1)[0].strip()
        if value:
            msg = msg.replace(value, "••••")
        return RuntimeError(msg)

    def private_frames(bid: str) -> None:
        pg = pages[bid]
        try:
            h_ = next((h for f in pg.frames if (h := cloud_browser.private_host(f.url))), None)
        except Exception:
            return
        if h_:
            try:
                pg.goto("about:blank", wait_until="commit", timeout=10000)
            except Exception:
                pass
            raise ValueError(private_words(bid).format(host=h_))

    def timed(rung: str, took: float) -> None:
        lst = _cmd_times.setdefault(rung, [])
        lst.append(round(took, 3))
        del lst[:-CMD_TIMES_KEEP]

    def dropped_words(bid: str, cmd: str, manual: bool = False) -> str:
        k = kinds.get(bid) or {}
        W = cloud_browser.WORDS
        if k.get("kind") == cloud_browser.MEMBER:
            return W["member_dropped_manual"] if manual else W["member_dropped_cmd"].format(
                cmd=cmd, device=(k.get("device") or {}).get("name") or "?")
        return W["dropped_manual"] if manual else W["dropped_cmd"].format(cmd=cmd)

    def on_member(bid: str) -> bool:
        return (kinds.get(bid) or {}).get("kind") == cloud_browser.MEMBER

    def private_words(bid: str) -> str:
        member = (kinds.get(bid) or {}).get("kind") == cloud_browser.MEMBER
        return cloud_browser.WORDS["private_refused_member" if member else "private_refused"]

    def wall_seen(pg, resp, bid: str = "") -> str:
        """Why the page is a bot wall (cloud_browser.wall_of), or ''."""
        if bid and chrome_blank(bid, pg):
            return ""
        try:
            probe = pg.evaluate(cloud_browser.WALL_PROBE_JS) or {}
        except Exception:
            probe = {"title": title_of(pg, bid), "text": "", "dom": False}
        return cloud_browser.wall_of(probe.get("title"), probe.get("text"), resp.status if resp else None,
                                     bool(probe.get("dom")), bool(probe.get("pw")))

    def after_wall(bid: str, a: dict, manual: bool, wall: str, res: dict) -> dict:
        cur = rung_of(bid)
        url = res.get("url") or a["url"]
        opened, walled = cloud_browser.site_of(a["url"]), cloud_browser.site_of(url)
        ups = [a["url"]] + ([url] if walled != opened else [])
        site = walled or url
        if opened and walled and opened != walled:
            site = cloud_browser.WORDS["redirected"].format(site=opened, to=walled)
        W = cloud_browser.WORDS
        res = {**res, "wall": wall}
        if cloud_browser.private_host(url) or cloud_browser.private_host(a["url"]):
            return res
        if cur == cloud_browser.MEMBER:
            for u in ups:
                cloud_browser.site_member_wall(u, wall)
        nxt, cap = cloud_browser.rung_up(cur, bid, a["url"], res.get("status"))
        if res.get("status") != 429 and (nxt == "residential" or (not nxt and cur == "residential")):
            offer_link(bid, opened or walled, wall, "wall_top" if not nxt else "wall")
        if not nxt and cap == "cap_member" and cur != cloud_browser.MEMBER:
            from . import browser_link
            why = cloud_browser.member_site_waits(bid, a["url"]) or "offline"
            raise browser_link.Unavailable(W["wall_waits_member"].format(site=site, where=W[f"where_{cur}"], why=why),
                                           code="link_paused" if why == "paused" else "member_offline")
        if not nxt:
            res["note"] = W["wall_member"].format(site=site) if cur == cloud_browser.MEMBER else \
                cloud_browser.wall_note("wall_top", bid, site=site) if cur == "residential" else cloud_browser.wall_note(
                    "wall_capped", bid, site=site, where=W[f"where_{cur}"], why=W[cap])
            return res

        def remember_up() -> None:
            for u in ups:
                if nxt == cloud_browser.MEMBER:
                    cloud_browser.site_member(u, "member", by="wall", reason=wall)
                else:
                    cloud_browser.site_up(u, nxt, wall, over_member=cur == cloud_browser.MEMBER)

        if bid in _pay_mode or a.get("_climbs", 0) >= 2:
            remember_up()
            res["note"] = W["climbed"].format(site=site, where=W[f"where_{cur}"], next=W[f"where_{nxt}"],
                                              days=cloud_browser.SITE_DAYS)
            return res
        if nxt != cloud_browser.MEMBER:
            why_not = "off" if cloud_browser._cloud_off() else "chosen" if cloud_browser.chosen(bid) == "local" \
                else "" if cloud_browser.provider(wait=True) else "no_key"
            if why_not:
                res["note"] = cloud_browser.wall_note("wall_no_cloud", bid, site=site, where=W[f"where_{cur}"],
                                                      why=cloud_browser.why_words(why_not))
                return res
        remember_up()
        c = cloud_browser.cooldown(bid) if nxt != cloud_browser.MEMBER else None
        if c:
            res["note"] = cloud_browser.wall_note("wall_no_cloud", bid, site=site, where=W[f"where_{cur}"],
                                                  why=cloud_browser.why_words(c["code"]))
            return res
        try:
            climb(bid, nxt, a["url"])
        except MemberConnecting as e:
            raise MemberConnecting(W["wall_connecting_manual" if manual or who_now[0] != "robot" else
                                     "wall_connecting"].format(site=site, where=W[f"where_{cur}"],
                                                               url=_http(a["url"]) or "URL")) from e
        except cloud_browser.CloudUnavailable as e:
            fell_back(bid, e.code)
            res["note"] = W["wall_retry"].format(site=site) if e.code in ("hub_busy", "hub_limit") else \
                cloud_browser.wall_note("wall_no_cloud", bid, site=site, where=W[f"where_{cur}"],
                                        why=cloud_browser.why_words(e.code))
            return res
        climbed(bid, ups, cur, nxt, site)
        out = execute("open", {**a, "_climbs": a.get("_climbs", 0) + 1}, bid, manual)
        return {**out, "climbed_from": cur}

    def offer_link(bid: str, site: str, wall: str, trigger: str) -> None:
        if not site or bid in ("_global", BOT_BID):
            return
        try:
            from . import browser_link
            browser_link.offer(site, bid, wall, trigger)
        except Exception as e:
            print(f"[browser] {bid} Browser Link not offered: {cloud_browser.redact(e)}", flush=True)

    def execute(cmd: str, a: dict, bid: str, manual: bool) -> Any:
        if bid == BOT_BID and bid not in contexts and cmd in NO_LAUNCH_CMDS:
            return {"tabs": [], "closed": True} if cmd == "tabs" else {"ok": False, "closed": True}
        if bid == BOT_BID and cmd in ("open", "tab_new") and a.get("url") and (why_ := net_refusal(a["url"])):
            raise ValueError(f"refused: {why_} — the bot's browser opens public pages only")
        if cmd in ("cast", "snap") and bid not in contexts and (
                cloud_browser.rung_for(bid)[0] != "local" or (parked_rung(bid) or "local") != "local"):
            return {"ok": False, "closed": True}
        robot_ = a.get("actor") == "robot"
        if robot_ and not manual and cmd in ("open", "tab_new"):
            h = site_hold(bid, cmd, a)
            if h:
                raise SiteLimited(site_limits.refusal(h), h["until"])
        pg = page_for(bid, a.get("url") if cmd == "open" else None)
        if robot_ and not manual and cmd == "eval" and on_member(bid):
            from . import browser_link
            raise ValueError(browser_link.WORDS["eval_refused"])
        if robot_ and not manual and cmd in SITE_LIMIT_CMDS - {"open", "tab_new"}:
            h = site_hold(bid, cmd, a, pg)
            if h:
                raise SiteLimited(site_limits.refusal(h), h["until"])
        if robot_ and not manual and cmd == "eval":
            net_watch(bid, pg)
        if robot_ and not manual and bid in cur_gone:
            said_, refusal_ = cur_gone.pop(bid)
            if cmd in BLIND_CMDS:
                if said_ in told.get(bid, []):
                    told[bid].remove(said_)
                raise Temporary(refusal_(a.get("_robot_cmd") or cmd))
        if bid in reloaded:
            fresh = time.time() - reloaded[bid] < MANUAL_BLIND_S
            checked = a.get("account_checked") and bid not in refreshed
            if (robot_ and not manual and (cmd in BLIND_CMDS or (cmd == "open" and checked))) or \
                    (manual and cmd in BLIND_CMDS and fresh):
                reloaded.pop(bid, None)
                w_ = "refreshed" if bid in refreshed else "member" if on_member(bid) else None
                refreshed.discard(bid)
                W_ = cloud_browser.WORDS
                why_ = blind_why.pop(bid, None)
                if manual:
                    said = W_["member_dropped_manual"] if w_ == "member" else \
                        W_[f"{w_}_manual"] if w_ else W_["dropped_manual"]
                elif why_:
                    if why_ in told.get(bid, []):
                        told[bid].remove(why_)
                    said = why_.replace("{", "{{").replace("}", "}}") + " (`{cmd}` did not run)"
                else:
                    said = W_["member_reloaded_cmd"] if w_ == "member" else W_[f"{w_}_cmd"] if w_ else \
                        W_["reloaded_cmd"]
                raise Temporary(said.format(cmd=a.get("_robot_cmd") or cmd))
            if robot_ or (manual and not fresh):
                reloaded.pop(bid, None)
                refreshed.discard(bid)
                blind_why.pop(bid, None)
        try:
            guard(bid)
        except Exception:
            k_ = kinds.get(bid) or {}
            if k_.get("kind") not in REMOTE_KINDS or cloud_dead(bid):
                raise
            if k_.get("kind") == cloud_browser.MEMBER:
                close(bid, why="guard_refused")
                raise ValueError(cloud_browser.WORDS["member_guard_refused"].format(
                    device=(k_.get("device") or {}).get("name") or "?")) from None
            close(bid, why="failed_connect")
            cloud_browser.cool("request")
            pg = page_for(bid)
            guard(bid)
        robot = a.get("actor") == "robot"
        if robot and not manual:
            no_processor(pg, cmd)
            if cmd in PAINT_CMDS and on_member(bid):
                behind(bid, pg)
        if cmd in ("open", "tab_new") and (kinds.get(bid) or {}).get("kind") in REMOTE_KINDS and a.get("url") and \
                (h_ := cloud_browser.private_host(a["url"], resolve=True)):
            raise ValueError(private_words(bid).format(host=h_))
        if cmd == "open":
            if manual:
                resp = pg.goto(a["url"], wait_until="commit", timeout=30000)
            else:
                resp = pg.goto(a["url"], wait_until="domcontentloaded", timeout=int(a.get("timeout", 45)) * 1000)
                try:
                    pg.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
            if manual:
                try:
                    pg.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
            titles[bid] = title_of(pg, bid)
            if resp is not None and resp.status in site_limits.STATUSES:
                on_429(bid, resp.url, resp.status, (resp.headers or {}).get("retry-after"))
            res = {"url": pg.url, "title": titles[bid], "status": resp.status if resp else None,
                   "browser": (kinds.get(bid) or {}).get("kind", "local"), "rung": rung_of(bid)}
            wall = wall_seen(pg, resp, bid)
            return after_wall(bid, a, manual, wall, res) if wall else res
        elif cmd == "text":
            if chrome_blank(bid, pg):
                return {"url": pg.url, "title": "", "text": "", "note": cloud_browser.WORDS["blank_tab"]}
            txt = pg.inner_text("body", timeout=15000)
            return {"url": pg.url, "title": title_of(pg, bid), "text": txt[: int(a.get("max", 40000))]}
        elif cmd == "click":
            if chrome_blank(bid, pg):
                raise ValueError(cloud_browser.WORDS["blank_no_element"].format(selector=a["selector"]))
            settled(pg, lambda: pg.click(a["selector"], timeout=15000), bid)
            soon.setdefault(bid, time.time())
            return {"url": pg.url, "title": title_of(pg, bid)}
        elif cmd == "type":
            if chrome_blank(bid, pg):
                raise ValueError(cloud_browser.WORDS["blank_no_element"].format(selector=a["selector"]))
            if a.get("vault_name"):
                try:
                    el = control_of(pg.wait_for_selector(a["selector"], state="visible", timeout=15000))
                    vault_guard(a, el)
                    vault_field_guard(a, el)
                    if robot:
                        no_card(el)
                    el.fill(a.get("text", ""), timeout=15000)
                    if a.get("vault_kind") == "code" or a.get("vault_field"):
                        dots(el)
                except Exception as e:
                    raise vault_failed(e, a.get("text", "")) from None
            else:
                if robot:
                    fill_checked(pg, a["selector"], a.get("text", ""))
                else:
                    pg.fill(a["selector"], a.get("text", ""), timeout=15000)
            return {"ok": True}
        elif cmd == "press":
            if robot and not manual and not chrome_blank(bid, pg):
                no_card_focus(pg)
            settled(pg, lambda: pg.keyboard.press(a.get("key", "Enter")), bid)
            soon.setdefault(bid, time.time())
            return {"url": pg.url, "title": title_of(pg, bid)}
        elif cmd == "wait":
            s_ = min(max(float(a.get("wait_s") or 10), 0.1), WAIT_MAX_S)
            t0 = time.time()
            what = f"“{a['selector']}”" if a.get("selector") else f"the text “{a.get('text', '')}”"
            left = s_
            if chrome_blank(bid, pg):
                while chrome_blank(bid, pg) and time.time() - t0 < s_:
                    pg.wait_for_timeout(100)
                if chrome_blank(bid, pg):
                    raise RuntimeError(f"{what} did not appear within {s_:g} s (on {pg.url}: "
                                       f"{cloud_browser.WORDS['blank_tab']})")
                left = max(s_ - (time.time() - t0), 0.1)
            try:
                if a.get("selector"):
                    pg.wait_for_selector(a["selector"], state="visible", timeout=left * 1000)
                else:
                    pg.get_by_text(str(a.get("text") or "")).first.wait_for(state="visible", timeout=left * 1000)
            except Exception as e:
                if "Timeout" not in str(e):
                    raise
                raise RuntimeError(f"{what} did not appear within {s_:g} s (on {pg.url})") from None
            return {"url": pg.url, "title": title_of(pg, bid), "found": what, "waited_s": round(time.time() - t0, 2)}
        elif cmd == "eval":
            g = None
            if robot and not manual:
                no_card_page(pg)
                market_eval(bid, pg)
                g = eval_guard(bid)
            try:
                v = pg.evaluate(EVAL_JS, [a["js"], EVAL_TIMEOUT_MS, g])
            except Exception as e:
                ref = eval_refusal(e) if g is not None else None
                if ref is not None:
                    raise ref from None
                if "EvalError" not in str(e) and "unsafe-eval" not in str(e):
                    raise
                try:
                    v = pg.evaluate(eval_checked(a["js"], g) if g is not None else a["js"])
                except Exception as e2:
                    ref = eval_refusal(e2) if g is not None else None
                    if ref is not None:
                        raise ref from None
                    raise
            return {"value": v}
        elif cmd == "elements":
            if chrome_blank(bid, pg):
                return {"url": pg.url, "viewport": size_of(bid, pg), "elements": [],
                        "note": cloud_browser.WORDS["blank_tab"]}
            return {"url": pg.url, "viewport": size_of(bid, pg), "elements": pg.evaluate(ELEMENTS_JS)}
        elif cmd == "cu_shot":
            return cu_shot(bid, pg, a)
        elif cmd == "shot":
            ts = time.time()
            path = config.SHOTS_DIR / f"{bid}-{int(ts * 1000)}.png"
            if chrome_blank(bid, pg):
                copy = ({"format": "jpeg", "quality": 70},) if a.get("copy_to") else ()
                vw, shots = blank_view(bid, pg, ({"format": "png"}, *copy))
                path.write_bytes(shots[0])
                if copy:
                    with open(a["copy_to"], "wb") as fh:
                        fh.write(shots[1])
                (kinds.get(bid) or {}).setdefault("sizes", {})[pg] = (time.time(), vw)
                res = {"url": pg.url, "title": "", "path": str(path), "viewport": vw, "full": bool(a.get("full")),
                       "scroll": {"x": 0, "y": 0}}
            else:
                pg.screenshot(path=str(path), full_page=bool(a.get("full")))
                vw = size_of(bid, pg)
                res = {"url": pg.url, "title": title_of(pg, bid), "path": str(path), "viewport": vw,
                       "full": bool(a.get("full")),
                       "scroll": pg.evaluate("() => ({x: Math.round(scrollX), y: Math.round(scrollY)})")}
                if a.get("copy_to"):
                    pg.screenshot(path=a["copy_to"], type="jpeg", quality=70, full_page=bool(a.get("full")))
            res["screenshot_id"] = db.insert("screenshots", {"ts": ts, "business_id": a.get("business_id"),
                                                             "run_id": a.get("run_id"), "url": _masked(pg.url),
                                                             "title": _masked(res["title"]), "path": str(path)})
            return res
        elif cmd == "mouse":
            scroll_guard(pg, a)
            x, y = xy(pg, a, bid=bid)
            act = a.get("action", "click")
            btn = a.get("button") or "left"
            if btn not in MOUSE_BUTTONS:
                raise ValueError(f"unknown mouse button {btn} (left, right or middle)")
            try:
                count = min(max(int(a.get("count") or 1), 1), 3)
            except (TypeError, ValueError):
                raise ValueError("count is 1, 2 or 3") from None
            if act == "click":
                def click() -> None:
                    pg.mouse.click(x, y, button=btn, click_count=count)
                if manual:
                    click()
                else:
                    settled(pg, click, bid)
                soon.setdefault(bid, time.time())
            elif act == "tap":
                def tap() -> None:
                    if (kinds.get(bid) or {}).get("touch"):
                        pg.touchscreen.tap(x, y)
                    else:
                        pg.mouse.click(x, y)
                if manual:
                    tap()
                else:
                    settled(pg, tap, bid)
                soon.setdefault(bid, time.time())
            elif act == "dbl2":
                pg.mouse.move(x, y)
                pg.mouse.down(button=btn, click_count=2)
                pg.mouse.up(button=btn, click_count=2)
            elif act == "move":
                pg.mouse.move(x, y)
            elif act in ("down", "up"):
                pg.mouse.move(x, y)
                getattr(pg.mouse, act)(button=btn)
            else:
                raise ValueError(f"unknown mouse action {act}")
            return {"url": pg.url, "x": round(x), "y": round(y)}
        elif cmd == "drag":
            scroll_guard(pg, a)
            btn = a.get("button") or "left"
            if btn not in MOUSE_BUTTONS:
                raise ValueError(f"unknown mouse button {btn} (left, right or middle)")
            steps = max(1, min(int(a.get("steps", 12)), 50))
            if a.get("path") is not None:
                pts = path_of(pg, a["path"], bid)
                pg.mouse.move(*pts[0])
                pg.mouse.down(button=btn)
                for p_ in pts[1:]:
                    pg.mouse.move(*p_, steps=max(1, steps // max(1, len(pts) - 1)))
                pg.mouse.up(button=btn)
                return {"url": pg.url, "points": len(pts)}
            x1, y1 = xy(pg, a, "x1", "y1", "fx1", "fy1", bid=bid)
            x2, y2 = xy(pg, a, "x2", "y2", "fx2", "fy2", bid=bid)
            pg.mouse.move(x1, y1)
            pg.mouse.down(button=btn)
            pg.mouse.move(x2, y2, steps=steps)
            pg.mouse.up(button=btn)
            return {"url": pg.url}
        elif cmd == "wheel":
            scroll_guard(pg, a)
            if "fx" in a or "x" in a:
                pg.mouse.move(*xy(pg, a, bid=bid))
            else:
                vw = size_of(bid, pg)
                pg.mouse.move(vw["width"] / 2, vw["height"] / 2)
            pg.mouse.wheel(float(a.get("dx", 0)), float(a.get("dy", 0)))
            pg.wait_for_timeout(150)
            return {"ok": True}
        elif cmd == "key":
            blank = chrome_blank(bid, pg)
            if robot and not manual and not blank:
                no_card_focus(pg)
            enter = a["key"] in ("Enter", "NumpadEnter")
            if enter and not manual:
                settled(pg, lambda: pg.keyboard.press(a["key"]), bid)
            else:
                pg.keyboard.press(a["key"])
            if enter:
                soon.setdefault(bid, time.time())
            return {"url": pg.url}
        elif cmd == "keys":
            text = a.get("text", "")
            blank = chrome_blank(bid, pg)
            if a.get("vault_name"):
                try:
                    el = None if blank else focused_element(pg)
                    if el is None:
                        raise ValueError("no field has the focus — click it first (`hcb browser click-xy X Y`)")
                    vault_guard(a, el)
                    vault_field_guard(a, el)
                    if robot:
                        no_card(el)
                    ok = el.evaluate("(e, t) => { if (!e.isConnected) return false; e.focus(); "
                                     "return document.execCommand('insertText', false, t); }", text)
                    if ok and (a.get("vault_kind") == "code" or a.get("vault_field")):
                        dots(el)
                except Exception as e:
                    raise vault_failed(e, text) from None
                if not ok:
                    raise ValueError("the focused element takes no text — click the field first "
                                     "(`hcb browser click-xy X Y`), or `hcb browser type SELECTOR --vault NAME`")
            else:
                if robot and not manual and not blank:
                    el = focused_element(pg)
                    if el is not None:
                        no_card(el)
                if len(text) > 200:
                    pg.keyboard.insert_text(text)
                else:
                    pg.keyboard.type(text, delay=int(a.get("delay", 0)))
            return {"ok": True, "typed": len(text)}
        elif cmd == "nav":
            op = a.get("op")
            wu = "commit" if manual else "domcontentloaded"
            if op == "back":
                resp = pg.go_back(wait_until=wu, timeout=30000)
            elif op == "forward":
                resp = pg.go_forward(wait_until=wu, timeout=30000)
            elif op == "reload":
                resp = pg.reload(wait_until=wu, timeout=45000)
            else:
                raise ValueError(f"unknown navigation {op}")
            if resp is not None and resp.status in site_limits.STATUSES:
                on_429(bid, resp.url, resp.status, (resp.headers or {}).get("retry-after"))
            titles[bid] = title_of(pg, bid)
            return {"url": pg.url, "title": titles[bid]}
        elif cmd == "tabs":
            live = live_pages(bid)
            for p in live:
                track(bid, p)
            note_stack(bid)

            def opener_i(p):
                op = openers.get(p)
                return live.index(op) if op is not None and op in live else None
            out = {"tabs": [{"i": i, "url": p.url, "title": title_of(p, bid), "active": p is pg, "opener": opener_i(p),
                             "depth": depth_of(bid, p)} for i, p in enumerate(live)], **stack_meta(bid)}
            if (n_theirs := theirs(bid)) > 0:
                out["note"] = cloud_browser.WORDS["member_tabs"].format(n=n_theirs)
            return out
        elif cmd == "tab":
            live = live_pages(bid)
            i = int(a.get("i", -1))
            if not -len(live) <= i < len(live):
                raise ValueError(f"no tab {i} (there are {len(live)})")
            pages[bid] = live[i]
            track(bid, live[i])
            note_stack(bid)
            if on_member(bid):
                front(bid, live[i])
            else:
                live[i].bring_to_front()
            return {"url": live[i].url, "title": title_of(live[i], bid), **stack_meta(bid)}
        elif cmd == "tab_new":
            p = new_page(bid)
            pages[bid] = p
            if a.get("url"):
                resp = p.goto(a["url"], wait_until="commit", timeout=30000)
                if resp is not None and resp.status in site_limits.STATUSES:
                    on_429(bid, resp.url, resp.status, (resp.headers or {}).get("retry-after"))
            return {"url": p.url}
        elif cmd == "close_tab":
            live = live_pages(bid)
            if len(live) > 1:
                nxt = successor(bid, pg)
                pg.close()
                if nxt is not None and not nxt.is_closed():
                    pages[bid] = nxt
                else:
                    pages.pop(bid, None)
                closed_cur.pop(bid, None)
                pg = page_for(bid)
                front(bid, pg)
            return {"url": pg.url, "tabs": max(len(live) - 1, 1), **stack_meta(bid)}
        elif cmd == "done_tab":
            track(bid, pg)
            back = back_of(bid, pg)
            if back is None:
                return {"ok": False, "reason": "only tab", "url": pg.url, "title": title_of(pg, bid),
                        **stack_meta(bid)}
            pg.close()
            if not back.is_closed():
                pages[bid] = back
            closed_cur.pop(bid, None)
            pg = page_for(bid)
            if on_member(bid):
                front(bid, pg)
            else:
                try:
                    pg.bring_to_front()
                except Exception:
                    pass
            titles[bid] = title_of(pg, bid)
            return {"ok": True, "url": pg.url, "title": titles[bid], **stack_meta(bid)}
        elif cmd == "viewport":
            if (kinds.get(bid) or {}).get("kind") == cloud_browser.MEMBER:
                raise ValueError(cloud_browser.WORDS["member_viewport"])
            size = VIEWPORTS.get(a.get("preset") or "") or {"width": int(a["width"]), "height": int(a["height"])}
            if not (320 <= size["width"] <= 1920 and 320 <= size["height"] <= 1400):
                raise ValueError("viewport out of range")
            if (kinds.get(bid) or {}).get("engine"):
                return {"viewport": vsize(pg), "fixed": True}
            pg.set_viewport_size(size)
            if (kinds.get(bid) or {}).get("kind") == "cloud":
                kinds[bid]["vp"][pg] = size
            if bid in casts:
                cast_stop(bid)
                cast_start(bid)
            return {"viewport": size}
        elif cmd == "cast":
            cast_start(bid)
            return {"ok": True}
        elif cmd == "snap":
            return snap(bid)
        elif cmd == "account_email":
            return {"email": account_email(pg.context, a["url"], in_page(bid, pg), server=not on_member(bid))}
        elif cmd == "pay_read":
            facts = pg.evaluate(PAY_READ_JS)
            if a.get("account_url"):
                facts["account_email"] = account_email(pg.context, a["account_url"], in_page(bid, pg),
                                                       server=not on_member(bid))
            return facts
        else:
            raise ValueError(f"unknown browser command {cmd}")

    def unstick() -> None:
        for bid in list(_stuck):
            st = _stuck.pop(bid, None)
            if st is None:
                continue
            k = kinds.get(bid) or {}
            if st.get("sid") and k.get("sid") == st["sid"]:
                k["stopped"] = True
            _mark(bid, "close")
            member = k.get("kind") == cloud_browser.MEMBER
            if not member:
                stuck_closed.add(bid)
            try:
                close(bid, why="stuck")
            except Exception as e:
                print(f"[browser] {bid}: the stuck browser not closed cleanly: {cloud_browser.redact(e)}", flush=True)
            finally:
                if member:
                    _left.pop((bid, cloud_browser.MEMBER), None)
                _mark(None)

    cloud_browser.sweep_async(set(), force=True)
    try:
        browser_engines.sweep(BOT_BID)
    except Exception as e:
        print(f"[browser] engine sweep failed: {type(e).__name__}", flush=True)
    while True:
        try:
            cmd, a, fut = _q.get(timeout=0.02 if casts or routed or guarded_net or pumped() else 0.5)
        except queue.Empty:
            try:
                maintain()
            except Exception as e:
                print(f"[browser] maintain failed: {e}", flush=True)
            finally:
                _mark(None)
                if _stuck:
                    unstick()
            if contexts or casts:
                last["active"] = time.time()
            elif time.time() - last["active"] > WORKER_IDLE_S and _retire(idle=True):
                try:
                    pw.stop()
                except Exception:
                    pass
                return
            continue
        last["active"] = time.time()
        if not fut.set_running_or_notify_cancel():
            continue
        if cmd == "trim_cache":
            try:
                fut.set_result(_trim_dirs(a.get("business_ids") or [], set(contexts)))
            except Exception as e:
                fut.set_exception(e)
            continue
        if cmd == "rebackend":
            for b_ in list(contexts):
                _mark(b_, "rebackend")
                try:
                    k_ = kinds.get(b_) or {}
                    cur_url = pages[b_].url if b_ in pages and not pages[b_].is_closed() else None
                    if k_.get("kind") == cloud_browser.MEMBER:
                        moved = cloud_browser.link_why(b_) in ("off", "chosen_local") or \
                            not stays_on_member(b_, cur_url)
                    else:
                        moved = k_.get("kind") != cloud_browser.backend_for(b_, url=cur_url)[0] or (
                            k_.get("kind") == "cloud" and (
                                k_.get("proxy") != cloud_browser.proxy_for(k_.get("rung") or "cloud") or
                                bool(k_.get("captchas")) != cloud_browser.setting("captchas")
                                or (k_.get("via") or "own") != (cloud_browser.provider() or k_.get("via") or "own")))
                    if b_ == BOT_BID and not moved and k_.get("kind") != "cloud":
                        moved = (k_.get("engine") or "shell") != browser_engines.pick(
                            mobile=bool(profile_of(b_).get("mobile"))).name
                    if (a.get("business_id") in (None, b_) and b_ not in _control and b_ not in _pay_mode and moved
                            and not robot_used(b_, 120)):
                        close(b_, why="closed")
                except Exception as e:
                    print(f"[browser] {b_} not switched: {cloud_browser.redact(e)}", flush=True)
            _mark(None)
            fut.set_result({"ok": True})
            continue
        if cmd == "yield":
            b_ = a.get("business_id") or ""
            member = _control.get(b_) or {}
            quiet = time.time() - max(last_cmd.get(b_, 0), member.get("last_input") or 0) > cloud_browser.QUIET_S
            if b_ in contexts and cloud_browser.leased(b_) and quiet and not member and b_ not in _pay_mode and \
                    not pinned(b_):
                _mark(b_, "yield")
                try:
                    park(b_, "yielded")
                finally:
                    _mark(None)
            fut.set_result({"ok": True})
            continue
        if cmd == "persist":
            _mark(a.get("business_id") or "_global", "persist")
            try:
                save_session(a.get("business_id") or "_global")
            finally:
                _mark(None)
            fut.set_result({"ok": True})
            continue
        if cmd == "member_end":
            b_ = a.get("business_id") or ""
            _mark(b_, "give back")
            try:
                k_ = kinds.get(b_) or {}
                if k_.get("kind") == cloud_browser.MEMBER and (not a.get("sid") or a.get("sid") == k_.get("sid")):
                    park_place(b_, a.get("why") or "given_back")
            except Exception as e:
                print(f"[browser] {b_} not detached after the give-back: {cloud_browser.redact(e)}", flush=True)
            finally:
                _mark(None)
            fut.set_result({"ok": True})
            continue
        if cmd == "shutdown":
            for b_ in list(contexts):
                try:
                    close(b_, why="shutdown")
                except Exception as e:
                    print(f"[browser] {b_} not closed at shutdown: {cloud_browser.redact(e)}", flush=True)
            cloud_browser.wait_stops(SHUTDOWN_S - 2)
            _retire()
            fut.set_result({"ok": True})
            try:
                pw.stop()
            except Exception:
                pass
            with _cv:
                _casting.clear()
            return
        _busy.clear()
        n_ = 0
        try:
            bid = a.get("business_id") or "_global"
            n_ = _mark(bid, a.get("_robot_cmd") or cmd)
            who_now[0] = "robot" if a.get("actor") == "robot" else "member"
            cmd_now[0] = cmd
            cls_now[0] = a.get("_lease_class")
            run_now[0] = a.get("run_id")
            _last_use[bid] = time.time()
            if a.get("actor") == "robot":
                ok, why = robot_may(a.get("_robot_cmd") or cmd, bid)
                if not ok:
                    fut.set_exception(HumanInControl(why))
                    continue
            manual = bool(a.get("manual"))
            if cmd == "close":
                close(bid, keep_session=not a.get("forget"), why="deleted" if a.get("forget") else "closed")
                if a.get("forget"):
                    cloud_browser.forget(bid)
                    shutil.rmtree(config.HOME / "browser" / bid, ignore_errors=True)
                fut.set_result({"ok": True})
                continue
            if cmd not in ("cast", "snap", "persist"):
                last_cmd[bid] = time.time()
            if a.get("actor") == "robot" and cmd in READ_CMDS and bid in pages and \
                    ((kinds.get(bid) or {}).get("kind") in REMOTE_KINDS or (kinds.get(bid) or {}).get("remote")):
                private_frames(bid)
            if bid in guarded_net and bid in pages and cmd in READ_CMDS:
                net_frames(bid)
            _busy.add(bid)
            limited_now.pop(bid, None)
            t_cmd = time.time()
            try:
                try:
                    res = execute(cmd, a, bid, manual)
                except Exception as e:
                    if (_stuck.get(bid) or {}).get("n") == n_:
                        raise
                    if not (bid in contexts and cloud_dead(bid)):
                        if a.get("actor") == "robot" and on_member(bid):
                            from . import browser_link
                            ref = browser_link.rule_refusal(bid, e, t_cmd)
                            if ref is not None:
                                raise ref from None
                        raise
                    if on_member(bid) and not handed(bid):
                        member_left(bid, None, cmd=a.get("_robot_cmd") or cmd, manual=manual)
                    if cmd not in RETRY_SAFE:
                        said = dropped_words(bid, a.get("_robot_cmd") or cmd, manual)
                        reopen(bid, "dropped")
                        raise Temporary(said) from None
                    res = execute(cmd, a, bid, manual)
            finally:
                net_unwatch(bid)
                timed(rung_of(bid), time.time() - t_cmd)
            if (kinds.get(bid) or {}).get("kind") in REMOTE_KINDS and bid in pages:
                private_frames(bid)
            if bid in guarded_net and bid in pages:
                net_frames(bid, refuse=cmd != "tabs")
                blocked = take_net_blocks(bid)
                if blocked and isinstance(res, dict):
                    res = {**res, "blocked": blocked}
            if bid in contexts:
                note_stack(bid)
            if manual and bid in casts and on_member(bid) and cmd in BLIND_CMDS | {"open", "nav", "tab"}:
                try:
                    snap(bid)
                except Exception:
                    pass
            remember(bid)
            _busy.discard(bid)
            held = limited_now.pop(bid, None)
            if held and isinstance(res, dict):
                res = {**res, "rate_limited": [{"site": h["site"], "until": site_limits.iso(h["until"]),
                                                "retry_after": h["retry_after"]} for h in held],
                       "note": " ".join(x for x in (res.get("note"), site_limits.note(held)) if x)}
            if a.get("actor") == "robot" and isinstance(res, dict) and on_member(bid):
                from . import browser_link
                said = browser_link.closed_notes(bid)
                if said:
                    res = {**res, "note": " ".join(x for x in (res.get("note"), *said) if x)}
            if a.get("actor") == "robot" and isinstance(res, dict) and told.get(bid):
                res = {**res, "note": " ".join(x for x in (res.get("note"), *told.pop(bid)) if x)}
            fut.set_result(res)
        except Exception as e:
            _busy.discard(a.get("business_id") or "_global")
            st_ = _stuck.get(a.get("business_id") or "_global")
            if st_ is not None and st_.get("n") == n_:
                e = Temporary(_stuck_words(st_))
            if not fut.done():
                e = redacted(e)
                b_ = a.get("business_id") or "_global"
                if b_ == BOT_BID and (ext := browser_engines.secret_values()) and any(v in str(e) for v in ext):
                    e = type(e)(browser_engines.redact(e)) if isinstance(e, (ValueError, Temporary)) else \
                        RuntimeError(browser_engines.redact(e))
                if b_ in guarded_net and not isinstance(e, (HumanInControl, Temporary)):
                    blocked = take_net_blocks(b_)
                    if blocked and not str(e).startswith("refused"):
                        e = ValueError(f"refused: {blocked[0]} — the bot's browser opens public pages only")
                fut.set_exception(e)
        finally:
            if cls_now[0] == "B" and bid in kinds:
                kinds[bid]["script"] = True
            _mark(None)
            if _stuck:
                unstick()


def redacted(e: BaseException) -> BaseException:
    msg = str(e)
    if not any(v in msg for v in cloud_browser.secret_values()):
        return e
    text = cloud_browser.redact(msg)
    if isinstance(e, (ValueError, Temporary)):
        try:
            out = type(e)(text)
            out.__dict__.update(e.__dict__)
            return out
        except Exception:
            pass
    return RuntimeError(text)


_ACTION_Q = re.compile(r"(?:^|[&;])(?:add[-_]?to[-_]?cart|add|quantity|qty|buy|checkout|order|pay|confirm|delete|"
                       r"remove|action)=", re.I)


def _reload_url(u: str) -> str:
    try:
        from .sizing import mask_cart_links
        parts = urllib.parse.urlsplit(u)
        if mask_cart_links(u) != u:
            return f"{parts.scheme}://{parts.netloc}/"
        if parts.query and _ACTION_Q.search(parts.query):
            return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        pass
    return u


def _masked(text: Any) -> str:
    try:
        from .sizing import mask_cart_links
        out = mask_cart_links(text)
        return cloud_browser.redact(out) if any(v in out for v in cloud_browser.secret_values()) else out
    except Exception:
        return "" if text is None else str(text)


CACHE_DIRS = ("Cache", "Code Cache", "GPUCache", os.path.join("Service Worker", "CacheStorage"))


def _trim_dirs(bids: list[str], open_ids: set[str]) -> dict:
    """Delete the CACHE_DIRS of these businesses' profiles, skipping `_global`, any profile with a context open and anything through a link: {count, bytes, skipped}."""
    root = config.HOME / "browser"
    out: dict[str, Any] = {"count": 0, "bytes": 0, "skipped": []}
    if root.is_symlink() or not root.is_dir():
        return out
    for bid in bids:
        p = root / str(bid)
        if bid == "_global" or "/" in str(bid) or bid in open_ids or p.is_symlink() or not p.is_dir():
            out["skipped"].append(bid)
            continue
        freed = 0
        engines = [p / e_ / sub for e_ in browser_engines.OWNED for sub in ("", "Default")
                   if not (p / e_).is_symlink()] if bid == BOT_BID else []
        for base in (p, p / "Default", *engines):
            if base.is_symlink() or not base.is_dir():
                continue
            for c in CACHE_DIRS:
                d = base / c
                if d.is_symlink() or not d.is_dir():
                    continue
                for here, _dirs, files in os.walk(d, followlinks=False):
                    for f in files:
                        try:
                            freed += os.lstat(os.path.join(here, f)).st_size
                        except OSError:
                            pass
                shutil.rmtree(d, ignore_errors=True)
        if freed:
            out["count"] += 1
            out["bytes"] += freed
    return out


def trim_cache(bids: list[str], timeout: float = 120) -> dict:
    """Maintenance's browser_cache: the caches of businesses with no open browser."""
    fut: Future = Future()
    with _lock:
        if _thread is None or not _thread.is_alive():
            return _trim_dirs(list(bids), set())
        _q.put(("trim_cache", {"business_ids": list(bids)}, fut))
    return fut.result(timeout=timeout)


def robot_used(bid: str, within_s: float, skip=None) -> bool:
    """A robot run of this business, still active, sent an `hcb browser` command in the last `within_s` seconds (the business has ONE page: a cart a robot fills in it waits for that run — sizing._busy)."""
    now = time.time()
    seen = {rid: ts for rid, ts in (_robot_use.get(bid) or {}).items() if now - ts <= within_s}
    if not seen:
        return False
    marks = ",".join("?" for _ in seen)
    try:
        live = [r["id"] for r in db.q(f"SELECT id FROM runs WHERE id IN ({marks}) AND status IN ('queued','running')",
                                      list(seen))]
    except Exception:
        return False
    return any(not (skip and skip(rid)) for rid in live)


def call(cmd: str, timeout: float = 90, **args: Any) -> dict:
    if args.get("business_id") == BOT_BID and cmd not in NO_LAUNCH_CMDS and BOT_BID not in _backends:
        why = bot_hold()
        if why:
            raise Held(f"the bot's browser waits: {why}")
    fut: Future = Future()
    _put(cmd, args, fut, start=True)
    try:
        res = fut.result(timeout=timeout)
    except TimeoutError:
        if fut.cancel():
            raise TimeoutError(f"browser busy: `{cmd}` waited {timeout:.0f} s for the shared browser worker"
                               f"{_held_note(args.get('business_id'))}") from None
        if not fut.done():
            raise TimeoutError(f"browser: `{cmd}` got no answer from the page in {timeout:.0f} s — it is still loading "
                               f"or not responding (a page that holds the browser {STUCK_S // 60} min is closed by the "
                               "app; the next command then opens a fresh browser)") from None
        res = fut.result()
    bid, rid = args.get("business_id"), args.get("run_id")
    if bid and rid and not args.get("manual"):
        now = time.time()
        with _use_lock:
            _robot_use[bid] = {**{r: t for r, t in (_robot_use.get(bid) or {}).items() if now - t < ROBOT_USE_KEEP_S},
                               rid: now}
    if bid == BOT_BID:
        return res
    if cmd == "shot":
        events.emit("tool", _masked(f"browser screenshot: {res.get('title') or ''} {res.get('url')}"), run_id=rid,
                    business_id=bid, data={"screenshot_id": res["screenshot_id"]})
        events.state(bid, "browser")
    elif cmd in ("open", "click", "nav", "mouse") and not args.get("manual"):
        events.emit("tool", f"browser {cmd}: {_masked(res.get('url'))}", run_id=rid, business_id=bid)
    return res


def manual(bid: str, cmd: str, **args: Any) -> dict:
    take(bid)
    link_ahead(bid, cmd, args.get("url") if cmd == "open" else None, initiator="member")
    res = call(cmd, business_id=bid, manual=True, timeout=60, **args)
    if cmd in ("open", "nav", "tab_new") and res.get("url") and bid != BOT_BID:
        events.emit("tool", f"member navigated the browser: {_masked(res.get('url'))}", business_id=bid)
    return res


def forget(bid: str) -> None:
    """A deleted business: close its Chromium and remove the profile."""
    _forgotten.add(bid)
    _frames.pop(bid, None)
    _control.pop(bid, None)
    _robot_use.pop(bid, None)
    pay_mode(bid, None)
    if _thread is not None and _thread.is_alive():
        try:
            call("close", business_id=bid, forget=True, timeout=30)
            return
        except Exception:
            pass
    cloud_browser.forget(bid)
    shutil.rmtree(config.HOME / "browser" / bid, ignore_errors=True)


def backend_of(bid: str) -> dict | None:
    b = _backends.get(bid)
    return dict(b) if b else None


def open_state(bid: str) -> dict:
    b = _backends.get(bid)
    return {"open": bool(b), "where": (b or {}).get("kind"), "since": (b or {}).get("since"),
            "sid": (b or {}).get("sid")}


def backend_view(bid: str | None) -> dict:
    """The Browser tab's and Settings' words about where the browser runs (cloud_browser.view) — cached state only, never a call to Browser Use."""
    return cloud_browser.view(bid, open_kind=_backends.get(bid) if bid else None)


def pinned(bid: str) -> bool:
    return _pinned.get(bid, 0) > time.time()


def awaited(bid: str) -> bool:
    from . import portfolio, sizing
    used, ready = list(_robot_use.get(bid) or {}), portfolio.READY
    marks = lambda v: ",".join("?" * len(v))
    try:
        if db.q1("SELECT id FROM businesses WHERE id=? AND status='needs_user'", (bid,)) or \
                db.q1("SELECT id FROM runs WHERE business_id=? AND status IN ('queued','running') AND "
                      "kind!='scheduler'", (bid,)) or \
                db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND (status='open' OR updated_at>?) "
                      f"AND run_id IN ({marks(used)})", (bid, time.time() - LOCAL_RELEASE_S, *used)):
            return True
        return any(sizing.cart_where({"meta": db.jload(r["meta"], {})}) == "browser" for r in db.q(
            f"SELECT meta FROM trades WHERE business_id=? AND status IN ({marks(ready)})", (bid, *ready)))
    except Exception:
        return True


def handoff_pin(bid: str, on: bool = True) -> None:
    if on:
        _pinned[bid] = time.time() + HANDOFF_PIN_S
    else:
        _pinned.pop(bid, None)


def command_times() -> dict:
    out = {}
    for rung, lst in list(_cmd_times.items()):
        xs = sorted(lst)
        if xs:
            out[rung] = {"n": len(xs), "p50": xs[len(xs) // 2], "p95": xs[min(len(xs) - 1, int(len(xs) * 0.95))],
                         "max": xs[-1]}
    return out


def rung_switches(bid: str) -> int:
    return _switches.get(bid, 0)


def rung_switches_all() -> dict:
    """rung_switches of every business since the app started (browser_link.screen: the state snapshot)."""
    return dict(_switches)



def _member_cdp_kw(pw: Any) -> dict:
    try:
        params = inspect.signature(pw.chromium.connect_over_cdp).parameters
    except (TypeError, ValueError):
        return {}
    return {"no_defaults": True} if "no_defaults" in params else {}


def hand_over(bid: str, sess: dict) -> None:
    with _handed_lock:
        old = _handed.pop(bid, None)
        _handed[bid] = (time.time(), sess)
    if old is not None and old[1].get("id") != sess.get("id"):
        _end_session(old[1]["id"], "replaced")


def _handed_ready(sess: dict) -> bool:
    if (sess.get("device") or {}).get("id") == "seam":
        return True
    try:
        from . import browser_link
        st = browser_link.session(sess["id"])
    except Exception:
        st = None
    return bool(st and st.get("state") == "ready")


def handed(bid: str) -> bool:
    """A session handed over for this business waits for the worker (its link still ready)."""
    with _handed_lock:
        h = _handed.get(bid)
    return bool(h and _handed_ready(h[1]))


def take_handed(bid: str) -> dict | None:
    with _handed_lock:
        h = _handed.pop(bid, None)
    if h is None:
        return None
    if _handed_ready(h[1]):
        return h[1]
    _end_session(h[1]["id"], "unused")
    return None


def _close_member_tabs(sid: str, ids: list[str], alone: bool) -> bool:
    try:
        from . import browser_link
        return browser_link.close_tabs(sid, ids, keep_window=alone)
    except Exception as e:
        print(f"[browser] the robots' tabs not closed on the member's computer: {type(e).__name__}", flush=True)
        return False


def _end_session(sid: str, why: str) -> None:
    try:
        from . import browser_link
        browser_link.stop(sid, why)
    except Exception as e:
        print(f"[browser] a member session not ended: {type(e).__name__}", flush=True)


def member_lock(bid: str) -> threading.Lock:
    with _member_locks_guard:
        return _member_locks.setdefault(str(bid), threading.Lock())


def stays_on_member(bid: str, url: str | None) -> bool:
    if not url:
        return True
    try:
        from . import browser_link
        allowed = browser_link.site_allowed(bid, url)
    except Exception:
        allowed = None
    if allowed is False:
        return False
    r = cloud_browser.site_row(url)
    if (r and r["rung"] == cloud_browser.MEMBER) or cloud_browser.chosen(bid) == cloud_browser.MEMBER:
        return True
    return allowed is True


def _http(url: str | None) -> str | None:
    return url if url and re.match(r"^https?://", url, re.I) else None


def member_target(bid: str, url: str | None) -> str:
    url = _http(url)
    rung, _why = cloud_browser.rung_for(bid, url)
    if rung == cloud_browser.MEMBER:
        return rung
    if url and stays_on_member(bid, url) and not cloud_browser.link_why(bid):
        return cloud_browser.MEMBER
    return rung


def page_url(bid: str | None) -> str:
    b = str(bid or "")
    return _page_url.get(b) or str((frame_meta(b) or {}).get("url") or "")


def link_needed(bid: str | None, cmd: str, url: str | None) -> bool:
    if not bid:
        return False
    b = _backends.get(bid)
    if b is not None and b.get("kind") == cloud_browser.MEMBER:
        if member_link_state(bid) not in ("dead", "dialing"):
            return False
        return member_target(bid, url if cmd == "open" and url else page_url(bid)) == cloud_browser.MEMBER
    if b is not None and (cmd != "open" or not url):
        return False
    if b is None and _parked.get(bid) and not url:
        return False
    left = _left.get((bid, cloud_browser.MEMBER)) if b is None and not (cmd == "open" and url) else None
    if left and left.get("why") == "given_back" and time.time() - left["at"] < PARKED_S and left.get("tabs"):
        return member_target(bid, left["tabs"][min(left["cur"], len(left["tabs"]) - 1)]) == cloud_browser.MEMBER
    rung, _why = cloud_browser.rung_for(bid, url if cmd == "open" else None)
    return rung == cloud_browser.MEMBER


def member_link_state(bid: str | None) -> str:
    b = _backends.get(str(bid or ""))
    if not b or b.get("kind") != cloud_browser.MEMBER:
        return ""
    try:
        from . import browser_link
        if browser_link._seam():
            return "dead" if b.get("dead") else "live"
        st = browser_link.session(b.get("sid") or "")
    except Exception:
        return "live"
    if st is None:
        return "dead"
    return {"ready": "live", "attached": "live", "new": "dialing"}.get(str(st.get("state")), "dead")


def member_link_dead(bid: str | None) -> bool:
    return member_link_state(bid) == "dead"


def member_recover(bid: str, url: str | None, initiator: str = "robot") -> dict:
    from . import browser_link
    b = _backends.get(bid) or {}
    member = b.get("kind") == cloud_browser.MEMBER
    try:
        sess = None
        if member:
            st = browser_link.session(b.get("sid") or "")
            if st and st.get("state") == "dropped":
                try:
                    sess = browser_link.reattach(b["sid"])
                except browser_link.Unavailable as e:
                    if getattr(e, "why", "") in browser_link.NO_NEW_SESSION:
                        raise
        sess = sess or browser_link.start(bid, url or "", initiator=initiator)
    except browser_link.Unavailable as e:
        _tried(bid, e)
        if member and getattr(e, "why", "") in browser_link.COMPUTER_AWAY:
            _post("member_end", business_id=bid, why="offline", sid=b.get("sid") or "")
        raise
    except browser_link.Refused as e:
        _tried(bid, e)
        raise
    _tried(bid, None)
    hand_over(bid, sess)
    return sess


def _device_name(bid: str) -> str:
    try:
        from . import browser_link
        return (browser_link.device_for(bid) or {}).get("name") or "?"
    except Exception:
        return "?"


def _presence(bid: str) -> tuple:
    """(the business's computer, how often its presence changed): a new computer or any change since is news."""
    try:
        from . import browser_link
        did = (browser_link.device_for(bid) or {}).get("id") or ""
        return did, browser_link.presence_epoch(did)
    except Exception:
        return "", 0


def _tried(bid: str, err: BaseException | None) -> None:
    """The outcome of a start or reattach of the business's link (member_recover): one generation more."""
    p = _presence(bid)
    with _member_locks_guard:
        gen = int((_tries.get(bid) or {}).get("gen") or 0) + 1
        _tries[bid] = {"gen": gen, "at": time.time(), "err": err, "presence": p}


def member_tries(bid: str) -> int:
    """The generation of the business's link attempts (one more for each start or reattach that ended)."""
    with _member_locks_guard:
        return int((_tries.get(bid) or {}).get("gen") or 0)


def _again(e: BaseException, retry_at: float) -> BaseException:
    """The same answer again (a copy: the worker re-raises it) with `retry_at`."""
    n = type(e)(str(e), code=getattr(e, "code", None), retry_at=retry_at)
    if getattr(e, "why", ""):
        n.why = e.why
    return n


def member_failed(bid: str, gen: int | None = None) -> BaseException | None:
    from . import browser_link
    with _member_locks_guard:
        t = dict(_tries.get(bid) or {})
    e = t.get("err")
    if not isinstance(e, browser_link.Unavailable):
        return None
    now = time.time()
    ra = float(getattr(e, "retry_at", 0.0) or 0.0)
    if gen is not None and t["gen"] != gen and e.code != "link_pending":
        return _again(e, ra if ra > now else 0.0)
    if e.code != "link_failed":
        return None
    until = ra or t["at"] + browser_link.HANDSHAKE_FIRST_S
    if until <= now or _presence(bid) != t["presence"]:
        return None
    return _again(e, until)


def link_ahead(bid: str, cmd: str, url: str | None, initiator: str = "robot") -> bool:
    if not bid or not link_needed(bid, cmd, url) or handed(bid):
        return False
    failed = member_failed(bid)
    if failed is not None:
        raise failed
    gen = member_tries(bid)
    lock = member_lock(bid)
    if not lock.acquire(timeout=LINK_LOCK_WAIT_S):
        W = cloud_browser.WORDS
        raise MemberConnecting(W["member_connecting_manual"] if initiator != "robot" else
                               W["member_connecting_cmd"].format(device=_device_name(bid)))
    try:
        if handed(bid) or not link_needed(bid, cmd, url):
            return False
        failed = member_failed(bid, gen)
        if failed is not None:
            raise failed
        member_recover(bid, url, initiator=initiator)
        return True
    finally:
        lock.release()


def member_dropped(bid: str) -> bool:
    try:
        from . import browser_link
        if browser_link._seam():
            return True
        st = browser_link.session((_backends.get(bid) or {}).get("sid") or "")
    except Exception:
        return False
    return bool(st and st.get("state") == "dropped")


def recover_later(bid: str, initiator: str, url: str | None = None, new: bool = False) -> bool:
    lock = member_lock(bid)
    if lock.locked():
        return True
    if member_failed(bid) is not None:
        return False
    if not new and not member_dropped(bid):
        return False
    now = time.time()
    with _member_locks_guard:
        if now - _recovering.get(bid, 0.0) < RECOVER_EVERY_S:
            return lock.locked() or handed(bid)
        _recovering[bid] = now

    def run() -> None:
        if not lock.acquire(blocking=False):
            return
        try:
            if handed(bid) or (not new and member_link_state(bid) != "dead"):
                return
            member_recover(bid, url, initiator=initiator)
        except Exception as e:
            print(f"[browser] {bid}: the member's link not recovered in the background: "
                  f"{type(e).__name__}: {cloud_browser.redact(e)}", flush=True)
        finally:
            lock.release()

    threading.Thread(target=run, daemon=True, name="browser-link-recover").start()
    return True


def on_member(bid: str | None) -> bool:
    """The business's browser is open on the member's own computer."""
    return bool(bid) and (_backends.get(str(bid)) or {}).get("kind") == cloud_browser.MEMBER


def handoff_member(bid: str, mode: str, device: str, inferred: bool = False) -> None:
    _member_handoff[bid] = {"mode": mode, "device": device, "at": time.time(),
                            **({"inferred": True} if inferred else {})}
    take(bid)
    handoff_pin(bid)


def taken_over(bid: str, inferred: bool = False) -> None:
    h = _member_handoff.get(bid) or {}
    handoff_member(bid, "signin", h.get("device") or (_backends.get(bid) or {}).get("device") or "",
                   inferred=inferred and (not h or bool(h.get("inferred"))))


def inferred_handoff_end(bid: str, why: str, release_control: bool = True) -> bool:
    h = _member_handoff.get(bid)
    if not h or not h.get("inferred"):
        return False
    _member_handoff.pop(bid, None)
    handoff_pin(bid, on=False)
    if release_control:
        release(bid, reason=why)
    return True


def member_handoff(bid: str) -> dict | None:
    h = _member_handoff.get(bid)
    return dict(h) if h else None


def on_give_back(fn) -> None:
    """app.py's give-back (it answers the open hand-off, session or Vault question): give_back runs it."""
    _give_back_hook[:] = [fn]


def give_back(bid: str, who: str | None = None, task: int | None = None, source: str = "app") -> dict:
    who = who or caller.MEMBER
    h = _member_handoff.pop(bid, None)
    if h and source != "computer":
        try:
            from . import browser_link
            browser_link.give_back(bid)
        except Exception as e:
            print(f"[browser] {bid}: the member's computer was not told of the give-back "
                  f"({cloud_browser.redact(e)})", flush=True)
    fn = _give_back_hook[0] if _give_back_hook else None
    if fn is not None:
        out = fn(bid, who, task)
    else:
        out = release(bid, reason="given back by the member")
        handoff_pin(bid, on=False)
    if h and h.get("mode") == "signin" and on_member(bid):
        _post("member_end", business_id=bid, why="given_back")
    return out


def lease_facts(bid: str) -> dict:
    return {"busy": bid in _busy, "human": bid in _control or pinned(bid), "pay": bid in _pay_mode,
            "idle_s": round(max(time.time() - _last_cmd.get(bid, time.time()), 0.0), 1)}


def parked_rung(bid: str) -> str | None:
    """The rung of a leased browser the pool took back whose tabs its next command reopens (agent_api asks a lease on it for a command that opens no URL), or None."""
    p = _parked.get(bid)
    return p["rung"] if p and time.time() - p["at"] < PARKED_S else None


def lease_yield(bid: str) -> None:
    """The hub asks this business's leased cloud browser back (someone with a higher class waits): it closes at its next quiet moment (the worker's `yield`)."""
    _post("yield", business_id=bid)


def run_ended(bid: str, run_id: str | None = None) -> None:
    if not bid:
        return
    used = _robot_use.get(bid) or {}
    if run_id and run_id not in used:
        return
    if robot_used(bid, RUN_END_RELEASE_S, skip=lambda r: r == run_id):
        return
    _run_ended[bid] = time.time()


def backend_changed(bid: str | None = None) -> None:
    _post("rebackend", **({"business_id": bid} if bid else {}))
    for b_ in ([bid] if bid else list(_backends)):
        _state(b_)
