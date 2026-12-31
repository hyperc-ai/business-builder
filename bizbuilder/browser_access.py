from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import threading
import time
import urllib.parse
import zlib
from typing import Any

from . import browser_forms, secretscan

APP_ONLY = ("mark_read", "grant_open", "expect_return", "end_return")
READS = ("text", "elements", "form_probe", "accept_probe", "shot")
PRESSES = ("click", "press", "key", "mouse", "submit", "check", "select")
REFUSED = ("eval", "save_image", "cu_shot", "drag")
DOWNLOAD_MAX = 64 * 1024
DOWNLOAD_S = 12.0
QUERY_MAX = 8192
KNOWN_MAX = 400
IDS_MAX = 20
SELECTORS = ("selector", "opener", "form",
             "identifier", "password", "code", "submit", "chooser", "chooser_other")
WAIT_TEXTS = ("Sign in", "Log in", "Sign out", "Log out", "Continue", "Next", "Save", "Saved", "Create", "Created", "Submit", "Confirm",
              "Allow", "Authorize", "Approve", "Install", "Client ID", "Client secret", "Secret", "API key", "Access token", "Copy",
              "Show", "Reveal", "Generate", "Settings", "Applications", "Apps", "Dashboard", "Developer", "Success", "Error")
KEYS = ("Tab", "Shift+Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown", "Home", "End", "Backspace",
        "Delete", "Enter", "NumpadEnter", "Space", " ")

WORDS = {
    "off": "refused: this workspace keeps no access to websites",
    "app_only": "refused: `{cmd}` is the app's own command",
    "value": "[value {n}: {len} characters, next to “{label}”]",
    "value_bare": "[value {n}: {len} characters]",
    "cmd": "refused: `{cmd}` is not available while you set up an access: these pages may show a key. Use `hcb browser text`, `elements`, "
           "`click`, `type` and `shot`",
    "key": "refused: “{key}” is not available while you set up an access. These keys are: {keys}, and single letters",
    "typed": "refused: this text holds characters that no key types",
    "button": "refused: only the left mouse button is available while you set up an access",
    "selector": "refused: “{sel}” is no selector you can use here. Take one the app gave you (from the form, or `@h1`), or plain CSS: "
                "a tag, #id, .class or [name=…], with a space or > between them",
    "handle": "“{sel}” is not a selector the app gave you: read the page again (`hcb browser elements`)",
    "wait_selector": "refused: `wait` takes a tag, #id, .class, [name=…] or a selector the app gave you here",
    "wait_text": "refused: `wait` takes one of these texts here: {texts}. Or wait for a selector (a tag, #id, .class, [name=…])",
    "slow": "it did not appear on the page, or was not ready, in time: look again (`hcb browser text`)",
    "several": "the selector fits several things on the page: take a longer one",
    "moving": "the page changed meanwhile: look again (`hcb browser text`), then repeat it",
    "bad_selector": "the browser cannot read this selector",
    "net": "the page did not open ({code})",
    "failed": "the browser could not do that on this page: look again (`hcb browser text`)",
    "no_hosts": "the pages the value may stand on must be named",
    "value_gone": "value {n} is not on the page now: read the page again (`hcb browser text`) and take the number it says",
    "value_host": "value {n} stands on a page of {host}, not on the site's own pages",
    "read_host": "that is on a page of {host}, not on the site's own pages",
    "read_none": "nothing to read there",
    "read_several": "several values stand there ({values}): name one by its number",
    "read_words": "words stand there, not one value: name the value by its number, or an element that holds nothing else",
    "read_member": "a password field on the member's own computer is never read",
    "download_member": "a file cannot be read this way on the member's own computer: open the page that shows the value",
    "download_none": "the click brought no file: name the button or link that saves it",
    "download_big": "the file is larger than {kb} KB: it is no key",
    "download_kind": "the file is no text: only a small text or JSON file is read",
    "return_member": "the approval cannot be received while this browser runs on the member's own computer: the member allows the access "
                     "themselves",
    "return_none": "this browser cannot receive the approval: the member allows the access themselves",
    "return_address": "the return address must be a full https address",
    "return_first": "nobody waits for this approval any more: begin it again",
    "no_quiet": "this browser cannot be kept from saving files: the access cannot be set up in it",
    "wall": "the site stopped the browser at a check for robots",
}


def words(key: str, /, **kw: Any) -> str:
    return WORDS[key].format(**kw)


SCAN_JS = "dots => {" + browser_forms._LIB + browser_forms._DRAWN + r"""
  const units = [], KEYS = /secret|token|key|password|passphrase|credential|\bid\b|:\s*$/i; let buf = '', box = 0, head = '', top = 0;
  const add = u => { if (units.length < 8000) units.push({...u, ...(box ? {c: 1} : {}), ...(top ? {b: 1} : {})}); };
  const flush = () => { const t = buf.replace(/[\s\u00a0]+/g, ' ').trim(); buf = '';
    if (/[^\s\u0001]/.test(t)) add({t: t.slice(0, 60000), ...(head ? {h: head} : {})}); };
  const mono = s => /mono|courier|consolas|menlo/i.test(s.fontFamily);
  const column = td => { const tr = td.parentElement, tb = td.closest('table'); if (!tr || !tb) return '';
    const row = tb.tHead ? tb.tHead.rows[tb.tHead.rows.length - 1] : tb.rows[0]; const c = row && row !== tr && row.cells[td.cellIndex];
    return c && (tb.tHead || c.tagName === 'TH') ? words(c, 80) : ''; };
  // a text split over equal boxes (one box a letter, or a group of them): its parts
  const split = e => { const k = [...e.children]; if (e.shadowRoot || k.length < 2 || k.length > 400) return null;
    if (/^(TD|TH|TR|LI|A|BUTTON|OPTION|INPUT|TEXTAREA|SELECT|IMG|IFRAME|CANVAS)$/i.test(k[0].tagName)) return null;
    for (const c of e.childNodes) if (c.nodeType === 3 && !/^[\s\u00a0\-\u2010-\u2015.\u00b7]*$/.test(c.data)) return null;
    const p = []; for (const c of k) { if (c.tagName !== k[0].tagName || c.className !== k[0].className || c.shadowRoot ||
        c.querySelector('input,textarea,select,button,a,img,canvas,iframe')) return null;
      const t = (c.textContent || '').trim(); if (!/^\S{1,12}$/.test(t) || (t.length > 2 && KEYS.test(t))) return null; p.push(t); }
    const t = p.join(''); return t.length >= 6 && (/\d/.test(t) || t.length >= 16) ? p : null; };
  const field = (e, vis) => { const y = typ(e); if (y === 'hidden' || boxy(e) || !vis) return;
    if (/^(submit|button|reset|image)$/.test(y)) { if (e.value) add({t: String(e.value).slice(0, 400), x: 1}); return; }
    if (e.tagName === 'SELECT') { add({t: [...e.selectedOptions].map(o => o.text).join(' ').slice(0, 4000), x: 1}); return; }
    const v = y === 'password' && !dots ? '' : String(e.value || '');
    add({f: 1, t: v.slice(0, 20000), l: strict(e, 120) || near(e, 120), h: hint(e, 120),
      n: (e.getAttribute('name') || '') + ' ' + (e.id || ''), k: e.getAttribute('class') || '', s: v ? sel(e) : ''}); };
  const walk = x => {
    if (x.nodeType === 3) { buf += x.data; return; } if (x.nodeType !== 1) return; const t = x.tagName.toUpperCase();
    if (t === 'BR' || t === 'HR') { flush(); return; }
    if (/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|HEAD|OPTION|DATALIST)$/.test(t)) return;
    let s; try { s = getComputedStyle(x); } catch (_) { return; }
    if (s.display === 'none') return; const vis = s.visibility !== 'hidden' && s.visibility !== 'collapse';
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(t)) { flush(); field(x, vis); return; }
    if (vis) for (const a of ['data-clipboard-text', 'data-clipboard', 'title', 'aria-label', 'alt']) { const w = x.getAttribute(a) || '';
      if (w.length >= 8 && /\d|[a-z][A-Z]/.test(w)) { flush(); add({t: w.slice(0, 4000), x: 1}); } }
    if (/^(IMG|CANVAS|SVG|OBJECT|EMBED|VIDEO)$/.test(t)) { flush(); const r = x.getBoundingClientRect();
      if (vis && r.width >= 60 && r.height >= 10) add({t: '', i: 1}); if (t !== 'SVG' && t !== 'OBJECT') return; }
    if ((t === 'BUTTON' || (t === 'A' && x.hasAttribute('href')) || x.getAttribute('role') === 'button') && !x.shadowRoot &&
        !x.querySelector('input,textarea,canvas')) { const w = clean(x.innerText || x.textContent, 4000);
      if (t === 'BUTTON' || w.length <= 160) { flush(); if (w && vis) add({t: w, x: 1}); return; } }
    const code = /^(CODE|PRE|KBD|SAMP|TT)$/.test(t) || (mono(s) && x.parentElement && !mono(getComputedStyle(x.parentElement)));
    const gap = code || !/^(inline|contents)$/.test(s.display), was = box, had = head, high = top;
    if (gap) flush(); else buf += '\u0001';
    if (code) box = 1; if (t === 'TD') head = column(x); if (/^H[1-6]$/.test(t) || x.getAttribute('role') === 'heading') top = 1;
    const p = vis && split(x);
    if (p) { flush(); add({t: p.join(''), p, ...(head ? {h: head} : {})}); }
    else { const b = drawnBy(x, '::before'), a = drawnBy(x, '::after'); if (vis && b.length > 3) buf += ' ' + b + ' ';
      const kids = x.shadowRoot ? x.shadowRoot.childNodes : t === 'SLOT' && x.assignedNodes().length ? x.assignedNodes() : x.childNodes;
      for (const c of kids) {
        if (c.nodeType !== 3 || vis) walk(c);
        if (t === 'PRE' && c.nodeType === 3 && /\n/.test(c.data)) flush(); }
      if (vis && a.length > 3) buf += ' ' + a + ' '; }
    if (gap) flush(); else buf += '\u0001'; box = was; head = had; top = high; };
  if (document.body) walk(document.body); flush(); return units; }"""

EMPTY_JS = """() => { const f = e => { e.clipboardData.setData('text/plain', ' '); e.preventDefault(); e.stopImmediatePropagation(); };
  window.addEventListener('copy', f, {capture: true, once: true}); try { document.execCommand('copy'); } catch (_) {}
  window.removeEventListener('copy', f, {capture: true}); }"""

CATCH_JS = """() => { const got = window.__hcb_file = {text: null, href: '', kind: ''}, U = URL.createObjectURL, max = %d;
  const keep = b => { if (!b || !b.text) return; got.kind = b.type || ''; got.size = b.size;
    if (b.size <= max) b.text().then(t => { got.text = t; }); };
  URL.createObjectURL = function (b) { try { keep(b); } catch (_) {} return U.apply(this, arguments); };
  // (a data: address is read here: a page's own rules may forbid it a fetch)
  const data = u => { const i = u.indexOf(','), h = u.slice(5, i), d = decodeURIComponent(u.slice(i + 1)); got.kind = h.split(';')[0];
    const t = /;base64$/.test(h) ? atob(d) : d; got.size = t.length; if (t.length <= max) got.text = t; };
  const on = e => { const a = e.composedPath().find(x => x.tagName === 'A' && x.href); if (!a) return; const u = a.href;
    if (/^data:/.test(u)) { e.preventDefault(); try { data(u); } catch (_) {} }
    else if (/^blob:/.test(u)) { e.preventDefault(); if (got.size === undefined) fetch(u).then(r => r.blob()).then(keep).catch(() => {}); }
    else if (a.hasAttribute('download')) { e.preventDefault(); got.href = u; } else a.removeAttribute('target'); };
  window.addEventListener('click', on, true);
  window.__hcb_undo = () => { URL.createObjectURL = U; window.removeEventListener('click', on, true);
    delete window.__hcb_file; delete window.__hcb_undo; }; }
""" % DOWNLOAD_MAX
FETCH_JS = """async u => { const r = await fetch(u, {credentials: 'include'}); const b = await r.blob();
  return {ok: r.ok, url: r.url, kind: r.headers.get('content-type') || b.type || '', size: b.size,
          text: b.size <= %d ? await b.text() : null}; }
""" % DOWNLOAD_MAX


_KEY = re.compile(
    r"(?i)(?<![a-z])(?:secrets?|passwords?|passwd|pwd|passwort|kennwort|pass[ -]?phrase|pass[ -]?code|credentials?|tokens?|keys?|"
    r"api ?keys?|jwt|hmac|recovery phrase|seed phrase|mnemonic|schl[üu]ssel|geheimnis|contrase[ñn]a|clave|secreto|senha|chave|segredo|"
    r"cl[ée]|jeton|mot de passe|chiave|segreto)(?![a-z])")
_ID = re.compile(
    r"(?i)(?<![a-z])(?:(?:client|app|application|consumer|account|project|merchant|user|shop|store|seller|developer|organi[sz]ation|org|"
    r"team|workspace|tenant|customer|integration|(?:access |api |public )?key) ?(?:id|identifier|number|name)|id|identifier)(?![a-z])")
_ABOUT = re.compile(
    r"(?i)\b(?:name|description|title|type|expir\w*|prefix|scopes?|permissions?|url|address|e-?mail|note|comment|limit|per)\b")
_PHRASE = re.compile(r"(?i)phrase|mnemonic|seed")
_IS = re.compile(r"(?i)\W*(?:(?:is|are|now|was|ist|lautet|est|es|será|è|é)\W+)?")
_THIS_IS = re.compile(r"(?i)\W{0,3}(?:is|ist|es|est|è|é)\s+(?:your|the|ihr|dein|tu|su|votre)\b[^.!?]{0,60}")
_GROUP = re.compile(r"(?i)\b(?:credentials|keys|tokens|secrets)\b")
_COUNT = re.compile(r"(?i)\b(?:per|limit|usage|used|count|remaining|quota|expir\w*|total)\b")
_STATUS = re.compile(
    r"(?i)(?:hidden|required|optional|enabled|disabled|inactive|available|unavailable|generated|created|expired|revoked|missing|"
    r"confidential|production|development|unlimited|permanent|undefined|configured|protected|encrypted|read-?only|read-?write|"
    r"authorization|authentication|bearer|basic|never|unknown|sandbox)")
_MASKED = re.compile(r"[•●∙·*…]{2,}|x{6,}|X{6,}|\.{3,}")
_MAIL = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")
_NUMBER = re.compile(r"[#+\-$€£]?\d+(?:[.,:/\-]\d+)*\s?(?:%|[kKmMgG]?[bB]|ms|[smhd])?")
_HOST = re.compile(r"(?i)(?:(?:[a-z0-9-]{1,19}|[a-z-]{20,63})\.)+[a-z]{2,12}")
_WHEN = re.compile(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d[\d:.]*(?:Z|[+-]\d\d:?\d\d)?)?")
_WORD_NUMBER = re.compile(r"[A-Za-z]+(?:[-_][A-Za-z]+)*[-_/]?v?\d{1,4}(?:\.\d+)*")
_PATH = re.compile(r"(?:https?:)?/{0,2}[a-z0-9._~{}:-]*(?:/[a-z0-9._~{}:-]*)+")
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}-----[\s\S]*?(?:-----END [A-Z0-9 ]{0,40}-----|$)")
_LINK = re.compile(r"(?i)(\bhttps?://[^\s<>\"'`“”]+)")
_TOKEN = re.compile(r"[^\s\"'`<>,;|()\[\]{}“”‘’]+")
_MARK = re.compile(r"(\[value \d+: [^\]\n]{0,240}\])")
_JOIN = "\u0001"
_EDGE, _END = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"


def _spaced(name: str) -> str:
    return re.sub(r"[_\-.\[\]:=]+", " ", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))).strip()


def is_id(text: str) -> bool:
    return bool(_ID.search(text or ""))


def is_key(text: str) -> bool:
    """The words for a key stand in it — a key's id or name aside."""
    return bool(_KEY.search(_ID.sub(" ", text or "")))


def _plain(v: str) -> bool:
    """What is no key wherever it stands: a covered one, an address, a number, a date, a host, a path, a pair of ordinary words."""
    from . import vault
    return bool(_MASKED.search(v) or _MAIL.fullmatch(v) or _NUMBER.fullmatch(v) or _WHEN.fullmatch(v) or _LINK.match(v) or
                _PATH.fullmatch(v) or _HOST.fullmatch(v) or secretscan._PLACEHOLDER.match(v) or secretscan._TICKER.match(v) or
                vault._worded_slug(v) or _worded(v))


def _worded(v: str) -> bool:
    """Words joined by - _ ."""
    p = re.split(r"[-_.]+", v)
    return len(p) > 1 and all(re.fullmatch(r"[A-Za-z]*\d{0,4}", x) and _switches(x) < 3 for x in p) and \
        sum(any(c.isdigit() for c in x) for x in p) < 2 and \
        (any(x.isalpha() and len(x) > 4 for x in p) or sum(x.isalpha() and len(x) > 2 for x in p) > 1)


def _switches(v: str) -> int:
    """How often it changes between small and capital letters: 'DeveloperPortalSettings' 5, 'aQxZbTnP' at every letter."""
    return sum(a.islower() != b.islower() for a, b in zip(v, v[1:]) if a.isalpha() and b.isalpha())


def looks(v: str) -> bool:
    from . import vault
    if len(v) < 16:
        return False
    if any(rx.search(v) for rx, _k, _r in secretscan._SHAPES) or vault.looks_like_key(v):
        return True
    if _plain(v):
        return False
    letters = sum(c.isalpha() for c in v)
    if not letters or sum(c.isalnum() for c in v) < 14:
        return False
    if any(c.isdigit() for c in v):
        return not _WORD_NUMBER.fullmatch(v)
    if any(c in "/&=?" for c in v) and not re.search(r"[a-z][A-Z]{2}|[A-Z]{2}[a-z][A-Z]", v):
        return False
    return letters >= 24 and v.isalpha() and _switches(v) < 2 or _switches(v) * 3 >= letters


def beside(v: str, *, direct: bool, code: bool, sure: bool = False) -> bool:
    if len(v) < 6 or _MASKED.search(v) or _MAIL.fullmatch(v) or _LINK.match(v):
        return False
    digit, alpha = any(c.isdigit() for c in v), any(c.isalpha() for c in v)
    if sure and digit and alpha and not _WHEN.fullmatch(v) and not _NUMBER.fullmatch(v) and not secretscan._PLACEHOLDER.match(v):
        return True
    if direct and v.isdigit():
        return True
    if _plain(v):
        return False
    if direct or code:
        if digit:
            return alpha or direct
        return len(v) >= 8 and not re.fullmatch(r"[A-Z]?[a-z]{0,14}[a-z]", v) or \
            direct and bool(re.fullmatch(r"[a-z]{8,}", v)) and not _STATUS.fullmatch(v)
    return len(v) >= 8 and digit and alpha and not _WORD_NUMBER.fullmatch(v)


def _groups(t: str) -> bool:
    """A key written in equal groups with blanks between them: 'abcd efgh ijkl mnop'."""
    p = t.split(" ")
    return 3 <= len(p) <= 16 and 3 <= len(p[0]) <= 8 and len({len(x) for x in p}) == 1 and all(x.isalnum() for x in p) and \
        (any(c.isdigit() for c in t) or len(p) * len(p[0]) >= 16 and t == t.lower())


def _tokens(text: str) -> list[tuple[str, str]]:
    """[(the words before it, a string without a blank)] of a line."""
    out, line = [], text.replace(_JOIN, "")
    if _JOIN in text:
        bits = text.split(_JOIN)
        line = bits[0]
        for b in bits[1:]:
            last = re.split(r"\s", line)[-1] if line else ""
            line += (" " if last and (last[-1] in ":=" or is_key(_spaced(last)) or is_id(_spaced(last))) else "") + b
    for m in _TOKEN.finditer(line):
        tok, at = m.group(0), m.start()
        if not _LINK.match(tok):
            while n := re.match(r"[A-Za-z][\w.\-]{0,60}(?:=|:(?!//))(?=.{4})", tok):
                at, tok = at + n.end(), tok[n.end():]
        cut = tok.strip(".:!?*").rstrip("\\")
        if cut:
            out.append((line[:at + tok.find(cut)], cut))
    return out


def _said_by(near: str) -> str:
    """The words right before a value on its own line: none of what stands before them (another value, another name)."""
    out: list[str] = []
    for w in reversed(re.split(r"[,;{}|]", near.strip(" \"':=,"))[-1].split()):
        if len(out) == 8 or "=" in w or len(w) >= 8 and any(c.isdigit() for c in w):
            break
        out.insert(0, w)
    return " ".join(out)


def judge(units: list[dict]) -> tuple[list[dict], dict[str, str], bool]:
    found: list[dict] = []
    ids: dict[str, str] = {}
    picture = False
    lab, left, fresh, owed = "", 0, False, False
    idl = ""
    prev: dict | None = None

    def take(v: str, label: str, parts: Any = (), sels: Any = ()) -> bool:
        if len(v) < browser_forms.MASK_MIN:
            return False
        found.append({"v": v, "label": label, "parts": list(parts), "sels": list(sels)})
        return True

    def field(u: dict, v: str, parts: Any = (), sels: Any = ()) -> bool:
        own, name = u.get("l") or u.get("h") or "", _spaced(u.get("n") or "")
        about = bool(_ABOUT.search(own))
        named = is_id(own) or not own and is_id(name)
        key = (is_key(own) or not named and is_key(name)) and not about
        label = own or lab or name
        if _MASKED.search(v):
            return False
        if key and (len(v) >= 6 if v.isdigit() else len(v) >= 4) and (" " not in v.strip() or _groups(v) or _PHRASE.search(label)
                                                                    or "-----BEGIN" in v or "\n" in v or "{" in v):
            return take(v.strip(), own if is_key(own) else label, parts, sels)
        if named and not looks_known(v):
            ids.setdefault(v.strip(), own or name)
            return False
        hit = False
        for m in _PEM.finditer(v):
            hit = take(m.group(0), label, (), sels) or hit
        for before, tok in _tokens(v) if not hit else ():
            if looks(tok) or key and beside(tok, direct=True, code=True) or \
                    left and not named and not about and beside(tok, direct=fresh and not own, code=False) or \
                    is_key(_spaced(before[-60:])) and beside(tok, direct=True, code=False, sure=before.rstrip(" \"'")[-1:] in ":="):
                hit = take(tok, label, parts if tok == v else (), sels) or hit
        return hit

    i = 0
    while i < len(units):
        u = units[i]
        i += 1
        t = str(u.get("t") or "")
        if u.get("i"):
            picture = picture or left > 0
            continue
        if u.get("f"):
            run, j = [u], i
            while j < len(units) and (units[j].get("f") or len(units[j]["t"]) == 1 and not units[j]["t"].isalnum()):
                if units[j].get("f"):
                    run.append(units[j])
                j += 1
            same = re.sub(r"\d+", "", u.get("l") or "")
            run = [x for x in run if x.get("k") == u.get("k") and re.sub(r"\d+", "", x.get("l") or "") in ("", same)]
            whole = [str(x["t"]) for x in run]
            if len(run) > 1 and all(re.fullmatch(r"\S{1,12}", x) for x in whole) and field(
                    u, "".join(whole), whole, [x.get("s") for x in run]):
                i, owed = j, False
            elif t.strip():
                if field(u, t, (), [u.get("s")]):
                    owed = False
            fresh, idl = False, ""
            left = max(left - 1, 0)
            prev = None
            continue
        x, h = bool(u.get("x")), str(u.get("h") or "")
        line = t.replace(_JOIN, "")
        flat = re.sub(r"\s+", " ", t.replace(_JOIN, " ")).strip()
        named = not h and idl and not owed or bool(h) and is_id(h) and not is_key(h)
        label = h if h and is_key(h) else lab if left else ""
        above = bool(h and is_key(h)) or fresh
        cap = re.sub(r"\s+", " ", prev["t"].replace(_JOIN, " ")).strip() if prev is not None and len(prev["t"]) <= 60 else ""
        taken = False
        for m in _PEM.finditer(line):
            taken = take(m.group(0), label or "private key") or taken
        toks = [] if taken else _tokens(t)
        if u.get("p") and not named and (looks(line) or label and beside(line, direct=True, code=True)):
            taken = take(line, label, u["p"])
        if not taken and label and not x and (_groups(flat) or above and _PHRASE.search(label) and
                                              re.fullmatch(r"[a-z]+(?: [a-z]+){2,23}", flat)):
            taken = take(flat, label)
        for before, tok in () if taken else toks:
            near = before[-80:]
            spoken = _spaced(near)
            k = max((m.end() for m in _KEY.finditer(_ID.sub(lambda m: " " * len(m.group(0)), spoken))), default=-1)
            n = max((m.end() for m in _ID.finditer(spoken)), default=-1)
            said = max(k, n) >= 0 and bool(_IS.fullmatch(spoken[max(k, n):] + " "))
            alone = len(toks) == 1 or said
            if (n > k if max(k, n) >= 0 else named) and alone and not looks_known(tok):
                if len(toks) == 1 or not re.fullmatch(r"[A-Z]?[a-z]+", tok) or re.search("[:=]", near[-3:]) or \
                        _ID.fullmatch(spoken.strip()) and tok == toks[-1][1]:
                    ids.setdefault(tok, _said_by(near) if n >= 0 else h or idl)
            elif looks(tok):
                taken = take(tok, _said_by(near) if k >= 0 or n >= 0 else label or _said_by(near) or cap) or taken
            elif tok.isdigit() and _COUNT.search(near if k >= 0 else label):
                continue
            elif k >= 0 and beside(tok, code=bool(u.get("c")), sure=said and k > n, direct=len(toks) == 1 or said and k > n and (
                    not tok.islower() or not tok.isalpha() or ":" in near[-3:] and tok == toks[-1][1])):
                taken = take(tok, _said_by(near)) or taken
            elif k < 0 and (after := _THIS_IS.match(line[line.find(tok) + len(tok):])) and is_key(after[0]) and \
                    beside(tok, direct=True, code=True, sure=True):
                taken = take(tok, after[0].strip(" .:")) or taken
            elif label and k < 0 and beside(tok, direct=above and len(toks) == 1 and not x, code=bool(u.get("c")),
                                            sure=above and owed and len(toks) == 1 and not x):
                taken = take(tok, label) or taken
        if taken:
            owed = False
        if x:
            continue
        if is_key(flat) and not taken:
            if prev is not None and len(flat) <= 80 and not lab:
                for _b, tok in _tokens(prev["t"])[:1] if len(_tokens(prev["t"])) == 1 else ():
                    if beside(tok, direct=False, code=bool(prev.get("c"))) and tok not in ids:
                        take(tok, flat)
            names = not u.get("b") and len(flat) <= 40 and not re.search(r"[.!?]$", flat) and not _GROUP.search(flat)
            lab, left, fresh, owed, idl = flat, 8 if len(flat) <= 80 else 3, True, names, ""
        else:
            idl = flat if is_id(flat) and len(flat) <= 60 and not toks[8:] and not any(
                looks(tok) or tok in ids for _b, tok in toks) else ""
            left, fresh = max(left - 1, 0), False
            owed = owed and left > 0
        prev = u if not taken else None
    return found, {v: name for v, name in ids.items() if v not in {f["v"] for f in found}}, picture


def looks_known(v: str) -> bool:
    """A key of a kind that is known by how it begins (sk_live_…): one whatever stands beside it."""
    from . import vault
    return any(rx.search(v) for rx, _k, _r in secretscan._SHAPES) or vault.looks_like_key(v)


_NAME = r"-?[A-Za-z_\u0080-\uffff](?:[\w\-\u0080-\uffff]|\\.)*"
_STR = r"(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|[\w\-]+)"
_ATTR = (r"\[\s*(?:(?:name|id|type|role|for|value|aria-label|placeholder|autocomplete|title|alt|data-testid|data-test|data-hcb-[a-z]+)"
         r"\s*=\s*" + _STR + r"|" + _NAME + r")\s*\]")
_PSEUDO = r":(?:nth-of-type|nth-child)\(\s*\d{1,4}\s*\)|:(?:first|last|only)-(?:child|of-type)|:(?:visible|enabled|disabled|checked)"
_ONE = rf"(?:(?:{_NAME}|\*)(?:#{_NAME}|\.{_NAME}|{_ATTR}|{_PSEUDO})*|(?:#{_NAME}|\.{_NAME}|{_ATTR}|{_PSEUDO})+)"
_CSS = re.compile(rf"\s*{_ONE}(?:(?:\s*[>+~,]\s*|\s+){_ONE})*\s*")
_WAIT_CSS = re.compile(rf"\s*(?:{_NAME}|#{_NAME}|\.{_NAME}|(?:{_NAME})?\[\s*name\s*=\s*{_STR}\s*\])\s*")
_VALUE_IS = re.compile(rf"\[\s*value\s*=\s*{_STR}\s*\]")
_BESIDE = re.compile(rf"form:has\(\s*{_ONE}\s*\)\s+(?:button|input)(?:\[type=\"submit\"\]|:not\(\[type\]\))")
_WORDS_IS = re.compile(r'text="[^"\\\n]{1,80}"')
_STEP = re.compile(r"\s>>\s")
_ENTER = "internal:control=enter-frame"


def selector_ok(sel: str) -> bool:
    return len(sel) <= 2000 and all(p.strip() == _ENTER or _CSS.fullmatch(p) or _BESIDE.fullmatch(p) for p in _STEP.split(sel))


class Marks(browser_forms.Hide):
    """One access job's values in one business's browser."""
    shut = True

    def __init__(self) -> None:
        self.mask = browser_forms.Hide()
        self.known: dict[str, dict] = {}
        self.ids: set[str] = set()
        self.handles: dict[str, str] = {}
        self.offers: dict[str, str] = {}
        self.now: dict[int, dict] = {}
        self.named: dict[int, dict] = {}
        self.id_n: dict[str, int] = {}
        self.at: dict[str, int] = {}
        self.whole = False
        self.count = 0
        self.way: Any = lambda pg, fr: ""
        self.dots = True
        self.quiet: Any = None
        self.used = time.time()
        self._tail = browser_forms.CUT_KEEP

    def __bool__(self) -> bool:
        return True

    @property
    def sources(self) -> list[str]:
        return [*self.mask.sources, *(s for e in self.known.values() for s in e["src"])]

    def mark(self, v: str, label: str = "", parts: Any = ()) -> dict:
        v = v.strip()
        e = self.known.get(v)
        if e is None:
            if len(self.known) >= KNOWN_MAX:
                old = next((k for k, x in self.known.items() if x["n"] not in self.now), None)
                self.known.pop(old, None)
            self.count += 1
            src = browser_forms.Hide([v]).sources
            if len(v) < 8 or v.isalpha() and len(v) < 16:
                src = [f"{_EDGE}{s}{_END}" for s in src]
            e = self.known[v] = {"n": self.count, "label": "", "len": len(v), "src": src, "rx": [re.compile(s, re.I) for s in src]}
            self.ids.discard(v)
            self._tail = max(self._tail, len(v))
        if parts and not e.get("parts"):
            e["parts"] = [p for p in dict.fromkeys(parts) if len(p) >= 3]
            e["rx"] += [re.compile(f"{_EDGE}{re.escape(p)}{_END}", re.I) for p in e["parts"]]
        if label and not e["label"]:
            e["label"] = self._label(label)
        return e

    def _label(self, s: str) -> str:
        """The site's words beside a value — none of them a value, and nothing in them that ends the mark."""
        s = _MARK.sub("…", self.text(s.replace(_JOIN, " ")))
        s = re.sub(r"\s+", " ", re.sub(r"[\[\]“”\"{}<>]+", " ", s)).strip(" :=-–,.")
        return s if len(s) <= 60 else "…" + s[-59:].split(" ", 1)[-1]

    @staticmethod
    def say(e: dict) -> str:
        return words("value", n=e["n"], len=e["len"], label=e["label"]) if e["label"] else words("value_bare", n=e["n"], len=e["len"])

    def text(self, s: Any) -> str:
        s = self.mask.text(s)
        for fn in (self._known, self._links, self._shapes) if s.strip() else ():
            s = "".join(x if i % 2 else fn(x) for i, x in enumerate(_MARK.split(s)))
        return s

    def _known(self, s: str) -> str:
        for e in sorted(self.known.values(), key=lambda e: -e["len"]):
            for r in e["rx"]:
                if r.search(s):
                    s = "".join(x if i % 2 else r.sub(lambda _m, e=e: self.say(e), x) for i, x in enumerate(_MARK.split(s)))
        return s

    def _links(self, s: str) -> str:
        return _LINK.sub(lambda m: address(m.group(0), self.ids), s)

    def _shapes(self, s: str) -> str:
        """What no scan of the page saw: a title, an error, a value that came and went."""
        if len(s) < 6:
            return s
        s = _PEM.sub(lambda m: self.say(self.mark(m.group(0), "private key")), s)

        def named(m: re.Match) -> str:
            v = m.group(2).rstrip(".,;:!?)]}")
            if v in self.ids or not beside(v, direct=True, code=False, sure=True) or re.fullmatch(r"[A-Z]?[a-z]+", v):
                return m.group(0)
            return m.group(0)[:m.start(2) - m.start(0)] + self.say(self.mark(v, m.group(1))) + m.group(2)[len(v):]

        def shaped(m: re.Match) -> str:
            tok = m.group(0)
            cut = tok.strip(".:!?*")
            if (n := re.match(r"([A-Za-z][\w.\-]{0,60})(?:=|:(?!//))(?=.{16})", cut)) and not looks_known(cut):
                cut = cut[n.end():]
            if cut in self.ids or not looks(cut):
                return tok
            return tok.replace(cut, self.say(self.mark(cut, _said_by(m.string[max(0, m.start() - 60):m.start()].rsplit("\n", 1)[-1]))), 1)
        out = []
        for i, x in enumerate(_LINK.split(s)):
            if i % 2 == 0:
                x = "".join(y if j % 2 else secretscan._KEYWORD.sub(named, y) for j, y in enumerate(_MARK.split(x)))
                x = "".join(y if j % 2 else _TOKEN.sub(shaped, y) for j, y in enumerate(_MARK.split(x)))
            out.append(x)
        return "".join(out)

    def selector(self, s: Any) -> str:
        """A selector as the robot gets it: one that holds a page's value is a handle, which names the same element."""
        s = str(s or "")
        if not s or s in self.handles or self.text(s) == s:
            return s
        h = next((k for k, v in self.handles.items() if v == s), None) or f"@h{len(self.handles) + 1}"
        self.handles[h] = s
        return h

    def deep(self, v: Any, key: str = "") -> Any:
        if isinstance(v, str):
            if key == "offer_links" and (shown := self.text(v)) != v:
                self.offers[shown] = v
            return self.selector(v) if key in SELECTORS else self.text(v)
        if isinstance(v, (list, tuple)):
            return [self.deep(x, key) for x in v]
        if isinstance(v, dict):
            return {k: x if k in browser_forms._UNMASKED else self.deep(x, SELECTORS[0] if key == "sso_start" else k) for k, x in v.items()}
        return v

    def error(self, e: BaseException) -> BaseException:
        """What failed, in the app's words: Playwright's own quote the page (its HTML, the element, what it tried)."""
        msg = str(e)
        if type(e).__module__.startswith("playwright") or "Call log:" in msg:
            return RuntimeError(self._said(msg))
        cut = re.sub(r"<(?![a-z][a-z0-9-]{0,20}>)[^<>]{1,4000}>?", "<…>", msg)
        if cut != msg:
            try:
                bare = type(e)(cut)
                bare.__dict__.update(e.__dict__)
                e = bare
            except Exception:
                e = RuntimeError(cut)
        return super().error(e)

    @staticmethod
    def _said(msg: str) -> str:
        head = msg.split("Call log:", 1)[0]
        if m := re.search(r"net::(ERR_[A-Z_]+)", head):
            return words("net", code=m.group(1))
        for rx, key in ((r"strict mode violation", "several"), (r"Timeout|did not appear", "slow"),
                        (r"context was destroyed|not attached|detached|navigat|has been closed", "moving"),
                        (r"not a valid selector|Unexpected token|parsing", "bad_selector")):
            if re.search(rx, head):
                return words(key)
        return words("failed")

    def find(self, sel: str, wait: bool = False, runner: bool = False) -> str:
        """The selector as Playwright takes it: a handle's own, or plain CSS."""
        sel = str(sel or "").strip()
        if runner and _WORDS_IS.fullmatch(sel):
            return sel
        if sel.startswith("@h"):
            if sel not in self.handles:
                raise ValueError(words("handle", sel=sel[:40]))
            return self.handles[sel]
        if wait and not _WAIT_CSS.fullmatch(sel):
            raise ValueError(words("wait_selector"))
        if not selector_ok(sel):
            raise ValueError(words("selector", sel=self.text(sel[:80])))
        return _VALUE_IS.sub(lambda m: m.group(0) + ":is([type=checkbox],[type=radio],[type=submit],[type=button],button,option)", sel)

    def before(self, cmd: str, a: dict) -> dict:
        """A command's arguments as they may run while marks are on, or a refusal in words."""
        if cmd in APP_ONLY:
            return dict(a)
        if cmd in REFUSED:
            raise ValueError(words("cmd", cmd=(a.get("_robot_cmd") or cmd).replace("_", "-")))
        a, runner = dict(a), bool(a.get("signs_in"))
        for k in ("selector", "via"):
            if a.get(k) and cmd != "wait":
                a[k] = self.find(a[k], runner=runner)
        if isinstance(a.get("check"), dict) and a["check"].get("selector"):
            a["check"] = {**a["check"], "selector": self.find(a["check"]["selector"], runner=runner)}
        if cmd == "open" and runner:
            a["url"] = self.offers.get(a.get("url"), a.get("url"))
        if cmd == "wait":
            if a.get("selector"):
                a["selector"] = self.find(a["selector"], wait=True)
            elif str(a.get("text") or "") not in WAIT_TEXTS:
                raise ValueError(words("wait_text", texts=", ".join(WAIT_TEXTS)))
        if cmd in ("press", "key"):
            key = str(a.get("key") or "Enter")
            if key not in KEYS and not (len(key) == 1 and key.isprintable()):
                raise ValueError(words("key", key=key[:40], keys=", ".join(k for k in KEYS if k.strip())))
        if cmd in ("type", "keys") and re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", str(a.get("text") or "")):
            raise ValueError(words("typed"))
        if cmd == "mouse" and (a.get("button") or "left") != "left":
            raise ValueError(words("button"))
        return a

    def look(self, pg: Any) -> bool:
        """Every document of the page read, its values known from now on."""
        now: dict[int, dict] = {}
        at: dict[str, int] = {}
        named: dict[str, dict] = {}
        whole, main = True, pg.main_frame
        for fr in list(pg.frames):
            try:
                units = fr.evaluate(SCAN_JS, self.dots)
            except Exception:
                whole = whole and fr.is_detached()
                continue
            found, ids, picture = judge(units)
            whole = whole and not picture
            self.ids |= {v for v in ids if v not in self.known}
            for v, name in ids.items():
                named.setdefault(v, {"v": v, "url": fr.url, "label": self._label(name)})
            way = ""
            if fr is not main and any(s for f in found for s in f["sels"]):
                try:
                    way = self.way(pg, fr)
                except Exception:
                    way = "?"
            for f in found:
                e = self.mark(f["v"], f["label"], f["parts"])
                now.setdefault(e["n"], {"v": f["v"].strip(), "url": fr.url})
                for s in f["sels"]:
                    if s and way != "?":
                        at[way + s] = e["n"]
        self.now, self.at, self.whole, self.named = now, at, whole, {}
        for v, e in named.items():
            if v in self.ids and len(self.named) < IDS_MAX:
                if v not in self.id_n:
                    self.count += 1
                    self.id_n[v] = self.count
                self.named[self.id_n[v]] = e
        return whole

    def values(self) -> list[dict]:
        """The values on the page as a robot's answer names them."""
        by = {e["n"]: e for e in self.known.values()}
        return [{"value": n, "length": by[n]["len"], "next_to": by[n]["label"]} for n in sorted(self.now) if n in by]

    def told(self, cmd: str, res: Any) -> Any:
        """The answer of a read with the page's values: the list, and at a form's field the one it holds."""
        if cmd not in (*READS, "open") or not isinstance(res, dict):
            return res
        by = {e["n"]: e for e in self.known.values()}
        if cmd == "form_probe":
            res = {**res, "fields": [{**f, "value": self.say(by[n])} if (n := self.at.get(f.get("selector") or "")) in by else f
                                     for f in res.get("fields") or []]}
        ids = [{"value": n, "id": e["v"], "next_to": e["label"]} for n, e in self.named.items()]
        return {**res, **({"values": self.values()} if self.now else {}), **({"ids": ids} if ids else {})}


def address(u: str, ids: Any = ()) -> str:
    from . import browser, vault
    if browser.url_masked(u):
        return browser._origin_of(u)
    try:
        p = urllib.parse.urlsplit(u)
        port = f":{p.port}" if p.port else ""
    except ValueError:
        return browser_forms.MASK
    net = p.netloc if "@" not in p.netloc else f"{browser_forms.MASK}@{p.hostname or ''}{port}"
    segs = p.path.split("/")
    for i, x in enumerate(segs):
        v = urllib.parse.unquote(x)
        if v not in ids and looks(v) and (looks_known(v) or not (i and _ID_PATH.fullmatch(segs[i - 1]))):
            segs[i] = browser_forms.MASK

    def pairs(q: str) -> str:
        out = []
        for part in q.split("&"):
            k, eq, v = part.partition("=")
            val = urllib.parse.unquote_plus(v)
            if val and val not in ids and (_QUERY_KEY.fullmatch(k) or looks(val) or
                                           vault._TOKEN_KEY_RE.search(k) and vault._token_part(val)):
                v = browser_forms.MASK
            elif "://" in val:
                v = urllib.parse.quote(address(val, ids), safe=browser_forms.MASK[0])
            out.append(k + eq + v)
        return "&".join(out)
    frag = p.fragment
    if "=" in frag:
        head, sep, tail = frag.rpartition("?")
        frag = head + sep + pairs(tail)
    elif frag and any(looks(x) for x in re.split(r"[/!]", urllib.parse.unquote(frag))):
        frag = browser_forms.MASK
    return f"{p.scheme}://{net}{'/'.join(segs)}" + (f"?{pairs(p.query)}" if p.query else "") + (f"#{frag}" if frag else "")


_QUERY_KEY = re.compile(
    r"(?i)code|state|nonce|(?:access_|refresh_|id_|auth_|api_|csrf_?|request_|session_?)?token|(?:client_|app_)?secret|password|"
    r"code_(?:challenge|verifier)|assertion|SAML(?:Request|Response)|RelayState|sig|signature|hmac|(?:api_?)?key|ticket|otp|"
    r"session(?:_?id)?|sid")
_ID_PATH = re.compile(r"(?i)(?:apps?|applications?|projects?|clients?|integrations?|connections?|products?|orgs?|organi[sz]ations?|teams?|"
                      r"workspaces?|accounts?|users?|shops?|stores?|sellers?|merchants?|members?|profiles?|customers?|partners?|u|id)")


def closed(url: str | None, at: list[tuple[str, str]]) -> str:
    """Why no other robot goes to this address (connections.closed_pages: [(host/path, words)]): the page itself or one under it — or ''."""
    from . import browser
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = (p.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""
    if not host or p.scheme not in ("http", "https"):
        return ""
    path = re.sub(r"/+", "/", urllib.parse.unquote(p.path)).rstrip("/").lower()
    for place, said in at:
        h, _, q = str(place).lower().partition("/")
        h, q = h.removeprefix("www."), re.sub(r"/+", "/", "/" + urllib.parse.unquote(q)).rstrip("/")
        if h == host and (path == q or q and path.startswith(q + "/") or not q and browser.site(h) != h):
            return said
    return ""


class Return:
    """The address one approval's answer comes to."""

    def __init__(self, address: str, state_sha: str, hook: Any, ttl_s: float) -> None:
        self.address = address
        self.to = self._place(address)
        if not self.to or self.to[0] != "https" and self.to[1] not in ("127.0.0.1", "localhost"):
            raise ValueError(words("return_address"))
        self.sha, self.hook, self.until = state_sha, hook, time.time() + ttl_s
        self.open = True
        self.caught = False
        self.left = True
        self.root = ""
        self.by: dict[str, str] = {}
        self.ctx: Any = None
        self.cdp: Any = None

    @staticmethod
    def _place(u: str) -> tuple | None:
        try:
            p = urllib.parse.urlsplit(u)
            return (p.scheme.lower(), (p.hostname or "").lower(), p.port or {"https": 443, "http": 80}.get(p.scheme.lower()),
                    p.path or "/") if p.hostname else None
        except ValueError:
            return None

    def waits(self) -> bool:
        return self.open and time.time() < self.until

    def arm(self, ctx: Any) -> None:
        """Watch the address in this browser: a browser that does not hold requests for the app is refused, in words."""
        if self.ctx is ctx:
            return
        cdp = None
        try:
            cdp = ctx.browser.new_browser_cdp_session()
            cdp.on("Target.targetCreated", self._opened)
            cdp.on("Fetch.requestPaused", self._paused)
            glob = re.sub(r"([\\*?])", r"\\\1", self.address)
            cdp.send("Fetch.enable", {"patterns": [{"urlPattern": glob + x, "requestStage": "Request"} for x in ("", "?*", "#*")]})
            cdp.send("Target.setDiscoverTargets", {"discover": True})
        except Exception:
            try:
                if cdp is not None:
                    cdp.detach()
            except Exception:
                pass
            raise ValueError(words("return_none")) from None
        self.ctx, self.cdp, self.by, self.root = ctx, cdp, {}, ""

    def end(self) -> None:
        self.open, self.hook = False, None

    def disarm(self) -> None:
        """The address is another watch's now."""
        try:
            self.cdp.detach()
        except Exception:
            pass

    def _opened(self, ev: dict) -> None:
        t = ev.get("targetInfo") or {}
        if t.get("openerId"):
            self.by[t["targetId"]] = t["openerId"]

    def _paused(self, ev: dict) -> None:
        """A request to the address, held by the browser: looked at, and stopped whatever it is."""
        q = hook = None
        try:
            if self.waits() and ev.get("resourceType") == "Document" and self._ours(str(ev.get("frameId") or "")):
                q = self.query(ev.get("request") or {})
        except Exception:
            pass
        if q is not None and self.waits():
            hook, self.open, self.caught, self.left = self.hook, False, True, False
        try:
            self.cdp.send("Fetch.failRequest", {"requestId": ev["requestId"], "errorReason": "Aborted"})
        except Exception:
            pass
        if hook is not None:
            threading.Thread(target=self._tell, args=(hook, q), daemon=True, name="connection-return").start()

    def _ours(self, tid: str) -> bool:
        """A page of its own (a frame has no target of that name) — the one the app opened, or one that it, or its popup, opened."""
        infos = {t["targetId"]: t for t in self.cdp.send("Target.getTargets").get("targetInfos") or []}
        if (infos.get(tid) or {}).get("type") != "page" or not self.root:
            return False
        for _ in range(12):
            if tid == self.root:
                return True
            tid = (infos.get(tid) or {}).get("openerId") or self.by.get(tid) or ""
        return False

    def family(self) -> set[str]:
        """The target ids of the approval's page and of every page opened from it."""
        try:
            for t in self.cdp.send("Target.getTargets").get("targetInfos") or []:
                self._opened({"targetInfo": t})
        except Exception:
            pass
        out = {self.root} - {""}
        while more := {t for t, o in self.by.items() if o in out} - out:
            out |= more
        return out

    def query(self, r: dict) -> dict | None:
        """The answer in a request to the address — None: no answer to this approval."""
        if self._place(str(r.get("url") or "")) != self.to:
            return None
        if r.get("method") == "GET":
            raw = urllib.parse.urlsplit(r["url"]).query
        elif r.get("method") == "POST" and str({k.lower(): v for k, v in (r.get("headers") or {}).items()}.get("content-type") or "") \
                .split(";")[0].strip().lower() == "application/x-www-form-urlencoded":
            raw = r.get("postData")
            if raw is None:
                raw = b"".join(base64.b64decode(x.get("bytes") or "") for x in r.get("postDataEntries") or []).decode("utf-8", "replace")
        else:
            return None
        if len(raw) > QUERY_MAX:
            return None
        pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True, max_num_fields=100)
        names = [k for k, _v in pairs]
        if any(names.count(k) > 1 for k in ("code", "state", "iss", "error")):
            return None
        q = dict(pairs)
        got = hashlib.sha256((q.get("state") or "").encode()).hexdigest()
        return q if hmac.compare_digest(got, self.sha) else None

    @staticmethod
    def _tell(hook: Any, q: dict) -> None:
        try:
            hook(q)
        except Exception as e:
            print(f"[browser] an approval's answer was not taken: {type(e).__name__}", flush=True)


def black(w: int, h: int) -> bytes:
    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + bytes((w + 7) // 8)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0)) + \
        part(b"IDAT", zlib.compress(row * h, 9)) + part(b"IEND", b"")
