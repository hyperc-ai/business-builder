from __future__ import annotations

import re
import urllib.parse
from typing import Any

SEGMENT_RE = re.compile(r"^[A-Za-z][A-Za-z-]{0,24}$")
SEGS_MAX = 3
EVENTS_MAX = 300
RECORD_MAX_S = 1800
PRESS_TIMEOUT_MS = 300
FIELD_TIMEOUT_MS = 1000
DIGITS_MAX = 8
SPLIT_MIN = 4
SELECTOR_MAX = 120

WEBMAIL = {"mail.google.com": "gmail", "outlook.live.com": "outlook", "mail.yahoo.com": "yahoo",
           "www.icloud.com": "icloud", "app.fastmail.com": "fastmail"}

PATH_CLASSES = (
    ("callback", re.compile(r"(?i)(?:^|/)(?:callback|oauth2?callback|cb|redirect|return|complete)(?:/|$)")),
    ("verify", re.compile(r"(?i)(?:^|/)(?:verify|verification|2fa|mfa|otp|challenge|two-factor|code|confirm)"
                          r"(?:/|$|-)")),
    ("login", re.compile(r"(?i)(?:^|/)(?:log-?in|log-?on|sign-?in|sign-?on|signin|sso|auth|authorize|identifier|"
                         r"session|sessions|account-?login|ap|servicelogin)(?:/|$|-)")),
    ("account", re.compile(r"(?i)(?:^|/)(?:account|accounts|my-?account|dashboard|profile|home|me|settings)(?:/|$)")),
)
FIELD_KINDS = ("password", "code", "identifier", "other")
NAME_CLASSES = (("password", r"pass"), ("code", r"otp|code|2fa|token|pin"), ("identifier", r"email|user|login"))
PRESS_CLASSES = (
    ("provider:google", r"\bgoogle\b"), ("provider:apple", r"\bapple\b"), ("provider:github", r"\bgithub\b"),
    ("provider:microsoft", r"\bmicrosoft\b|\boutlook\b"),
    ("passkey", r"passkey|security key|face id|touch id|windows hello|webauthn"),
    ("wallet_qr", r"walletconnect|wallet connect|\bqr\b"),
    ("wallet", r"metamask|phantom|coinbase wallet|connect wallet|\bwallet\b"),
    ("send_code", r"send (me )?(a |the )?code|e-?mail me|text me|get (a )?code|send link|magic link|email a code"),
    ("verify", r"\bverify\b|\bconfirm\b|submit code"),
    ("allow", r"\ballow\b|\baccept\b|\bauthori[sz]e\b|\bapprove\b"),
    ("sign_in", r"sign ?in|log ?in|sign on|\blogin\b"),
    ("continue", r"\bcontinue\b|\bproceed\b"),
    ("next", r"\bnext\b"),
)
PRESS_LABELS = tuple(c for c, _ in PRESS_CLASSES) + ("other",)
ROLES = ("button", "submit", "link", "other")

FIELD_JS = r"""(e, rx) => {
  if (!e || e === document.body || e === document.documentElement) return null;
  const tag = e.tagName;
  if (tag === 'IFRAME' || tag === 'FRAME') return {iframe: true};
  const at = (k) => (e.getAttribute && e.getAttribute(k)) || '';
  const words = [at('name'), at('id'), at('placeholder'), at('aria-label')].join(' ');
  let nc = '';
  for (const [cls, src] of rx) { if (new RegExp(src, 'i').test(words)) { nc = cls; break; } }
  const ml = parseInt(at('maxlength'), 10);
  let split = 0;
  if (ml === 1 && tag === 'INPUT') {
    const box = e.form || (e.parentElement && e.parentElement.parentElement) || e.parentElement;
    if (box) split = box.querySelectorAll('input[maxlength="1"]').length;
  }
  const id = at('id'), nm = at('name');
  const sel = /^[A-Za-z][\w-]{0,60}$/.test(id) ? '#' + id : (/^[\w-]{1,60}$/.test(nm) ? '[name="' + nm + '"]' : '');
  return {tag: tag.toLowerCase(), type: (tag === 'INPUT' ? (at('type') || 'text') : '').toLowerCase(),
          autocomplete: at('autocomplete').toLowerCase().slice(0, 80), inputmode: at('inputmode').toLowerCase(),
          maxlength: (ml > 0 && ml <= 8) ? ml : 0, name_class: nc, split: split, sel: sel,
          editable: tag === 'INPUT' || tag === 'TEXTAREA' || !!e.isContentEditable};
}"""
PRESS_JS = r"""([x, y, rx]) => {
  let e = document.elementFromPoint(x, y);
  if (!e) return {role: 'other', cls: 'other', sel: ''};
  const b = e.closest ? e.closest('button, [role=button], input[type=submit], input[type=button], a') : null;
  if (!b) return {role: 'other', cls: 'other', sel: ''};
  const tag = b.tagName;
  const role = tag === 'A' ? 'link' : ((tag === 'INPUT' || b.getAttribute('type') === 'submit') ? 'submit' : 'button');
  const text = ((b.innerText || b.value || '') + ' ' + (b.getAttribute('aria-label') || '') + ' ' +
                (b.getAttribute('title') || '')).slice(0, 200);
  let cls = 'other';
  for (const [c, src] of rx) { if (new RegExp(src, 'i').test(text)) { cls = c; break; } }
  const id = b.getAttribute('id') || '', nm = b.getAttribute('name') || '';
  const sel = /^[A-Za-z][\w-]{0,60}$/.test(id) ? '#' + id : (/^[\w-]{1,60}$/.test(nm) ? '[name="' + nm + '"]' : '');
  return {role: role, cls: cls, sel: sel};
}"""



def _site(host: str | None) -> str:
    from .browser import site
    return site(host) if host else ""


def _same_site(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and _site(a) == _site(b)


def sso_hosts() -> dict[str, dict]:
    from .vault import SSO_HOSTS
    return SSO_HOSTS


def sso_provider(host: str | None, sso: dict | None = None) -> str:
    h = (host or "").lower()
    for p, hosts in (sso if sso is not None else sso_hosts()).items():
        if h and h in hosts:
            return p
    return ""


def sso_signin(host: str | None, path: str | None, sso: dict | None = None) -> str:
    h = (host or "").lower()
    if not h:
        return ""
    for p, hosts in (sso if sso is not None else sso_hosts()).items():
        if h in hosts:
            try:
                return p if re.search(hosts[h] or r"^/", _path_of(path or "/") or "/") else ""
            except re.error:
                return ""
    return ""


REC_SIGNIN_PATHS = {"google": r"^/gsi(/|$)"}
PROVIDER_SITES = {"google": ("google.com", "youtube.com"),
                  "microsoft": ("microsoft.com", "microsoftonline.com", "live.com", "office.com", "office365.com"),
                  "apple": ("apple.com", "icloud.com"), "github": ("github.com",)}


def rec_signin(host: str | None, path: str | None, sso: dict | None = None) -> str:
    p = sso_signin(host, path, sso)
    if p:
        return p
    prov = sso_provider(host, sso)
    rx = REC_SIGNIN_PATHS.get(prov) if prov else None
    try:
        return prov if rx and re.search(rx, _path_of(path or "/") or "/") else ""
    except re.error:
        return ""


def provider_site(host: str | None, sso: dict | None = None) -> str:
    s = _site((host or "").lower())
    if not s:
        return ""
    for p, hosts in (sso if sso is not None else sso_hosts()).items():
        if any(_site(h) == s for h in hosts):
            return p
    for p, sites in PROVIDER_SITES.items():
        if s in sites:
            return p
    return ""


def _secretish(text: str) -> bool:
    from . import vault
    return bool(text) and (vault.looks_like_key(text) or vault.contains_known(text))



def segment_ok(seg: str) -> bool:
    s = str(seg or "")
    return bool(SEGMENT_RE.match(s)) and not _secretish(s)


def _path_of(path_or_url: str) -> str:
    s = str(path_or_url or "")
    if re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
        try:
            return urllib.parse.urlsplit(s).path or "/"
        except ValueError:
            return "/"
    return s.split("?", 1)[0].split("#", 1)[0]


def segments(path_or_url: str, limit: int | None = SEGS_MAX) -> list[str]:
    """The path's segments through the filter (`*` for one that fails it) — at most `limit`; never the query or the fragment."""
    segs = [x for x in _path_of(path_or_url).split("/") if x]
    out = [x if segment_ok(x) else "*" for x in segs]
    return out[:limit] if limit else out


def filter_path(path: str) -> str:
    """A path with every segment that fails `segment_ok` as `*` (the recorder keeps structure only)."""
    return "/" + "/".join(segments(path, None))


def path_class(path_or_url: str) -> str:
    """login | callback | verify | account | other — from the path alone (never the query)."""
    p = _path_of(path_or_url)
    for cls, rx in PATH_CLASSES:
        if rx.search(p):
            return cls
    return "other"



def name_class(words: str) -> str:
    for cls, src in NAME_CLASSES:
        if re.search(src, words or "", re.I):
            return cls
    return ""


def classify_field(attrs: dict | None) -> dict:
    a = attrs if isinstance(attrs, dict) else {}
    typ = str(a.get("type") or "").lower()
    ac = str(a.get("autocomplete") or "").lower()
    im = str(a.get("inputmode") or "").lower()
    nc = str(a.get("name_class") or "")
    try:
        ml = int(a.get("maxlength") or 0)
    except (TypeError, ValueError):
        ml = 0
    try:
        split = int(a.get("split") or 0)
    except (TypeError, ValueError):
        split = 0
    if a.get("editable") is False:
        return {"field": "other"}
    out: dict[str, Any]
    if typ == "password" or re.search(r"\b(current|new)-password\b", ac):
        out = {"field": "password"}
    elif "one-time-code" in ac or (im == "numeric" and 0 < ml <= DIGITS_MAX) or nc == "code" or split >= SPLIT_MIN:
        out = {"field": "code"}
        if split >= SPLIT_MIN:
            if split <= DIGITS_MAX:
                out["digits"] = split
        elif 0 < ml <= DIGITS_MAX and ml > 1:
            out["digits"] = ml
    elif typ == "email" or re.search(r"\b(username|email)\b", ac) or nc == "identifier":
        out = {"field": "identifier"}
    else:
        out = {"field": "other"}
    return out


def classify_press(text: str) -> str:
    """A button's label class (PRESS_CLASSES, first match) — the page applies the same patterns: the worker never reads the text."""
    for cls, src in PRESS_CLASSES:
        if re.search(src, text or "", re.I):
            return cls
    return "other"


def clean_selector(sel: Any) -> str:
    s = str(sel or "")
    if not s or len(s) > SELECTOR_MAX:
        return ""
    if not (re.fullmatch(r"#[A-Za-z][\w-]{0,60}", s) or re.fullmatch(r'\[name="[\w-]{1,60}"\]', s)):
        return ""
    return "" if _secretish(s) else s



def webmail_preset(host: str | None) -> str:
    return WEBMAIL.get((host or "").lower(), "")


def kept(host: str | None, site: str, *, popup: bool = False, sso: dict | None = None,
         path: str | None = None) -> str:
    h = (host or "").lower()
    if h and webmail_preset(h):
        return "webmail"
    if h and (sso_provider(h, sso) if path is None else rec_signin(h, path, sso)):
        return "sso"
    if h and site and _same_site(h, site):
        return "site"
    if popup:
        return "popup"
    return ""


def nav_event(host: str, path_or_url: str, *, webmail: bool = False) -> dict:
    if webmail:
        return {"kind": "nav", "host": host}
    ev = {"kind": "nav", "host": host, "path_class": path_class(path_or_url), "segs": segments(path_or_url)}
    if len(segments(path_or_url, None)) > SEGS_MAX:
        ev["more"] = 1
    return ev


def is_signin(events: list[dict], sso: dict | None = None) -> bool:
    """A password or code field, or a provider's sign-in page (an event the hook marked `sso`: its exact host on its sign-in path — never any page of github.com) — only then is a recording written."""
    for e in events or []:
        if e.get("kind") == "field" and e.get("field") in ("password", "code"):
            return True
        if e.get("kind") in ("nav", "field", "press", "popup") and e.get("sso") and sso_provider(e.get("host"), sso):
            return True
    return False



WALLET_QR_WHY = "scan the QR with your phone wallet"


def _pick_mailbox(preset: str, mailboxes: list[dict] | None) -> str:
    if not preset or not mailboxes:
        return ""
    from . import mailbox as _mb
    want = next((p for p in _mb.PRESETS if p["key"] == preset), None)
    hits = []
    for m in mailboxes:
        host = str(m.get("host") or "").lower()
        if (want and want.get("host") and host == want["host"]) or \
                (preset == "gmail" and m.get("source") == "hyperc_gmail"):
            hits.append(str(m.get("name") or ""))
    hits = sorted(x for x in hits if x)
    return hits[0] if hits else ""


def infer(events: list[dict], site: str, *, mailboxes: list[dict] | None = None, sso: dict | None = None) -> dict:
    sso = sso if sso is not None else sso_hosts()
    steps: list[dict] = []
    unsupported = False
    cur: dict | None = None
    code: dict | None = None
    sso_st: dict | None = None
    mail_preset = ""
    site_popup = False

    def close_cur() -> None:
        nonlocal cur
        cur = None

    def close_code() -> None:
        nonlocal code
        code = None

    def finish_sso(keep: bool) -> None:
        nonlocal sso_st
        if sso_st is None:
            return
        st = sso_st["step"]
        if not keep:
            if st in steps:
                steps.remove(st)
        else:
            st["session"] = not sso_st["typed"]
            st.pop("_pending", None)
        sso_st = None

    def start_sso(provider: str, opened: bool, typed: bool = False, seen: bool = False, start: str = "") -> None:
        nonlocal sso_st
        st: dict[str, Any] = {"type": "sso", "provider": provider, "session": False, "_pending": True}
        if start:
            st["fields"] = {"start": start}
        steps.append(st)
        sso_st = {"step": st, "opened": opened, "typed": typed, "seen": seen}

    for e in events or []:
        if not isinstance(e, dict):
            continue
        k = e.get("kind")
        host = str(e.get("host") or "").lower()
        prov = sso_provider(host, sso) if e.get("sso") else ""
        on_site = bool(host) and _same_site(host, site) and not prov and not webmail_preset(host)
        if k == "press":
            lc = str(e.get("label_class") or "other")
            if on_site:
                if lc.startswith("provider:"):
                    close_cur()
                    close_code()
                    if sso_st is not None:
                        finish_sso(sso_st["opened"] or sso_st["seen"])
                    start_sso(lc.split(":", 1)[1], True, start=clean_selector(e.get("sel")))
                elif lc in ("passkey", "wallet"):
                    unsupported = True
                elif lc == "wallet_qr":
                    if not any(s.get("type") == "member_step" for s in steps):
                        steps.append({"type": "member_step", "why": WALLET_QR_WHY})
                elif lc in ("sign_in", "next", "continue", "send_code") and cur is not None:
                    sel = clean_selector(e.get("sel"))
                    if sel:
                        cur.setdefault("fields", {})["submit"] = sel
                elif lc == "verify" and code is not None:
                    sel = clean_selector(e.get("sel"))
                    if sel:
                        code.setdefault("fields", {})["submit"] = sel
        elif k == "popup":
            site_popup = _same_site(e.get("opener_host"), site) and not webmail_preset(e.get("opener_host"))
            if site_popup and sso_st is not None and not sso_st["opened"] and not sso_st["seen"]:
                sso_st["opened"] = True
            if prov and site_popup:
                if sso_st is None:
                    start_sso(prov, True, seen=True)
                elif sso_st["step"]["provider"] == prov or not sso_st["seen"]:
                    sso_st["seen"] = sso_st["opened"] = True
                    sso_st["step"]["provider"] = prov
                close_cur()
        elif k == "popup_closed":
            if sso_st is not None and (sso_st["seen"] or sso_st["opened"]) and \
                    _same_site(e.get("opener_host"), site):
                finish_sso(True)
        elif k == "nav":
            wm = webmail_preset(host)
            if wm:
                if sso_st is not None and not sso_st["opened"]:
                    finish_sso(False)
                elif sso_st is not None:
                    finish_sso(True)
                mail_preset = wm
                close_cur()
            elif prov:
                if sso_st is None:
                    start_sso(prov, bool(e.get("pop")) and site_popup, seen=True)
                elif sso_st["step"]["provider"] == prov or not sso_st["seen"]:
                    sso_st["seen"] = True
                    sso_st["step"]["provider"] = prov
                close_cur()
            elif on_site:
                if sso_st is not None and (sso_st["seen"] or sso_st["opened"]) and not e.get("pop"):
                    finish_sso(True)
                if e.get("path_class") not in ("verify", "login"):
                    close_code()
        elif k == "field":
            f = str(e.get("field") or "other")
            if prov and f in ("identifier", "password", "code"):
                if sso_st is None:
                    start_sso(prov, bool(e.get("pop")) and site_popup, typed=True, seen=True)
                else:
                    sso_st["typed"] = True
                    sso_st["seen"] = True
                close_cur()
            elif on_site and f in ("identifier", "password"):
                if sso_st is not None:
                    finish_sso(sso_st["opened"] or sso_st["seen"])
                close_code()
                if cur is None or (f == "identifier" and cur.get("password")):
                    cur = {"type": "credentials", "site": host, "identifier": False, "password": False}
                    steps.append(cur)
                cur[f] = True
                sel = clean_selector(e.get("sel"))
                if sel:
                    cur.setdefault("fields", {}).setdefault(f, sel)
            elif on_site and f == "code":
                if sso_st is not None:
                    finish_sso(sso_st["opened"] or sso_st["seen"])
                close_cur()
                if code is None:
                    code = {"type": "code", "source": "email" if mail_preset else "ask"}
                    if mail_preset:
                        code["preset"] = mail_preset
                        mb = _pick_mailbox(mail_preset, mailboxes)
                        if mb:
                            code["mailbox"] = mb
                    mail_preset = ""
                    steps.append(code)
                if e.get("digits") and "digits" not in code:
                    code["digits"] = int(e["digits"])
                sel = clean_selector(e.get("sel"))
                if sel:
                    code.setdefault("fields", {}).setdefault("code", sel)
    if sso_st is not None:
        finish_sso(sso_st["opened"] or (sso_st["seen"] and sso_st["typed"]))
    for s in steps:
        s.pop("_pending", None)
    return {"steps": _retries(steps), "unsupported": unsupported}


def _retries(steps: list[dict]) -> list[dict]:
    out: list[dict] = []
    for s in steps:
        last = out[-1] if out else None
        if last is not None and s.get("type") == last.get("type") == "credentials" and \
                _same_site(s.get("site"), last.get("site")):
            m = {**last, "identifier": bool(last.get("identifier") or s.get("identifier")),
                 "password": bool(last.get("password") or s.get("password"))}
            f = {**(last.get("fields") or {}), **(s.get("fields") or {})}
            if f:
                m["fields"] = f
            out[-1] = m
        elif last is not None and s.get("type") == last.get("type") == "sso" and \
                s.get("provider") == last.get("provider"):
            m = dict(s)
            f = {**(last.get("fields") or {}), **(s.get("fields") or {})}
            if f:
                m["fields"] = f
            out[-1] = m
        else:
            out.append(s)
    return out


def recipe_steps(steps: list[dict], *, credentials: list[str] | None = None, sso: dict | None = None,
                 taken: set[str] | None = None) -> list[dict]:
    out: list[dict] = []
    taken = set(taken or ())
    for s in steps or []:
        t = s.get("type")
        if t == "credentials":
            st: dict[str, Any] = {"type": "credentials", "entry": (credentials or [""])[0]}
            f = {k: v for k, v in (s.get("fields") or {}).items() if k in ("identifier", "password", "submit") and v}
        elif t == "sso":
            p = str(s.get("provider") or "")
            if s.get("session"):
                entry = ""
            else:
                names = list((sso or {}).get(p) or [])
                if names:
                    entry = names[0]
                else:
                    entry, n = f"{p}-login", 2
                    while entry in taken:
                        entry, n = f"{p}-login-{n}", n + 1
            st = {"type": "sso", "provider": p, "entry": entry}
            f = {k: v for k, v in (s.get("fields") or {}).items() if k == "start" and v}
        elif t == "code":
            st = {"type": "email_code", "entry": str(s.get("mailbox") or "")}
            f = {k: v for k, v in (s.get("fields") or {}).items() if k in ("code", "submit") and v}
        elif t == "member_step":
            st = {"type": "member_step", "why": str(s.get("why") or WALLET_QR_WHY)}
            f = {}
        else:
            continue
        if f:
            st["fields"] = f
        out.append(st)
    return out


def summary_parts(steps: list[dict]) -> list[dict]:
    """[{type, site?, identifier?, password?, provider?, session?, digits?, source?, why?}] — what the give-back card's summary sentence is built from (browser_logins.rec_summary; structure only)."""
    keep = ("type", "site", "identifier", "password", "provider", "session", "digits", "source", "why")
    return [{k: s[k] for k in keep if k in s} for s in steps or [] if isinstance(s, dict)]


def first_login_path(events: list[dict], site: str) -> tuple[str, str]:
    for e in events or []:
        if e.get("kind") == "nav" and _same_site(e.get("host"), site) and e.get("path_class") == "login" and \
                not e.get("sso") and not e.get("more") and not webmail_preset(e.get("host")):
            segs = e.get("segs") or []
            if segs and "*" not in segs:
                return str(e.get("host") or "").lower(), "/" + "/".join(segs)
    return "", "/"

