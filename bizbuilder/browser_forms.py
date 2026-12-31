from __future__ import annotations

import contextlib
import html
import json
import os
import re
import secrets
import time
import urllib.parse
import weakref
from typing import Any

READS = ("form_probe", "accept_probe", "read_value")
ACTS = ("select", "upload", "submit", "check")
CMDS = (*READS, *ACTS)

WAIT_MS = 15000
FIND_TRIES = 6
CLICK_MS = 5000
CHOOSER_MS = 6000
TICK_MS = 4000
SUBMIT_WAIT_S = 8.0
SUBMIT_BUSY_S = 20.0
SUBMIT_SENT_S = 4.0
LABEL_MAX = 120
RAW_MAX = 400
ACCEPT_MAX = 2000
VALUE_MAX = 4000
UPLOAD_MAX = 40 * 1024 * 1024
MASK_MIN = 4
COVER_TRIES = 3
KEPT_MAX = 300
OPTIONS_MAX = 60
FIELDS_MAX = 120
MASK = "••••"

WORDS = {
    "no_host": "refused: a protected value goes only into a named site's page, and no site was named",
    "other_site": "refused: the page is on {host}, but this is for {want} — open {want} first",
    "field_site": "refused: the field is on {host}, but this value is for {want} only",
    "field_path": "refused: this form's address changed: {want} was agreed, the page is {path}",
    "not_https": "refused: the page is not encrypted (http) — a protected value is typed on https pages only",
    "field_words": "refused: this field does not say that it asks for it — it reads “{label}”. Pick the field that does",
    "no_label": "nothing",
    "too_long": "refused: the field takes {max} characters, and the value is longer",
    "not_text": "refused: this is no text field ({what})",
    "blank": "the page is blank: open the site first",
    "loading": "the page is still loading and could not be read — run the command again",
    "use_submit": "refused: a value the app typed is on this page, so nothing is pressed here by hand — use hcb "
                  "register submit",
    "cookie_only": "refused: a value the app typed is on this page, so of this notice about cookies only the choice of what is "
                   "necessary is pressed (reject, only necessary, or its close button){other}. If it offers none, open the page "
                   "again and choose before anything is typed",
    "cookie_other": " — here: “{label}”",
    "notice_close": "refused: a value the app typed is on this page, so of a box in front of it only what closes it is pressed "
                    "(close, no thanks, not now): try that button, or `hcb browser key Escape`. If only another one takes it "
                    "away, and it is part of the sign-up: hcb register submit. Else the member does it: hcb register member",
    "not_the_form": "refused: this button belongs to a notice in front of the page, not to the form, so nothing would be sent. "
                    "Press it with `hcb browser click SELECTOR`, then send the form with its own button",
    "sends_form": "refused: this may send a form, so it is not pressed by hand — use hcb register submit",
    "use_accept": "refused: a box or switch that agrees to something is never clicked — use hcb register accept",
    "use_upload": "refused: a click here opens a file window, which a robot cannot use — use hcb browser upload",
    "not_select": "refused: {what} is not a drop-down list the browser fills (a <select>) — click it, then click the "
                  "choice",
    "select_hidden": "refused: the page hides this list and draws its own — click the one it shows, then click the "
                     "choice",
    "select_off": "refused: this list is switched off now — fill in what comes before it",
    "no_option": "none of the choices fits. The list has: {options}{more}",
    "no_choices": "the list has no choices yet — fill in what comes before it",
    "options_more": " … ({n} in all)",
    "no_values": "say what to pick: `--value TEXT`",
    "no_files": "there is no file to upload",
    "empty_file": "the file “{name}” is empty",
    "too_big": "the files are {mb} MB together; at most {max} MB go into a page",
    "not_file": "refused: {what} is no file field. If it is a button that opens a file window, name it as the button",
    "one_file": "refused: this field takes one file",
    "file_type": "refused: this field takes {accept}, and “{name}” is {mime}",
    "no_chooser": "the button did not open a file window",
    "chooser_submits": "refused: this button sends the form, it does not open a file window",
    "not_opener": "refused: a value the app typed is on this page, and this button may send the form — name the file field "
                  "itself (it may be hidden)",
    "upload_member": "refused: on their own computer the member picks this document themselves (`hcb browser handoff "
                     "--reason \"…\"`)",
    "upload_moved": "the business's browser moved to or from the member's computer meanwhile: run the command again",
    "read_member": "refused: a password field on the member's own computer is never read",
    "read_long": "refused: that is {n} characters of text — name the element that holds only the value",
    "read_empty": "nothing is written there",
    "processor": "refused: this is a payment company's page ({host}) — a payment is the member's",
    "not_button": "refused: this is {what}, not a button that sends the form",
    "not_box": "refused: this is no box, switch or button that agrees to something",
    "not_ticked": "the box did not change when it was pressed — look at the page (`hcb browser text`)",
    "label_changed": "refused: the words beside it changed meanwhile — read them again",
    "legal": "refused: the page speaks of “{what}” — only the member signs that",
    "disabled": "the button is greyed out: the form still misses something",
    "covered": "something on the page covers the button: {what}. Close it first: `hcb browser click` on the button that closes "
               "it (of a notice about cookies: only necessary, or reject), or `hcb browser key Escape`",
    "cannot_press": "the button could not be pressed: {why}",
    "not_clicked": "the button was not pressed: {why}",
    "shot_value": "refused: the page shows a protected value; use hcb browser text",
    "sent_again": "refused: this page is the site's answer to the form that was sent — loading it again would send the form "
                  "a second time. Read it with hcb browser text",
    "shot_file": "refused: a document was uploaded on this page, so no picture is taken of it until it moves on; use "
                 "hcb browser text",
    "kind_text": "a text field", "kind_select": "a list", "kind_radio": "a choice", "kind_choice": "a choice",
    "kind_file": "a file field", "kind_label": "a label",
}

LEGAL = (("penalty of perjury", r"penalt(?:y|ies)\s+of\s+perjury"),
         ("W-9", r"(?<![\w-])W[-\u2010-\u2015]?9s?(?!\w)"),
         ("W-8", r"(?<![\w-])W[-\u2010-\u2015]?8(?:[-\s]?(?:BEN|IMY|ECI|EXP|CE)(?:-?E)?)?s?(?!\w)"))

_OURS = re.compile(
    r"e-?mail|mail\s?address|courriel|correo|address|adresse|direcci[óo]n|account|konto|compte|cuenta|conta\b|company|business|"
    r"firma|unternehmen|empresa|soci[ée]t[ée]", re.I)
_PHONE = re.compile(r"phone|telefon|t[ée]l[ée]phone|mobile", re.I)
_EXISTS = re.compile(
    r"already\s+(?:(?:been|being)\s+)?(?:registered|exists?|in\s+(?:use|our)|taken|used|have\s+an|has\s+an|associated|linked|"
    r"connected|signed\s+up|belongs?|on\s+file|active|known|(?:an?\s+)?(?:account|user|customer|member|profile))|"
    r"(?:account|user|e-?mail(?:\s+address)?|address|company|business)\s+(?:already\s+)?exists|"
    r"(?:is|has\s+been)\s+taken|have\s+an\s+account\s+with|existing\s+(?:account|user|customer|member)|"
    r"(?:belongs\s+to|used\s+by|in\s+use\s+by|registered\s+(?:to|with))\s+an(?:other|\s+existing)|"
    r"duplicate\s+(?:account|e-?mail|entry|user)|(?:sign|log)(?:ging|ning)?[\s-]?in\s+instead|"
    r"(?:bereits|schon)\s+(?:registriert|vergeben|verwendet|vorhanden|genutzt|benutzt|ein)|"
    r"existiert\s+(?:bereits|schon)|d[ée]j[àa]\s+(?:[ée]t[ée]\s+)?(?:utilis|enregistr|pris|associ|un\s+compte|inscrit)|"
    r"existe\s+d[ée]j[àa]|ya\s+(?:est[áa]|existe|tiene|se\s+encuentra|ha\s+sido)|"
    r"gi[àa]\s+(?:registrat|in\s+uso|esist|utilizzat|stat[ao])|j[áa]\s+(?:existe|est[áa]|registad|cadastrad|foi)|"
    r"al\s+in\s+gebruik|bestaat\s+al|ju[żz]\s+(?:istnieje|zarejestrowan|zaj[ęe]t)", re.I)
_TAKEN = re.compile(r"(?:not|n.t|no\s+longer)\s+(?:be\s+)?(?:available|used)|unavailable|nicht\s+verf[üu]gbar|"
                    r"no\s+est[áa]\s+disponible|indisponible|n[ãa]o\s+(?:est[áa]\s+)?dispon[íi]vel", re.I)
_NAME_TAKEN = re.compile(r"user\s?-?name|user\s?id\b|nick\s?-?name|display\s+name|(?:shop|store|seller)\s+name|handle|"
                         r"benutzername|nom\s+d.utilisateur|nombre\s+de\s+usuario|nome\s+utente|\burl\b|subdomain|"
                         r"(?:web|site|shop|store)\s?-?address", re.I)

_TOOK = re.compile(
    r"thank(?:s\b|\s?you)|(?:account|profile|application|request|registration|order|message)\s+(?:(?:was|has\s+been|is|were)\s+)?"
    r"(?:now\s+|successfully\s+)?(?:created|registered|opened|received|submitted|sent|complete)|"
    r"(?:we|we.ve|have)\s+(?:just\s+)?(?:sent|e-?mailed|texted)\b|"
    r"check\s+your\s+(?:e-?mails?|inbox|phone|messages)\b(?!\s+(?:address|number))|"
    r"success(?:ful)?|welcome\s+aboard|almost\s+(?:done|there)|vielen\s+dank|erfolgreich|gracias|merci\b|grazie|obrigad", re.I)
_NEXT = re.compile(
    r"verification\s+(?:is\s+)?(?:required|needed|code)|(?:confirm|verify|activate)\s+your\s+(?:e-?mail|phone|account|address|number)|"
    r"check\s+your\s+(?:e-?mails?|inbox|phone|messages)\b(?!\s+(?:address|number))|(?:security|confirmation|one-?time|sms)\s+code|"
    r"digits?\s+(?:(?!zip|post|area|sort|bank)\w+\s+)?code|"
    r"code\s+(?:we|was|has\s+been)|we(?:.ve|\s+have)?\s+(?:just\s+)?(?:sent|texted|e-?mailed)|two[\s-](?:factor|step)|"
    r"before\s+you\s+can\s+(?:sign|log)|best[äa]tigungscode", re.I)
_FAULT = re.compile(r"wrong|incorrect|invalid|not\s+valid|expired|fail|does\s?n.t\s+match|do\s+not\s+match|falsch|ung[üu]ltig", re.I)
_COUNTERS = re.compile(
    r"google-?analytics|googletagmanager|analytics\.google|doubleclick|googleads|googlesyndication|/recaptcha/|hcaptcha|"
    r"challenges\.cloudflare|cloudflareinsights|arkoselabs|connect\.facebook|facebook\.com/tr|segment\.(?:io|com)|mixpanel|amplitude|"
    r"hotjar|clarity\.ms|sentry|datadog|browser-intake|nr-data|newrelic|fullstory|heapanalytics|optimizely|bugsnag|logrocket|"
    r"posthog|analytics\.tiktok|bat\.bing|px\.ads\.linkedin|ct\.pinterest|sc-static|tr\.snapchat|matomo|plausible\.io", re.I)
_SAFE = ("GET", "HEAD", "OPTIONS")


class FormError(ValueError):
    code = ""

    def __init__(self, msg: str = "", code: str = "", **data: Any):
        super().__init__(msg)
        if code:
            self.code = code
        self.data = data


def words(key: str, **kw: Any) -> str:
    return WORDS[key].format(**kw)


def refuse(code: str, key: str | None = None, data: dict | None = None, **kw: Any) -> FormError:
    return FormError(words(key or code, **kw), code, **(data or {}))


def protected(a: dict) -> bool:
    return a.get("vault_kind") == "identity" or a.get("vault_field") == "fact"


def checked(a: dict) -> bool:
    """`type` and `keys` look at the field before they type: a vault value, one of the member's details, and any text whose caller names what the field must be."""
    return bool(a.get("vault_name") or protected(a) or
                any(a.get(k) for k in ("expect_host", "expect_path", "https_only", "field_words")))



_SEP = r"[\s\-.,/()\u00b7\u2010-\u2015]*"
CUT_KEEP = 200
_DAY_WORDS = ("st", "nd", "rd", "th", "de", "del", "of", "the")
_ESCAPED = re.compile(r"\d+(?:(?:%[0-9A-F]{2}|\\/)\d+)+")
_PLAIN = re.compile(r"[\w\s\-.,/()\u00b7\u2010-\u2015]+")
_UNMASKED = ("path", "file", "screenshot_id", "copy_to")


def _esc(c: str) -> str:
    """One character as both Python's and JavaScript's regular expressions read it."""
    return c if c.isalnum() or c == "_" or ord(c) > 127 else "\\" + c


def _parts(s: str) -> tuple[list[str], str]:
    s = str(s or "").strip()
    if _PLAIN.fullmatch(s) and any(c.isdigit() for c in s):
        runs = re.findall(r"\d+|[^\W\d_]+", s)
        digits = [r for r in runs if r[0].isdigit()]
        names = [r for r in runs if not r[0].isdigit() and r.lower() not in _DAY_WORDS]
        if len(runs) == len(digits) == 3 and sum(map(len, digits)) < 7:
            return runs, _SEP[:-1] + "+"
        if len(digits) == 2 and min(map(len, digits)) <= 2 and max(map(len, digits)) in (2, 4) and \
                len(names) == 1 and len(names[0]) > 2:
            return runs, _SEP
        return [_esc(c) for c in s if c.isalnum() or c == "_"], _SEP
    if _ESCAPED.fullmatch(s):
        return [_esc(c) for c in s], ""
    return [_esc(c) for c in s if not c.isspace()], r"\s*"


class Hide:
    """The strings a command must never show (its `mask`), in any answer, address, error or picture."""
    shut = False

    def __init__(self, strings: Any = None):
        src: list[str] = []
        self._tail = CUT_KEEP
        for s in dict.fromkeys(str(x) for x in (strings or []) if x):
            chars, sep = _parts(s)
            if len("".join(chars)) < MASK_MIN:
                continue
            src.append(sep.join(chars))
            self._tail = max(self._tail, len(s))
            for v in {urllib.parse.quote(s, safe=""), urllib.parse.quote_plus(s), html.escape(s),
                      json.dumps(s)[1:-1]} - {s}:
                src.append("".join(_esc(c) for c in v))
        self.sources = sorted(dict.fromkeys(src), key=len, reverse=True)
        self._rx = [re.compile(p, re.I) for p in self.sources]

    def __bool__(self) -> bool:
        return bool(self._rx)

    def text(self, s: Any) -> str:
        s = "" if s is None else str(s)
        for r in self._rx:
            s = r.sub(MASK, s)
        return s

    def cut(self, s: Any, n: int, was: int | None = None) -> str:
        """`s` masked, then cut to `n` — and when it may have been cut before (`was`: it is that long), its end goes too: the beginning of a masked string may stand there."""
        s = str("" if s is None else s)
        whole = was is None or len(s) < was
        s = self.text(s)
        if not whole and self:
            s = s[:-self._tail]
            return (s if len(s) < n else s[:n - 1]).rstrip() + "…"
        return s if len(s) <= n else s[:n - 1].rstrip() + "…"

    def deep(self, v: Any) -> Any:
        if not self._rx:
            return v
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, (int, float)):
            return MASK if len(str(v)) >= 7 and self.text(str(v)) != str(v) else v
        if isinstance(v, (list, tuple)):
            return [self.deep(x) for x in v]
        if isinstance(v, dict):
            return {k: x if k in _UNMASKED else self.deep(x) for k, x in v.items()}
        return v

    def selector(self, s: str) -> str:
        """A selector as the caller gets it (browser_access.Marks: a handle for one that holds a value)."""
        return self.deep(s)

    def look(self, pg: Any) -> bool:
        """The page is about to be drawn: whether what it must not show is known (browser_access.Marks reads it first)."""
        return True

    def error(self, e: BaseException) -> BaseException:
        """The error in the same words without the strings — the same class with what it carries, else a plain one."""
        msg = str(e)
        text = self.text(msg)
        data = getattr(e, "data", None)
        if text == msg and not data:
            return e
        try:
            out = type(e)(text)
            out.__dict__.update({**e.__dict__, **({"data": self.deep(data)} if data else {})})
            return out if str(out) == text else RuntimeError(text)
        except Exception:
            return RuntimeError(text)


def hide_of(a: dict) -> Hide:
    """What a command hides: the marks of an access job (`_marks`, set by the worker alone), else the strings of its `mask`."""
    return a.get("_marks") or Hide(a.get("mask"))



_LIB = r"""
  const clean = (t, n) => String(t == null ? '' : t).replace(/\s+/g, ' ').trim().slice(0, n || 400);
  const up = e => e.parentElement || (e.getRootNode && e.getRootNode().host) || null;
  const shown = e => { try { if (!e.getClientRects().length) return false; const s = getComputedStyle(e);
    if (s.visibility === 'hidden' || s.display === 'none') return false; const r = e.getBoundingClientRect();
    return r.width > 2 && r.height > 2 && r.right + scrollX > 0 && r.bottom + scrollY > 0; } catch (_) { return false; } };
  const seen = e => shown(e) && (!e.checkVisibility || e.checkVisibility({checkOpacity: true, opacityProperty: true}));
  const roots = (() => { const a = [document]; for (let i = 0; i < a.length && a.length < 5000; i++)
    for (const e of a[i].querySelectorAll('*')) if (e.shadowRoot) a.push(e.shadowRoot); return a; })();
  const all = css => roots.flatMap(r => [...r.querySelectorAll(css)]);
  const typ = e => String(e.type || '').toLowerCase();
  const cls = e => (e.getAttribute('class') || '') + ' ' + (e.id || '');
  const CTRL = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image]):not([type=reset]),' +
    'select,textarea,[contenteditable=""],[contenteditable=true],[role=textbox],[role=combobox],[role=checkbox],' +
    '[role=switch],[role=radio]';
  const TICK = 'input[type=checkbox],[role=checkbox],[role=switch],[role=menuitemcheckbox]';
  const boxy = e => /^(checkbox|radio|file)$/.test(typ(e));
  const labels = e => { try { return [...(e.labels || [])]; } catch (_) { return []; } };
  const counts = e => shown(e) || (boxy(e) && labels(e).some(shown));
  // the text a person reads in `node`: no scripts, no hidden parts, no field's content, no button's caption
  const words = (node, n) => { const out = []; const walk = x => { if (x.nodeType === 3) { out.push(x.data); return; }
    if (x.nodeType !== 1) return;
    if (/^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|SELECT|TEXTAREA|OPTION|DATALIST|SVG|IFRAME)$/i.test(x.tagName)) return;
    if (x !== node && (x.tagName === 'BUTTON' || x.getAttribute('role') === 'button')) return;
    const s = getComputedStyle(x); if (s.display === 'none' || s.visibility === 'hidden') return;
    const gap = s.display !== 'inline'; if (gap) out.push(' ');
    for (const c of (x.shadowRoot ? x.shadowRoot.childNodes : x.childNodes)) walk(c);
    if (x.tagName === 'SLOT') for (const c of x.assignedNodes()) walk(c);
    if (gap) out.push(' '); }; walk(node); return clean(out.join(''), n); };
  const byId = (e, i) => { const r = e.getRootNode(); return r.getElementById ? r.getElementById(i) : null; };
  const named = (e, a) => (e.getAttribute(a) || '').split(/\s+/).filter(Boolean).map(i => byId(e, i)).filter(Boolean);
  const read = (x, n) => words(x, n) || clean(x.textContent, n);
  // its own label: aria-labelledby, <label>, aria-label — then what stands in the empty field, or its tooltip
  const strict = (e, n) => { let t = named(e, 'aria-labelledby').map(x => read(x, n)).join(' ');
    if (!t.trim()) t = labels(e).map(l => read(l, n)).join(' ');
    if (!t.trim()) t = e.getAttribute('aria-label') || ''; return clean(t, n); };
  const hint = (e, n) => clean(e.getAttribute('placeholder') || e.getAttribute('title') || '', n);
  const own = (e, n) => strict(e, n) || hint(e, n);
  const others = (p, e) => [...p.querySelectorAll(CTRL)].some(x => x !== e && !e.contains(x) && !x.contains(e) && counts(x));
  // the smallest box around it that holds words and no other field
  const nearBox = (e, more) => { let p = e; for (let i = 0; i < 6; i++) { p = up(p);
    if (!p || p === document.body || p === document.documentElement || others(p, e)) return null;
    if (words(p, 400).length > (more || 1)) return p; } return null; };
  // the words in front of it — none when they stand on a line of their own behind a box: they are that box's
  const before = (e, n) => { let x = e, broke = false; const INL = x => /^(inline|contents)/.test(getComputedStyle(x).display);
    const boxs = s => { for (let p = s.previousSibling; p; p = p.previousSibling) { if (p.nodeType !== 1) continue;
      if (isBox(p)) return true; if (/^(BR|HR)$/.test(p.tagName) || !INL(p) || p.querySelector(CTRL)) return false; } return false; };
    for (let i = 0; i < 4 && x && x !== document.body; i++) {
      for (let s = x.previousSibling; s; s = s.previousSibling) {
        if (s.nodeType === 3) { const t = clean(s.data, n); if (t.length > 1) return broke && boxs(s) ? '' : t; continue; }
        if (s.nodeType !== 1) continue; if (s.matches(CTRL) || s.querySelector(CTRL)) return '';
        if (/^(BR|HR)$/.test(s.tagName) || !INL(s)) broke = true;
        const t = words(s, n); if (t.length > 1 && !(s.matches(ERR) && BAD.test(t))) return broke && boxs(s) ? '' : t; }
      x = up(x); } return ''; };
  const isBox = e => e.matches(TICK) || typ(e) === 'radio' || e.getAttribute('role') === 'radio';
  // `node` as it is read: its texts, fields and line breaks in order (`cut`: a button) — without what is another field's
  // own label; `e` is in it whether it shows or not
  const flow = (node, e) => { const out = [], theirs = new Set(all('[aria-labelledby]').filter(x => x !== e && x.matches(CTRL))
      .flatMap(x => named(x, 'aria-labelledby'))), mine = new Set(named(e, 'aria-labelledby'));
    const walk = (x, off) => { if (x.nodeType === 3) { if (!off) out.push({t: x.data, n: x}); return; }
      if (x.nodeType !== 1) return; const c = x === e || (x.matches(CTRL) && counts(x)), s = getComputedStyle(x);
      if (!c && (s.display === 'none' || s.visibility === 'hidden')) return;
      if (/^(BR|HR)$/.test(x.tagName)) { out.push({br: 1}); return; }
      if (!c && /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|SELECT|TEXTAREA|OPTION|DATALIST|SVG|IFRAME)$/i.test(x.tagName)) return;
      if (!c && (x.tagName === 'BUTTON' || x.getAttribute('role') === 'button')) { out.push({cut: 1}); return; }
      const gap = !/^(inline|contents|ruby)/.test(s.display); if (gap) out.push({br: 1});
      if (c) out.push({c: x}); else {
        const no = off || (x.tagName === 'LABEL' && x.control && x.control !== e) || (theirs.has(x) && !mine.has(x));
        for (const k of (x.shadowRoot ? x.shadowRoot.childNodes : x.childNodes)) walk(k, no);
        if (x.tagName === 'SLOT') for (const k of x.assignedNodes()) walk(k, no); }
      if (gap) out.push({br: 1}); }; walk(node, false); return out; };
  // the words beside a box that has no label and stands among other fields: on its line (`line`), or between those
  // fields. Each box's words come after it, or before it — as the row shows by where it begins and ends; words that could
  // be another box's are nobody's (label ''). `around`: what stands on both sides of it
  const beside = (e, line, n) => { let p = e; for (let i = 0; i < 12; i++) { const u = up(p); if (!u) break; p = u;
      if (p === document.body || others(p, e)) break; }
    while (p !== document.body && up(p) && /^(inline|contents)/.test(getComputedStyle(p).display)) p = up(p);
    const a = flow(p, e).filter(x => !x.cut || isBox(e)), at = a.findIndex(x => x.c === e);   // (a button's words go on past the next)
    if (at < 0) return {label: '', around: '', nodes: []};
    const side = (i, d) => { const got = []; let j = i + d;
      for (; a[j] && !a[j].c && !a[j].cut && !(line && a[j].br); j += d) got.push(a[j]);
      if (d < 0) got.reverse(); const c = a[j] && a[j].c;
      return {got, text: clean(got.map(x => x.br ? ' ' : x.t).join(''), n), next: c && isBox(c) && !labels(c).some(shown) ? j : -1}; };
    const end = d => { let i = at, x = side(i, d); while (x.next >= 0) { i = x.next; x = side(i, d); } return x.text; };
    const l = side(at, -1), r = side(at, 1); let its = [];
    if (l.next < 0 && r.next < 0) its = [l, r];                         // (no other box beside it: all of it is its own)
    else { const first = end(-1), last = end(1);
      if (!first && last) its = [r]; else if (first && !last) its = [l];
      else if (l.text && !r.text && l.next < 0) its = [l]; else if (r.text && !l.text && r.next < 0) its = [r]; }
    return {label: clean(its.map(x => x.text).join(' '), n), around: clean(l.text + ' ' + r.text, n),
      nodes: its.flatMap(x => x.got).map(x => x.n).filter(Boolean)}; };
  // a box's words: its visible label, or what a drawn one holds; else what stands beside it. A name only programs read
  // (aria-label) that says something else than the page is said with the page's words, never instead of them
  const flat = t => t.toLowerCase().replace(/[\s\p{P}]+/gu, ' ').trim();
  const boxWords = (e, n) => { const real = [...named(e, 'aria-labelledby'), ...labels(e)].filter(shown);
    const own_ = clean([...new Set(real.map(x => read(x, n)))].join(' '), n) || (e.tagName === 'INPUT' ? '' : words(e, n)), b = nearBox(e);
    let by = b ? {label: words(b, n), around: words(b, n), nodes: []} : beside(e, true, n);
    if (!b && !own_ && !by.around) by = beside(e, false, n);
    const from = [...real, e, ...(b ? [b] : [])], spoken = strict(e, n), S = flat(spoken), V = flat(by.label);
    if (own_) return {label: own_, around: by.around, from, nodes: []};
    if (S && V && S !== V) return {label: V.includes(S) ? by.label : S.includes(V) ? spoken : clean(spoken + ' \u2014 ' + by.label, n),
      around: by.around, from, nodes: by.nodes, both: true};
    return {label: by.label || spoken || hint(e, n), around: by.around, from, nodes: by.nodes}; };
  const near = (e, n) => { if (isBox(e)) return boxWords(e, n).label; const b = nearBox(e); return b ? words(b, n) : before(e, n); };
  // a selector the worker finds this element with again (Playwright's css looks through open shadow roots, so it must
  // be the only match in all of them)
  const q = v => String(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  const alone = s => { try { let n = 0; for (const r of roots) { n += r.querySelectorAll(s).length; if (n > 1) return false; }
    return n === 1; } catch (_) { return false; } };
  const sel = e => { const t = e.tagName.toLowerCase(), tries = [];
    if (e.id) tries.push(/^[A-Za-z][\w-]*$/.test(e.id) ? '#' + e.id : `[id="${q(e.id)}"]`);
    const at = a => e.getAttribute(a);
    if (at('name')) { tries.push(`${t}[name="${q(at('name'))}"]`);
      if (at('value') && /^(checkbox|radio|submit|button)$/.test(typ(e)))
        tries.push(`${t}[name="${q(at('name'))}"][value="${q(at('value'))}"]`); }
    for (const a of ['data-testid', 'data-test', 'autocomplete', 'aria-label', 'placeholder'])
      if (at(a) && at(a).length <= 80) tries.push(`${t}[${a}="${q(at(a))}"]`);
    if (/^(submit|file|password|email|tel)$/.test(at('type') || '')) tries.push(`${t}[type="${at('type')}"]`);
    for (const s of tries) if (s.length <= 300 && alone(s)) return s;
    const steps = []; let x = e; const root = e.getRootNode();
    for (; x && x.nodeType === 1; x = x.parentElement) {
      if (x !== e && x.id && /^[A-Za-z][\w-]*$/.test(x.id) && alone('#' + x.id)) { steps.unshift('#' + x.id); break; }
      const k = x.tagName, sibs = x.parentNode ? [...x.parentNode.children].filter(y => y.tagName === k) : [x];
      steps.unshift(k.toLowerCase() + (sibs.length > 1 ? `:nth-of-type(${sibs.indexOf(x) + 1})` : '')); }
    const path = steps.join(' > ');
    return root.host ? sel(root.host) + ' >> ' + path : path; };
  // what the site says is wrong
  const ERR = '[role=alert],[role=alertdialog],[aria-live=assertive],[class*="error" i],[class*="invalid" i],' +
    '[class*="danger" i],[class*="fail" i],[id*="error" i]';
  const HARD = /error|invalid|danger|fail/i;
  const BAD = new RegExp('error|invalid|incorrect|wrong|failed|required|must |cannot|can.t |could ?n.?t|unable|' +
    'not (valid|allowed|match|accepted|possible|available)|do(es)? not|already|too (short|long|weak|many|common)|' +
    'please (enter|provide|correct|select|choose|fill|use)|missing|denied|rejected|expired|at least|ung[uü]ltig|fehler|' +
    'erforderlich|pflichtfeld|bereits|inv[aá]lid|obligator|requerid|erreur|obligatoire|d[eé]j[aà]|errore|obbligator', 'i');
  const GOOD = new RegExp('success|thank|welcome|sent |check your (e-?mail|inbox)|verify your|confirm your|created|' +
    'almost done|erfolgreich|danke|gracias|merci|grazie|enviad|envoy|gesendet', 'i');
  const says = x => { const t = words(x, 301); return t.length > 1 && t.length <= 300 ? t : ''; };
  const holds = x => x.matches(CTRL) || !!x.querySelector(CTRL);
  // a class that marks the field — never Angular's on one nobody touched yet: it is there from the first draw
  const marked = e => { const c = [...e.classList], fresh = c.includes('ng-untouched') || c.includes('ng-pristine');
    return c.some(x => /(^|[_-])(is-)?(invalid|error)([_-]|$)/i.test(x) && !/^(no|non|not|without)[_-]/i.test(x) &&
      !(fresh && x === 'ng-invalid')); };
  // `how` it is wrong: the site's words for it (said), the site's mark alone (mark), only the browser's own rule (native), or
  // words that speak up beside it and may be no fault at all (soft: role=alert)
  const bad = t => BAD.test(t) && !(GOOD.test(t) && !/error|invalid|already/i.test(t));
  const wrong = e => { const ai = e.getAttribute('aria-invalid'), aria = !!ai && ai !== 'false'; let mark = marked(e), native = false;
    try { native = !(e.form && e.form.noValidate) && e.matches(':user-invalid'); } catch (_) {}
    for (const x of named(e, 'aria-errormessage')) { const t = shown(x) && says(x); if (t) return {el: x, text: t, how: 'said'}; }
    for (const x of named(e, 'aria-describedby')) { const t = shown(x) && says(x);
      if (t && (aria || mark || HARD.test(cls(x)))) return {el: x, text: t, how: 'said'};
      if (t && (native || (x.getAttribute('role') === 'alert' && bad(t)))) return {el: x, text: t, how: native ? 'native' : 'soft'}; }
    let p = e; for (let i = 0; i < 4; i++) { p = up(p); if (!p || p === document.body || others(p, e)) break;
      for (const x of p.querySelectorAll(ERR)) { if (holds(x) || x.tagName === 'LABEL' || !seen(x)) continue;
        const t = says(x), hard = HARD.test(cls(x));
        if (t && t !== '*' && (hard || bad(t))) return {el: x, text: t, how: hard ? 'said' : 'soft'}; } }
    if (mark && !aria && (boxy(e) ? !ticked(e) : !e.value)) mark = false;       // (an empty field, and nothing said about it)
    return aria || mark || native ? {el: e, text: clean(e.validationMessage || '', 300), how: aria || mark ? 'mark' : 'native'} : null; };
  const controls = () => all(CTRL).filter(e => !e.disabled && (boxy(e) ? counts(e) : seen(e)));
  // `how`: as in `wrong`, of the field `c` — or a message of no field: in an element the site calls an error (hard), or in
  // one that only speaks up (soft: role=alert), as good news and next steps do too
  const errs = () => { const out = [], used = new Set();
    for (const c of controls()) { const w = wrong(c); if (w) { used.add(w.el);
      out.push({el: w.el, field: own(c, 400) || near(c, 400), message: w.text, how: w.how, c}); } }
    for (const x of all(ERR)) { if (used.has(x) || holds(x) || !seen(x)) continue; const t = says(x);
      if (!t || [...x.querySelectorAll(ERR)].some(y => seen(y) && says(y) === t)) continue;
      const hard = HARD.test(cls(x)); if (!hard && !bad(t)) continue;
      if (hard && GOOD.test(t) && !BAD.test(t)) continue;
      out.push({el: x, field: '', message: t, how: hard ? 'hard' : 'soft'}); }
    return out; };
  // what opens a file field's window: its <label>, else the first button beside it — none that sends a form or belongs to
  // another field. `close`: only one that shares its box with no other field
  const SENDS = /create|register|sign ?-?up|submit|agree|accept|continue|next|finish|join|send|konto|registr|absenden|weiter/i;
  const opener = (f, close) => { const l = labels(f).find(shown); if (l) return l; let p = f;
    for (let i = 0; i < 5; i++) { p = up(p); if (!p || p === document.body || (close && others(p, f))) return null;
      const b = [...p.querySelectorAll('button,[role=button],label,a,[class*="upload" i],[class*="drop" i]')].find(b => shown(b) &&
        !(b.tagName === 'LABEL' && b.control && b.control !== f) && !(b.form && /^(submit|image)$/.test(typ(b))) &&
        !(SENDS.test(words(b, 80)) && !/file|document|photo|picture|image|upload|attach|browse|datei/i.test(words(b, 80))));
      if (b) return b; } return null; };
  // a CAPTCHA a person must solve now (not the badge of one that only watches) — and whether it is solved
  const captcha = () => { let on = false, done = false;
    for (const f of all('iframe')) { const s = String(f.getAttribute('src') || '').toLowerCase();
      if (!/recaptcha|hcaptcha|turnstile|challenges\.cloudflare\.com|arkoselabs|funcaptcha|geetest|captcha/.test(s)) continue;
      if (f.closest('.grecaptcha-badge') || !shown(f)) continue; on = true; }
    for (const e of all('.g-recaptcha, .h-captcha, .cf-turnstile, [class*="captcha" i] img, img[src*="captcha" i]'))
      if (shown(e) && !/invisible/i.test(e.getAttribute('data-size') || '')) on = true;
    for (const e of all('[name="g-recaptcha-response"],[name="h-captcha-response"],[name="cf-turnstile-response"]'))
      if (e.value) done = true;
    return {on, done}; };
  // what a click on it does: a box that agrees, a choice, a field, a link, a button
  const kindOf = e => { if (e.isContentEditable) return {kind: 'text', tag: 'EDITABLE'};
    for (let x = e, i = 0; x && i < 60; x = up(x), i++) { const t = x.tagName, y = typ(x);
      const r = (x.getAttribute('role') || '').toLowerCase().split(/\s+/)[0], k = kind => ({kind, tag: t, type: y});
      if (t === 'INPUT') return k(y === 'checkbox' ? 'tick' : y === 'radio' ? 'radio' : y === 'file' ? 'file' :
        /^(submit|button|image|reset)$/.test(y) ? 'button' : y === 'hidden' ? 'other' : 'text');
      if (t === 'SELECT' || t === 'OPTION' || t === 'OPTGROUP') return k('select');
      if (t === 'TEXTAREA') return k('text');
      if (/^(checkbox|switch|menuitemcheckbox)$/.test(r)) return k('tick');
      if (t === 'LABEL') { const c = x.control ? kindOf(x.control).kind : '';
        return k(/^(tick|file|button)$/.test(c) ? c : 'label'); }
      const pops = /^(listbox|menu|true|grid|dialog|tree)$/.test(x.getAttribute('aria-haspopup') || '');
      if (t === 'BUTTON' && y === 'submit' && x.form) return k('button');
      if (/^(radio|menuitemradio)$/.test(r)) return k('radio');
      if (/^(option|combobox|listbox|gridcell)$/.test(r) || pops) return k('choice');
      if (/^(textbox|searchbox|spinbutton)$/.test(r)) return k('text');
      if (t === 'A' && x.hasAttribute('href')) { try { const u = new URL(x.getAttribute('href'), document.baseURI);
        if (/^https?:$/.test(u.protocol) && u.origin + u.pathname + u.search !==
          location.origin + location.pathname + location.search) return k('link'); } catch (_) {} return k('button'); }
      if (t === 'BUTTON' || /^(button|link|menuitem|tab)$/.test(r)) return k('button');
      if (t === 'LI' && /select|dropdown|option|listbox|combo/i.test([x, x.parentElement, x.parentElement &&
        x.parentElement.parentElement].filter(Boolean).map(cls).join(' '))) return k('choice');
      if (t === 'BODY' || t === 'HTML' || t === 'FORM') return k('other'); }
    return {kind: 'other', tag: e.tagName, type: ''}; };
  const ticked = e => 'checked' in e && e.tagName === 'INPUT' ? !!e.checked : e.getAttribute('aria-checked') === 'true';
"""

PROBE_JS = "([maxFields, maxOptions]) => {" + _LIB + r"""
  const out = {fields: [], buttons: [], files: [], errors: [], frames: [], more: 0};
  out.heads = [...new Set(all('h1,h2,h3,[role=heading]').filter(seen).slice(0, 12).map(h => words(h, 200)).filter(Boolean))];
  const radios = new Map(), forms = all('form');
  const formOf = e => { const i = forms.indexOf(e.form || e.closest('form')); return i < 0 ? {} : {form: String(i)}; };
  const state = (e, filled) => { const w = wrong(e); return w ? {state: 'wrong', message: w.text} :
    {state: filled ? 'filled' : 'empty'}; };
  const named_ = e => { const l = isBox(e) ? near(e, 400) : strict(e, 400), h = hint(e, 400), n = l ? '' : near(e, 400);
    const o = {label: l || h || n}; if (h && l) o.hint = h; if (h && !l && n && n !== h) o.near = n; return o; };
  const reach = e => shown(e) ? sel(e) : (labels(e).filter(shown).map(sel)[0] || sel(e));
  for (const e of all(CTRL)) { const y = typ(e), t = e.tagName, r = e.getAttribute('role') || '';
    if (y === 'file' && t === 'INPUT') continue;
    const native = /^(INPUT|SELECT|TEXTAREA)$/.test(t);
    if (!native && e.querySelector(CTRL)) continue;                     // (a drawn field around a real one)
    if (boxy(e) ? !counts(e) : !(native && t === 'SELECT' ? shown(e) : seen(e))) continue;
    if (out.fields.length >= maxFields) { out.more++; continue; }
    if (y === 'radio' || r === 'radio') { const g = e.closest('[role=radiogroup],fieldset');
      const key = e.name ? (e.form ? forms.indexOf(e.form) : -1) + '|' + e.name : g || e.parentElement;
      let f = radios.get(key);
      if (!f) { const lg = e.closest('fieldset') && e.closest('fieldset').querySelector('legend');
        let p = e.parentElement; for (let i = 0; i < 6 && p && p !== document.body && !others(p, e); i++) p = up(p);
        f = {label: (lg && words(lg, 400)) || (g && own(g, 400)) || (p && before(p, 400)) || '', selector: reach(e),
          type: 'radio', name: e.name || '', required: false, options: [], state: 'empty', ...formOf(e)};
        radios.set(key, f); out.fields.push(f); }
      f.options.push({label: near(e, 400), selector: reach(e), checked: ticked(e)});
      f.required = f.required || !!e.required;
      if (ticked(e) && f.state !== 'wrong') f.state = 'filled';
      const w = wrong(e); if (w && !ticked(e)) { f.state = 'wrong'; f.message = w.text; }
      continue; }
    const f = {...named_(e), selector: reach(e), name: e.getAttribute('name') || '',
      type: t === 'SELECT' ? 'select' : t === 'TEXTAREA' ? 'textarea' : native ? (y || 'text') : (r || 'editable'),
      autocomplete: e.getAttribute('autocomplete') || ''};
    f.required = !!e.required || e.getAttribute('aria-required') === 'true' || /\*\s*$/.test(f.label);
    if (e.maxLength > 0) f.maxlength = e.maxLength;
    if (e.disabled || e.getAttribute('aria-disabled') === 'true') f.disabled = true;
    if (e.readOnly) f.readonly = true;
    let filled;
    if (y === 'checkbox' || /^(checkbox|switch)$/.test(r)) { filled = f.checked = ticked(e); }
    else if (t === 'SELECT') { const o = e.options[e.selectedIndex];
      filled = !!o && o.value !== '' && !o.disabled &&
        !(e.selectedIndex === 0 && /^\W*(select|choose|please|pick|w[aä]hl|bitte|eli[jg]|selec|choisi|scegli)/i.test(o.text));
      f.options = [...e.options].filter(x => !x.disabled && clean(x.text)).slice(0, maxOptions).map(x => clean(x.text));
      if (e.options.length > maxOptions) f.options_total = e.options.length; }
    else filled = native ? !!e.value : !!clean(e.innerText);
    out.fields.push({...f, ...formOf(e), ...state(e, filled)}); }
  for (const e of all('input[type=file]')) { const vis = seen(e), by = vis ? null : opener(e);
    if (e.disabled || !vis && !by && !e.name && !e.id) continue;
    const b = nearBox(e);
    out.files.push({label: strict(e, 400) || (b && words(b, 400)) || (by && read(by, 400)) || before(e, 400), selector: sel(e),
      name: e.getAttribute('name') || '', accept: clean(e.getAttribute('accept') || '', 200), multiple: !!e.multiple,
      required: !!e.required, hidden: !vis, opener: by ? sel(by) : null, ...formOf(e), ...state(e, e.files && e.files.length > 0)}); }
  for (const e of all('button,input[type=submit],input[type=button],input[type=image],[role=button]')) { if (!seen(e)) continue;
    if (out.buttons.length >= 40) break;
    out.buttons.push({text: read(e, 400) || clean(e.getAttribute('value') || e.getAttribute('aria-label') ||
      e.getAttribute('title') || e.getAttribute('alt') || '', 400), selector: sel(e),
      submits: !!(e.form && /^(submit|image)$/.test(typ(e))), disabled: !!e.disabled ||
      e.getAttribute('aria-disabled') === 'true', ...formOf(e)}); }
  const own_ = new Set(out.fields.map(f => f.message).filter(Boolean));
  out.errors = [...new Set(errs().map(x => x.message))].filter(m => m && !own_.has(m)).slice(0, 5);
  for (const f of all('iframe')) { const r = f.getBoundingClientRect();
    if (shown(f) && r.width * r.height > 10000 && !/captcha|turnstile|cloudflare/i.test(f.src || '')) out.frames.push(f.src || ''); }
  const c = captcha(); out.captcha = c.on && !c.done; out.captcha_done = c.done;
  return out; }"""

SELECTOR_JS = "e => {" + _LIB + " return sel(e); }"
FIELD_JS = "e => {" + _LIB + r"""
  return {href: String(document.location.href), label: strict(e, 400) || hint(e, 400), near: near(e, 400),
    hint: hint(e, 400), name: e.getAttribute('name') || '', id: e.id || '', tag: e.tagName.toLowerCase(), type: typ(e),
    autocomplete: e.getAttribute('autocomplete') || '', max: e.maxLength > 0 ? e.maxLength : 0,
    editable: !!e.isContentEditable, accept: e.getAttribute('accept') || '', multiple: !!e.multiple,
    submits: !!(e.form && /^(submit|image)$/.test(typ(e))), shown: shown(e), disabled: !!e.disabled,
    words: e.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName) ? '' : read(e, 400)}; }"""
_SENDS_JS = r"""
  const GOES = /\b(apply|complete|confirm|save|request|start|open|proceed|done|go|place|enrol|validate|verify|order|pay|buy)/i;
  const typedIn = () => all('input,textarea').some(c => !boxy(c) && !/^(hidden|submit|button|image|reset|search)$/.test(typ(c)) &&
    c.getAttribute('role') !== 'searchbox' && shown(c) && !!c.value);
  const mayGo = e => { const b = e.closest('button,input,a,[role=button]') || e, f = b.form || b.closest('form');
    if (/^(submit|image)$/.test(typ(b)) && f && controls().some(c => (c.form === f || f.contains(c)) && typ(c) !== 'search')) return true;
    const t = read(b, 200) || clean(b.getAttribute('value') || b.getAttribute('aria-label') || '', 200);
    return t.length < 80 && (SENDS.test(t) || GOES.test(t)) && !/re-?send|new code|code again|again|cookie/i.test(t) && typedIn(); };
  const drawn = e => { try { return getComputedStyle(e).cursor === 'pointer'; } catch (_) { return false; } };   // (a plain box that acts as one)
  const withSends = (e, k) => (k.kind === 'button' || k.kind === 'other' && drawn(e)) && mayGo(e) ? {...k, sends: true} : k;
"""
NOTICE_JS = "e => {" + _LIB + r"""
  const b = e.closest('button,[role=button],input,a') || e, name = x => read(x, 200) || clean(x.getAttribute('value') ||
    x.getAttribute('aria-label') || x.getAttribute('title') || '', 200);
  if (b.form || b.closest('form')) return null;
  const field = c => !boxy(c) && !/^(hidden|submit|button|image|reset)$/.test(typ(c));
  const inside = (x, c) => { for (let p = c; p; p = up(p)) if (p === x) return true; return false; };
  const every = all('input,textarea,select,[contenteditable=true]').filter(field), fields = x => every.some(c => inside(x, c));
  let near_ = null, front = null, whole = null;
  for (let p = b, i = 0; p && p !== document.body && p !== document.documentElement; p = up(p), i++) {
    if (p !== b && !fields(p) && i < 7 && !near_ && /cookie/i.test(words(p, 3000))) near_ = p;
    try { if (p.matches('dialog,[role=dialog],[role=alertdialog],[aria-modal=true]') ||
      /^(fixed|sticky)$/.test(getComputedStyle(p).position)) { if (fields(p)) whole = whole || p; else front = p; } } catch (_) {} }
  const framed = window !== window.parent && !every.length; if (framed) front = front || document.body;
  const box = front || near_ || whole; if (!box) return null;
  const plain = (n, no = 'button,[role=button],input,select,textarea,script,style,noscript,template') => { let s = '';
    for (const c of [...(n.shadowRoot ? n.shadowRoot.childNodes : []), ...n.childNodes]) { if (c.nodeType === 3) s += c.data;
    else if (c.nodeType === 1 && !c.matches(no) && getComputedStyle(c).display !== 'none') s += ' ' + plain(c, no) + ' '; } return s; };
  const link = x => x.tagName === 'A' && /^https?:/.test(x.href || '') && x.getAttribute('role') !== 'button' &&
    !/^#/.test(x.getAttribute('href') || '');
  const rest = all('button,[role=button],input[type=button],a').filter(x => x !== b && inside(box, x) && shown(x) &&
    !x.contains(b) && !b.contains(x)), said = l => l.map(name).filter(Boolean).slice(0, 20);
  const bar = box === front && !framed && !box.matches('dialog,[role=dialog],[role=alertdialog],[aria-modal=true]') &&
    (box.matches('nav,header,[role=navigation],[role=banner],[role=tablist],[role=toolbar]') ||
     !clean(plain(box, 'a,button,[role=button],[role=tab],input,select,textarea,script,style,noscript,template'), 200));
  return {text: words(box, 3000), said: clean(plain(box), 6000), bar, label: name(b) || (/close|dismiss/i.test(cls(b)) ? 'close' : ''),
    others: said(rest.filter(x => !link(x))), links: said(rest.filter(link)), fields: fields(box), inline: box === near_, framed,
    over: framed || every.some(c => !inside(box, c) && typ(c) !== 'search' && c.tagName !== 'SELECT' && shown(c) &&
      !!(c.isContentEditable ? c.textContent : c.value))}; }"""
KIND_JS = "e => {" + _LIB + _SENDS_JS + r"""
  const out = [withSends(e, kindOf(e))]; const r = e.getBoundingClientRect();
  let x = r.left + r.width / 2, y = r.top + r.height / 2, h = document.elementFromPoint(x, y);
  while (h && h.shadowRoot && h.shadowRoot.elementFromPoint(x, y) && h.shadowRoot.elementFromPoint(x, y) !== h)
    h = h.shadowRoot.elementFromPoint(x, y);
  for (let p = h; p; p = up(p)) if (p === e) { if (h !== e) out.push(withSends(h, kindOf(h))); break; }
  return out; }"""
POINT_JS = """([x, y]) => { let h = document.elementFromPoint(x, y);
  while (h && h.shadowRoot && h.shadowRoot.elementFromPoint(x, y) && h.shadowRoot.elementFromPoint(x, y) !== h)
    h = h.shadowRoot.elementFromPoint(x, y);
  return h; }"""
INNER_JS = """e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  return [r.left + e.clientLeft + parseFloat(s.paddingLeft || 0), r.top + e.clientTop + parseFloat(s.paddingTop || 0)]; }"""
DEEP_FOCUS_JS = """e => { let f = e; while (f && f.shadowRoot && f.shadowRoot.activeElement) f = f.shadowRoot.activeElement;
  return f; }"""
PICK_JS = r"""(e, values) => { const n = t => String(t == null ? '' : t).replace(/\s+/g, ' ').trim().toLowerCase();
  const o = [...e.options], ok = x => !x.disabled && !(x.parentElement && x.parentElement.disabled);
  for (const v of values) for (const fits of [x => x.value === String(v), x => x.value !== '' && n(x.value) === n(v),
      x => n(x.text) === n(v), x => n(x.label) === n(v)]) {
    if (!n(v)) continue; const i = o.findIndex(x => ok(x) && fits(x)); if (i >= 0) return {i, label: o[i].text}; }
  return {i: -1, options: o.filter(x => ok(x) && n(x.text)).map(x => x.text.replace(/\s+/g, ' ').trim())}; }"""
REFILLED_JS = """names => { const want = new Set(names); const roots = [document];
  for (let i = 0; i < roots.length; i++) { for (const e of roots[i].querySelectorAll('*')) {
    if (e.shadowRoot) roots.push(e.shadowRoot);
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) && !/^(submit|button|image|reset|checkbox|radio)$/.test(e.type || '')
        && want.has(e.name || e.id || '') && e.value) return true; } }
  return false; }"""
ACCEPT_JS = "([e, max]) => {" + _LIB + r"""
  const k = kindOf(e), tick = k.kind === 'tick' || e.matches(TICK);
  const kind = tick ? (e.getAttribute('role') === 'switch' ? 'switch' : 'checkbox') : k.kind;
  const links = b => (b.tagName === 'A' ? [b] : [...b.querySelectorAll('a')]).filter(shown).map(a => { let h = '';
    try { const u = new URL(a.getAttribute('href') || '', document.baseURI); h = /^https?:$/.test(u.protocol) ? u.href : ''; } catch (_) {}
    return {text: words(a, 400), href: h}; });
  let boxes = [...named(e, 'aria-labelledby'), ...labels(e)], label = strict(e, max + 1), around = '', both = false;
  if (kind === 'button' || kind === 'link' || kind === 'other') { label = read(e, max + 1) ||
      clean(e.getAttribute('value') || e.getAttribute('aria-label') || '', max + 1);
    // the sentence beside the button ("By clicking … you agree to …"): the nearest words of the form that no field has
    let p = e; const bits = []; for (let i = 0; i < 4; i++) { const from = p; p = up(p); if (!p || p === document.body) break;
      for (const s of p.children) { if (s === from || s.contains(e) || s.matches(CTRL + ',button,[role=button]') ||
          s.querySelector(CTRL) || !shown(s)) continue;
        const t = words(s, max);
        if (t && (s.querySelector('a') || /agree|accept|terms|policy|consent/i.test(t))) { bits.push(t); boxes.push(s); } }
      if (bits.length) break; }
    const line = beside(e, true, max + 1);           // (words that stand in the form itself, in no element of their own)
    around = clean([...bits.filter(t => !line.around.includes(t)), line.around].join(' '), max + 1);
    boxes.push(...new Set(line.nodes.map(n => n.parentElement && n.parentElement.closest('a')).filter(Boolean))); }
  else if (isBox(e)) { const w = boxWords(e, max + 1); ({label, around} = w); both = !!w.both; boxes = [...w.from,
      ...new Set(w.nodes.map(n => n.parentElement && n.parentElement.closest('a')).filter(Boolean))]; }
  else { const b = nearBox(e); if (b) { around = words(b, max + 1); boxes.push(b); } else if (!label) label = before(e, max + 1);
    if (!label) label = around || hint(e, max + 1); }
  const seenLinks = new Set(), found = [];
  for (const b of boxes) for (const l of links(b)) { const id = l.text + '|' + l.href;
    if (!seenLinks.has(id)) { seenLinks.add(id); found.push(l); } }
  return {kind, label: label.slice(0, max), around: !both && flat(label).includes(flat(around)) ? '' : around.slice(0, max),
    cut: label.length > max || around.length > max, links: found.slice(0, 20), checked: tick || kind === 'radio' ? ticked(e) : null,
    required: !!e.required || e.getAttribute('aria-required') === 'true',
    disabled: !!e.disabled || e.getAttribute('aria-disabled') === 'true',
    submits: !!(e.form && /^(submit|image)$/.test(typ(e))), href: String(document.location.href)}; }"""
TIED_JS = "e => {" + _LIB + r"""
  if (kindOf(e).kind === 'file') return true;
  return all('input[type=file]').some(f => { const o = f.disabled ? null : opener(f, true);
    return !!o && (o === e || o.contains(e)); }); }"""
BOX_JS = """e => { if (e.tagName === 'LABEL' && e.control) return e.control;
  const t = 'input[type=checkbox],input[type=radio],[role=checkbox],[role=switch],[role=radio]';
  if (e.matches(t) || /^(BUTTON|A|INPUT)$/.test(e.tagName) || e.getAttribute('role') === 'button') return e;
  const l = [...e.querySelectorAll(t)]; return l.length === 1 ? l[0] : e; }"""
MARK = "data-hcb-file"
MARK_JS = f"(e, m) => m ? e.setAttribute('{MARK}', m) : e.removeAttribute('{MARK}')"
MARKED_JS = f"""(() => {{ const roots = [document]; for (let i = 0; i < roots.length; i++) {{
  const e = roots[i].querySelector('[{MARK}="%s"]'); if (e) return e;
  for (const x of roots[i].querySelectorAll('*')) if (x.shadowRoot) roots.push(x.shadowRoot); }} return null; }})()"""
FORM_JS = "(e, tok) => {" + _LIB + r"""
  const key = c => c.tagName.toLowerCase() + ':' + (c.getAttribute('name') || c.id || c.getAttribute('aria-label') ||
    c.getAttribute('placeholder') || typ(c));
  let form = e.form || e.closest('form'), mine = controls().filter(c => !form || form.contains(c) || c.form === form);
  if (!form || !mine.length) { form = null; mine = []; let p = e; for (let i = 0; i < 12 && !mine.length; i++) { p = up(p); if (!p) break;
    mine = [...p.querySelectorAll(CTRL)].filter(counts); } }
  for (const c of all(CTRL)) { const its = mine.includes(c); c.__hcb_own = its ? tok : ''; c.__hcb_other = its ? '' : tok;
    c.__hcb_hint = named(c, 'aria-describedby').filter(shown).map(says); }
  const list = errs(); for (const x of list) x.el.__hcb_err = tok + '|' + x.message;
  window.__hcb_tok = tok;                                      // (this very document, as against one loaded after it)
  window.__hcb_stood = window.__hcb_stood || list.map(x => (x.c ? key(x.c) + '|' : '') + x.message);
  const said = window.__hcb_said = new Set();                  // (where the page writes from now on: the same words again)
  const eye = new MutationObserver(l => { for (const m of l) if (said.size < 5000) said.add(m.target); });
  const k = window.__hcb_held = {tok, pressed: false, sent: false, list: []}, on = {capture: true};
  for (const t of ['pointerdown', 'mousedown', 'click']) window.addEventListener(t, () => { k.pressed = true; }, on);
  for (const r of roots) { eye.observe(r, {childList: true, characterData: true, subtree: true});
    r.addEventListener('submit', v => { if (k.pressed && (!form || v.target === form)) k.sent = true; }, on);
    r.addEventListener('invalid', v => { const c = v.target; if (k.pressed && k.list.length < 8 && c.__hcb_own === tok)
      k.list.push({field: own(c, 400) || near(c, 400), message: clean(c.validationMessage || '', 300)}); }, on); }
  return {sig: [...new Set(mine.map(key))], loose: !form, stood: window.__hcb_stood,
    button: read(e, 200) || clean(e.getAttribute('value') || '', 200)}; }"""
BESIDE_JS = "tok => { window.__hcb_by = tok; }"
CLICKS_JS = """e => { const k = {n: 0}, w = e.ownerDocument.defaultView, hit = () => { k.n++; };
  for (const t of ['pointerdown', 'mousedown', 'click']) w.addEventListener(t, hit, {capture: true, once: true}); return k; }"""
AFTER_JS = "([tok, sig, button, loose, stood]) => {" + _LIB + r"""
  const key = c => c.tagName.toLowerCase() + ':' + (c.getAttribute('name') || c.id || c.getAttribute('aria-label') ||
    c.getAttribute('placeholder') || typ(c));
  const c = captcha(), out = {there: false, fresh: [], old: [], held: [], busy: false, captcha: c.on && !c.done, same: true};
  const same = out.same = window.__hcb_tok === tok; if (!same && window.__hcb_by === tok) return out;
  const press = all('button,input[type=submit],input[type=image],[role=button],a').filter(shown).filter(b =>
    (read(b, 200) || clean(b.getAttribute('value') || '', 200)) === button);
  const home = x => loose ? 0 : x.form || x.closest('form') || 0, list = errs(), sets = new Map();
  for (const x of all(CTRL)) { if (!counts(x) || x.__hcb_other === tok) continue; const g = home(x);
    sets.set(g, [...(sets.get(g) || []), x]); }
  const its = (x, l) => !!x.c && l.includes(x.c) && sig.includes(key(x.c)); let mine = [];
  for (const [g, l] of sets) { const have = new Set(l.map(key));
    if (!sig.length || sig.filter(k => have.has(k)).length < Math.max(1, Math.ceil(sig.length * 0.6))) continue;
    if (l.some(x => x.__hcb_own === tok) || press.some(b => !home(b) || home(b) === g) ||
        list.some(x => x.how !== 'native' && its(x, l))) { mine = l; break; } }
  out.there = sig.length ? mine.length > 0 : press.length > 0; if (!out.there) return out;
  const said = [...(window.__hcb_said || [])], say = l => l.slice(0, 8).map(x => ({field: x.field, message: x.message, how: x.how}));
  const now = list.filter(x => !x.c || its(x, mine));
  for (const x of now) if (x.how === 'said' && x.c && (x.c.__hcb_hint || []).includes(x.message)) x.how = 'mark';   // (its hint of before)
  const fresh = now.filter(x => (!same || x.el.__hcb_err !== tok + '|' + x.message || said.some(n => x.el.contains(n))) &&
    (x.c ? same || !stood.includes(key(x.c) + '|' + x.message) : !stood.includes(x.message)));
  const k = window.__hcb_held; if (same && k && k.tok === tok && !k.sent) out.held = k.list;
  out.busy = press.some(b => b.disabled || b.getAttribute('aria-busy') === 'true' || b.getAttribute('aria-disabled') === 'true')
    || all('[aria-busy=true]').some(shown);
  return {...out, fresh: say(fresh), old: say(now.filter(x => !fresh.includes(x)))}; }"""
READ_JS = """e => /^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) ? {type: String(e.type || ''), v: String(e.value || '')}
  : {type: '', v: String(e.innerText || e.textContent || '')}"""
_DRAWN = r"""
  const drawnBy = (e, at) => { let c = ''; try { c = getComputedStyle(e, at).content || ''; } catch (_) {}
    if (!c || c === 'none' || c === 'normal') return ''; let out = '';
    for (const m of c.matchAll(/"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|attr\(\s*([\w-]+)[^)]*\)/g))
      out += m[3] ? e.getAttribute(m[3]) || '' :
      (m[1] === undefined ? m[2] : m[1]).replace(/\\([0-9a-f]{1,6})\s?/gi, (_, h) => { try { return String.fromCodePoint(parseInt(h, 16)); }
        catch (_) { return ''; } }).replace(/\\(.)/g, '$1');
    return out; };
"""
COVER_JS = "([srcs, tok, tag, names]) => {" + _DRAWN + r"""
  const rx = srcs.map(s => new RegExp(s, 'gi')), dotted = new Set(names); let n = 0, left = 0;
  const hits = t => { const out = []; if (!t) return out; for (const r of rx) { r.lastIndex = 0; let m;
    while ((m = r.exec(t))) { if (!m[0]) { r.lastIndex++; continue; } out.push([m.index, m.index + m[0].length]); } } return out; };
  const up = e => e.parentElement || (e.getRootNode().host || null);
  const drawn = e => { try { return e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden'; }
    catch (_) { return false; } };
  const has = e => { for (let p = e; p; p = up(p)) if (p.getAttribute('data-hcb-cover') === tok) return true; return false; };
  const cover = e => { if (has(e)) return; if (tag) { e.setAttribute('data-hcb-cover', tok); n++; } else left++; };
  const roots = [document], every = []; const visit = r => { for (const e of r.querySelectorAll('*')) { every.push(e);
    if (e.shadowRoot) { roots.push(e.shadowRoot); visit(e.shadowRoot); } } }; visit(document);
  let row = ''; const cells = [];
  for (const e of every) {
    if (/^(INPUT|TEXTAREA|SELECT|IMG|PROGRESS|METER)$/.test(e.tagName)) { if (e.type === 'hidden' || !drawn(e)) continue;
      const list = e.tagName === 'SELECT' && (e.size > 1 || e.multiple) ? [...e.options] : [...(e.selectedOptions || [])];
      const t = e.tagName === 'SELECT' ? list.map(o => o.text) : e.tagName === 'IMG' ? [e.alt] :
        e.type === 'file' ? [...(e.files || [])].map(f => f.name) : [String(e.value == null ? '' : e.value), e.placeholder];
      if (t.some(x => hits(x || '').length)) cover(e);
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) && !/^(checkbox|radio|file|submit|button|image|reset)$/.test(e.type)) {
        const v = e.tagName === 'SELECT' ? t.join(' ') : t[0] || ''; cells.push([row.length, row.length + v.length, e]); row += v + ' ';
        if (v && dotted.has(e.name || e.id || '')) { cover(e); e.style.setProperty('-webkit-text-security', 'disc', 'important'); } }
      continue; }
    if (!rx.length) continue; const b = drawnBy(e, '::before'), a = drawnBy(e, '::after'); if (!b && !a) continue;
    const t = e.textContent || '', all = b + (t.length < 5000 ? t : ' ') + a, end = all.length - a.length;
    if (hits(all).some(([i, j]) => i < b.length || j > end) && drawn(e)) cover(e); }
  for (const [i, j] of hits(row)) for (const [x, y, e] of cells) if (x < j && y > i) cover(e);
  if (rx.length) for (const root of roots) {
    const at = [], w = document.createTreeWalker(root === document ? document.documentElement : root, NodeFilter.SHOW_TEXT);
    let text = ''; for (let x = w.nextNode(); x; x = w.nextNode()) { const p = x.parentElement;
      if (p && /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|TITLE|OPTION|TEXTAREA)$/i.test(p.tagName)) continue;
      at.push([text.length, x]); text += x.data; }
    const where = (i, end) => { let lo = 0, hi = at.length - 1; while (lo < hi) { const mid = (lo + hi + 1) >> 1;
      if (at[mid][0] < i + (end ? 0 : 1)) lo = mid; else hi = mid - 1; } return [at[lo][1], i - at[lo][0]]; };
    for (const [a, b] of hits(text)) { const r = document.createRange(), [x, i] = where(a, false), [y, j] = where(b, true);
      try { r.setStart(x, i); r.setEnd(y, j); } catch (_) { left++; continue; }
      const rects = [...r.getClientRects()].filter(q => q.width > 0 && q.height > 0); if (!rects.length) continue;
      let e = r.commonAncestorContainer; if (e.nodeType === 3) e = e.parentElement || root.host;
      else if (e.nodeType !== 1) e = root.host || document.documentElement;
      const holds = p => { const c = p.getBoundingClientRect(); return rects.every(q => q.left >= c.left - 1 && q.right <= c.right + 1 &&
        q.top >= c.top - 1 && q.bottom <= c.bottom + 1); };
      while (e && !holds(e)) e = up(e);
      if (e) cover(e); else left++; } }
  return {n, left}; }"""
UNCOVER_JS = """() => { const roots = [document]; for (let i = 0; i < roots.length; i++)
  for (const e of roots[i].querySelectorAll('*')) { if (e.shadowRoot) roots.push(e.shadowRoot);
    if (e.hasAttribute('data-hcb-cover')) e.removeAttribute('data-hcb-cover'); } }"""
TEXT_JS = "() => {" + _DRAWN + r""" const roots = [document]; const out = [(document.body && document.body.innerText) || ''];
  for (let i = 0; i < roots.length; i++) for (const e of roots[i].querySelectorAll('*')) {
    const t = drawnBy(e, '::before') + ' ' + drawnBy(e, '::after');
    if (t.length > 3) out.push(t);
    if (e.shadowRoot) { roots.push(e.shadowRoot); for (const c of e.shadowRoot.children) out.push(c.innerText || ''); } }
  return out.join('\n').slice(0, 4000000); }"""
BORN_JS = "() => performance.timeOrigin"
SEARCH_JS = """e => e.type === 'search' || /^(searchbox|combobox)$/.test(e.getAttribute('role') || '') ||
  !!(e.form && e.form.getAttribute('role') === 'search') || e.getAttribute('aria-expanded') === 'true'"""



def _norm(s: Any) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(s or ""))
    return re.sub(r"[\W_]+", " ", s).strip().casefold()


def says(field: dict, wanted: Any) -> bool:
    """The field says itself that it asks for one of the words: its label, name, id, autocomplete or nearest text."""
    texts = [_norm(field.get(k)) for k in ("label", "hint", "near", "name", "id", "autocomplete", "words")]
    for w in wanted or ():
        n = _norm(w)
        if not n:
            continue
        for t in texts:
            if f" {n} " in f" {t} " or (len(n.replace(" ", "")) >= 5 and n.replace(" ", "") in t.replace(" ", "")):
                return True
    return False


def takes(accept: str, name: str, mime: str) -> bool:
    """A file field's `accept` lets this file in (an empty one takes everything)."""
    rules = [x.strip().lower() for x in str(accept or "").split(",") if x.strip()]
    if not rules:
        return True
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    same = {".jpg": ".jpeg", ".jpe": ".jpeg", ".tif": ".tiff", "image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}
    ext, mime = same.get(ext, ext), same.get(str(mime or "").lower(), str(mime or "").lower())
    for r in rules:
        r = same.get(r, r)
        if r in ("*", "*/*", "*.*") or r == mime or r == ext or (ext and "." + r == ext):
            return True
        if r.endswith("/*") and mime.startswith(r[:-1]):
            return True
    return False


_COOKIES = re.compile(r"cookie|\btrack(?:ing|ers?)\b|\btraceurs?\b|\brastre\w+|\btracciament\w*|privatsph[äa]re-?einstellung|"
                      r"файл\w*\s+(?:кукі|куки)|\bкук[іи]\b", re.I)
_NEEDED = re.compile(
    r"\bnecessary\b|\bessentials?\b|\bneeded\b|\brequired\b|\breject|\brefus|\bdeclin|\bden(?:y|ied)\b|notwendig|erforderlich|"
    r"essenziell|ablehn|n[ée]cessaire|essentiel|necesari|esencial|rechaz|necessari|essenzial|rifiut|noodzakelijk|weiger|"
    r"necess[áa]ri|essenciai|rejeit|recus|niezb[ęe]dn|konieczn|odrzu|n[öo]dv[äa]ndig|avvisa|необх[іо]д|відхил|отклон", re.I)
_NOT = re.compile(
    r"\bwithout\b|\bdo(?:n.?t|\s+not)\b|\bonly\b|\bnur\b|\bohne\b|\bnicht\b|\bsans\b|\bpas\b|\bseulement|uniquement|\bsin\b|\bno\b|"
    r"\bs[oó]lo\b|\bsenza\b|\bnon\b|\balleen\b|\bzonder\b|\bniet\b|\bsem\b|\bn[ãa]o\b|\bapenas\b|\bsomente\b|\btylko\b|\bbez\b|\bnie\b|"
    r"\bendast\b|\butan\b|\binte\b|\bлише\b|\bне\b|\bтолько\b|\bбез\b", re.I)
_ACCEPTS = re.compile(
    r"\baccept|\bagree|\ballow|\benabl|\bconsent|akzept|zustimm|einwillig|einverstanden|erlaub|zulassen|d.accord|autoris|acept|permit|"
    r"accett|accons|aceit|concord|toestaan|toestemm|akkoord|accepteer|akcept|zgadzam|zg[óo]d|godk[äa]nn|samtyck|till[åa]t|прийн|принят|"
    r"прин[яи]м|дозвол|разреш|согла|згод", re.I)
_ALL = re.compile(rf"{_ACCEPTS.pattern}|\ball\b|\balle[sn]?\b|\btou(?:t|s|tes)\b|\btod[oa]s?\b|\btutt|wszystk|\balla\b|\bусі\b|\bвсі\b|\bвсе\b", re.I)
_SHUTS = re.compile(
    r"^\W*(?:[x×✕✖✗]|close|dismiss|hide|schlie(?:ß|ss)en|fermer|cerrar|chiudi|fechar|sluiten|zamknij|st[äa]ng|закрити|закрыть)"
    r"(?:\s+(?:this|the|dialog|window|banner|notice|popup|box))*\W*$", re.I)
_NOT_NOW = re.compile(
    r"^\W*(?:no,?\s+thanks?(?:\s+you)?|not\s+now|(?:maybe\s+)?later|nicht\s+jetzt|(?:vielleicht\s+)?sp[äa]ter|nein,?\s+danke|"
    r"plus\s+tard|non,?\s+merci|pas\s+maintenant|ahora\s+no|no,?\s+gracias|m[áa]s\s+tarde|no,?\s+grazie|non\s+ora|pi[ùu]\s+tardi|"
    r"agora\s+n[ãa]o|n[ãa]o,?\s+obrigad[oa]|mais\s+tarde|niet\s+nu|nee,?\s+bedankt|nie\s+teraz|nie,?\s+dzi[ęe]kuj[ęe]|"
    r"p[óo][źz]niej|inte\s+nu|nej,?\s+tack|не\s+зараз|не\s+сейчас)\W*$", re.I)
_SEEN = re.compile(r"^\W*(?:ok(?:ay)?|got\s+it|understood|i\s+understand|verstanden|alles\s+klar|compris|entendido|ho\s+capito|entendi|"
                   r"begrepen|rozumiem|jag\s+f[öo]rst[åa]r|зрозуміло|понятно)\W*$", re.I)
_MORE = re.compile(r"\b(?:creat|regist|sign|submit|send|pay|buy|order|publish|confirm|start|launch|join|subscrib)\w*|erstell|absenden|senden|"
                   r"bestell|kaufen|bezahl|registr|envoy|cr[ée]er|enviar|crear|invia|crea\b|criar|wy[śs]lij|utw[óo]rz|verstuur|skicka|"
                   r"надісл|створ|отправ|созда|\bterms\b|\bconditions\b|\bagreement\b|\bAGB\b|bedingungen", re.I)
_ON = re.compile(r"\b(?:continu|next|finish|proceed|done|weiter|suivant|siguiente|avanti|avan[çc]ar|dalej|volgende)\w*", re.I)
_EXTRA = re.compile(r"\boptional|marketing|analy|statisti|personali[sz]", re.I)


_AGREED = re.compile(
    r"\bagree|\baccept|\bconsent|\backnowledg|\bbound\b|\bapprov|akzept|zustimm|stimm\w*\b.*\bzu\b|einwillig|einverstanden|anerkenn|d.accord|consent|"
    r"acept|accett|aceit|concord|toestemm|akkoord|accepteer|akcept|zgadza|zg[óo]d|godk[äa]nn|samtyck|прийма|принима|соглас|погодж|згод", re.I)
_LEAVING = re.compile(
    r"\bclos(?:e|es|ing)\b|\bdismiss|\bcontinu|\bproceed|\bgo(?:ing)?\s+on\b|\bbrows(?:e|ing)\b|\bstay|\bremain|\busing\b|\byou\s+use\b|\bkeep|"
    r"\bthis\s+(?:button|message|window|notice|box)|schlie(?:ß|ss)|weiter|fortfahr|fortsetz|\bnutzen\b|\bferm|poursui|navigu(?:er|ant)|naveg|navigando|\bcerr|\bcierr|\bsegui|\bsigue|chiud|prosegu|"
    r"\bfech|\bsluit|doorga|verder|zamkn|zamyk|kontynu|korzystaj|\bst[äa]ng|forts[äa]tt|закр|продовж|продолж", re.I)
_CONTRACT = re.compile(r"\bterms\b|\bagreements?\b|\bconditions\b|\bcontracts?\b|\bAGB\b|bedingung|vertrag|\bconditions\b|contrat|condicion|t[ée]rminos|"
                       r"condizion|termini|condi[çc][õo]es|termos|voorwaarden|regulamin|umow|warunk|villkor|avtal|умов|услови|догов[оі]р", re.I)


def _agrees_by_leaving(text: str, label: str, others: list[str], cookie: bool) -> bool:
    """Whether closing this notice says yes to something (`text`: its words without its buttons')."""
    if cookie and not _CONTRACT.search(text):
        return False
    own = re.compile(rf"(?<!\w)(?:{re.escape(label)}{'|[x×✕✖✗]' if _SHUTS.search(label) else ''})(?!\w)", re.I) if label else None
    for s in re.split(r"(?<=[.!?;])\s+|\n", text):
        rest = s
        for o in sorted((o for o in others if len(o) > 1 and o.lower() != label.lower()), key=len, reverse=True):
            rest = re.sub(rf"([“”\"'‘«]?)(?<!\w){re.escape(o)}(?!\w)", lambda m: " " if m[1] or not m[0][:1].islower() else m[0], rest, flags=re.I)
        if _AGREED.search(own.sub(" ", rest) if own else rest) and (_LEAVING.search(rest) or own and own.search(rest) or rest == s and (
                _CONTRACT.search(s) or _SHUTS.search(label) and re.search(r"\byou\s+(?:\w+\s+)?(?:agree|accept|consent)", s, re.I))):
            return True
    return False


def closes(notice: dict | None) -> tuple[str, bool, str]:
    if not notice:
        return "", False, ""
    label, others = str(notice.get("label") or ""), [str(x) for x in notice.get("others") or []]
    text = str(notice.get("text") or "")
    whole = str(notice.get("said") or "") if "said" in notice else text
    for ln in sorted((str(x) for x in notice.get("links") or [] if len(str(x).split()) > 1), key=len, reverse=True):
        text = text.replace(ln, " ", 1)
    cookie = any(_COOKIES.search(x) for x in (text, label, *others))
    lies = bool(notice.get("over")) and not notice.get("fields") and len(re.findall(r"\w", text)) >= 3

    def fits(x: str, rest: list[str]) -> bool:
        if not x or not lies or _agrees_by_leaving(whole, x, rest, cookie):
            return False
        about, takes_all = bool(_COOKIES.search(x)), any(_ALL.search(o) and not _NEEDED.search(o) for o in rest)
        if notice.get("inline") and not (cookie and takes_all):
            return False
        if _SHUTS.search(x):
            return True
        if _NOT_NOW.search(x):
            return not any(_MORE.search(o) or _ON.search(o) for o in rest)
        if not cookie or _MORE.search(x):
            return False
        if _NEEDED.search(x) and (about or _ACCEPTS.search(x) or not _ON.search(x)) or \
                _NOT.search(x) and (about or _ACCEPTS.search(x)):
            return not _EXTRA.search(x) or bool(re.search(r"reject|refus|declin|without|ablehn|ohne", x, re.I))
        return not rest and bool(_SEEN.search(x)) and not _CONTRACT.search(whole)
    good = [o for i, o in enumerate(others) if fits(o, [label, *others[:i], *others[i + 1:]])]
    other = next((o for o in good if _NEEDED.search(o)), good[0] if good else "")
    away = fits(label, others)
    return "cookie" if cookie else "" if notice.get("bar") and not away else "box", away, other


ON_TOP_JS = r"""e => { e.scrollIntoView({block: 'center', inline: 'center'}); const r = e.getBoundingClientRect();
  const at = (x, y) => { let h = document.elementFromPoint(x, y); while (h && h.shadowRoot && h.shadowRoot.elementFromPoint(x, y) &&
    h.shadowRoot.elementFromPoint(x, y) !== h) h = h.shadowRoot.elementFromPoint(x, y); return h; };
  const h = at(r.left + r.width / 2, r.top + r.height / 2); if (!h) return null;
  for (let p = h; p; p = p.parentNode || p.host) if (p === e) return null;
  return e.contains(h) || h.contains(e) ? null : h; }"""


def clear_way(pg: Any, el: Any, most: int = 3) -> bool:
    for _ in range(most):
        over = el.evaluate_handle(ON_TOP_JS).as_element()
        if over is None:
            return True
        where = over.content_frame() or el.owner_frame() or pg
        for b in where.query_selector_all("button,[role=button],input[type=button],a:not([href]),a[href^='#']")[:80]:
            if b.is_visible() and closes(b.evaluate(NOTICE_JS))[1]:
                b.click(timeout=3000)
                pg.wait_for_timeout(300)
                break
        else:
            return False
    return el.evaluate_handle(ON_TOP_JS).as_element() is None


def legal(text: str, rules: Any = LEGAL) -> str:
    """What on the page only the member signs under ('' for nothing)."""
    for what, rx in rules:
        if re.search(rx, text or "", re.I):
            return str(what)
    return ""


def exists(errors: list[dict]) -> bool:
    for e in errors:
        text = str(e.get("message") or "")
        said = f"{e.get('field') or ''} {text}"
        ours = _OURS.search(_NAME_TAKEN.sub(" ", said))
        if _EXISTS.search(text) and (ours or _PHONE.search(said) or not _NAME_TAKEN.search(said)) or ours and _TAKEN.search(text):
            return True
    return False


def on_path(want: str, href: str) -> tuple[bool, str]:
    try:
        w, h = urllib.parse.urlsplit(want), urllib.parse.urlsplit(href)
        asked, has = (urllib.parse.parse_qs(x.query, keep_blank_values=True) for x in (w, h))
    except ValueError:
        return False, ""
    path = h.path or "/"
    shown = urllib.parse.urlencode({k: has[k] for k in asked if k in has}, doseq=True)
    return (path.rstrip("/") == w.path.rstrip("/") and all(has.get(k) == v for k, v in asked.items()),
            path + (f"?{shown}" if shown else ""))


def moved(e: BaseException) -> bool:
    """The page drew the element again (or went on) under the command: find it once more."""
    s = str(e)
    return any(x in s for x in ("not attached", "Execution context was destroyed", "Cannot find context",
                                "Frame was detached", "Element is not attached"))


def _short(e: BaseException) -> str:
    """Playwright's error without its call log — but for what covers the button."""
    s = str(e) or type(e).__name__
    m = re.search(r"^\s*-\s*(<.*intercepts pointer events.*)$", s, re.M)
    return re.sub(r"\s+", " ", m.group(1) if m else s.split("Call log:", 1)[0]).strip()[:200]



class Forms:
    """The form commands on browser.py's worker thread."""

    def __init__(self, w: Any):
        self.w = w
        self.typed: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
        self.sent: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
        self.posted: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
        self.kept: dict[tuple[str, str], dict] = {}

    def run(self, cmd: str, bid: str, pg: Any, a: dict) -> dict:
        if self.w.chrome_blank(bid, pg):
            raise refuse("blank")
        return getattr(self, cmd)(bid, pg, a)

    def _where(self, pg: Any, a: dict, href: str, key: str = "field_site") -> None:
        """The document at `href` is one of the site the caller named (never none), on the agreed path, encrypted."""
        from . import browser
        want = str(a.get("expect_host") or "").strip().lower()
        if not want:
            raise refuse("no_host")
        host = browser.host_of(href)
        if not browser.same_site(host, want):
            raise refuse("other_site", key, host=host or "a page without a site", want=want)
        if a.get("expect_path"):
            ok, path = on_path(str(a["expect_path"]), href)
            if not ok:
                raise refuse("field_path", want=a["expect_path"], path=path)
        if a.get("https_only") and not all(str(u or "").lower().startswith("https://") for u in (href, pg.url)):
            raise refuse("not_https")

    def _act(self, bid: str, pg: Any, cmd: str, el: Any, fr: Any = None) -> None:
        from . import browser
        self.w.provider_guard(bid, cmd)
        fr = fr or el.owner_frame()
        if fr is None or fr is pg.main_frame:
            return
        host = browser.host_of(fr.url)
        if browser.payment_host(host):
            raise refuse("processor", host=host)

    def _find(self, pg: Any, sel: str, fn: Any, state: str = "visible") -> Any:
        """`fn(element)` on the element `sel` names — found again when the page drew it anew meanwhile, with a little more time each time (a page still drawing itself)."""
        for n in range(FIND_TRIES):
            el = pg.wait_for_selector(sel, state=state, timeout=WAIT_MS)
            try:
                return fn(el)
            except (FormError, TimeoutError):
                raise
            except Exception as e:
                if n < FIND_TRIES - 1 and moved(e):
                    pg.wait_for_timeout(150 * n)
                    continue
                raise

    def value_guard(self, bid: str, pg: Any, a: dict, el: Any) -> None:
        """Before a value goes into `el` (`type`, `keys`, `select`): a protected one only on the named site, and whatever else the caller asks of the field — checked on the very element that takes it."""
        if a.get("vault_name") and not protected(a) and not any(a.get(k) for k in (
                "expect_path", "https_only", "field_words")):
            return
        if not checked(a):
            return
        f = el.evaluate(FIELD_JS)
        self._where(pg, a, f["href"])
        if a.get("field_words") and not says(f, a["field_words"]):
            raise self._mute(f)
        if f["tag"] == "select":
            return
        if not f["editable"] and (f["tag"] not in ("input", "textarea") or f["type"] in (
                "checkbox", "radio", "file", "submit", "button", "image", "reset", "hidden")):
            raise refuse("not_text", what=f["type"] or f["tag"])
        if protected(a) and f["max"] and len(str(a.get("text") or "")) > f["max"]:
            raise refuse("too_long", max=f["max"], data={"max": f["max"]})

    def _mute(self, f: dict) -> FormError:
        label = re.sub(r"\s+", " ", str(f.get("label") or f.get("near") or f.get("words") or f.get("name") or "")).strip()
        return refuse("field_words", label=label[:LABEL_MAX] or words("no_label"), data={"label": label[:LABEL_MAX]})

    def note(self, pg: Any, el: Any, book: str = "typed", dots: bool = False) -> None:
        fr = el.owner_frame() or pg.main_frame
        rec = self._rec(book, pg, {"docs": [], "names": set(), "dots": set()})
        top = pg.main_frame.evaluate(BORN_JS)
        for doc in {(top, top if fr is pg.main_frame else fr.evaluate(BORN_JS)), *([(top, top)] if book == "sent" else ())}:
            if doc not in rec["docs"]:
                rec["docs"].append(doc)
        del rec["docs"][:-60]
        name = el.evaluate("e => e.getAttribute('name') || e.id || ''")
        if name:
            rec["names"].add(name)
            if dots:
                rec["dots"].add(name)

    def _rec(self, book: str, pg: Any, new: dict | None = None) -> dict | None:
        """The page's record in `book` — also the one its tab had before the connection to the member's computer was lost; `new`: kept from now on when there is none."""
        rec, tid = getattr(self, book).get(pg), self.w.tids.get(pg)
        if rec is None:
            rec = (self.kept.get((book, tid)) if tid else None) or new
            if rec is not None:
                getattr(self, book)[pg] = rec
        if rec is not None:
            self.keep(pg)
        return rec

    def keep(self, pg: Any) -> None:
        """The page's records by its tab's target id too, once that is known (a tab on the member's computer: browser.py's `remember` reads it after a command)."""
        tid = self.w.tids.get(pg)
        for book in ("typed", "sent", "posted") if tid else ():
            rec = getattr(self, book).get(pg)
            if rec is not None and self.kept.get((book, tid)) is not rec:
                self.kept[book, tid] = rec
        while len(self.kept) > KEPT_MAX:
            self.kept.pop(next(iter(self.kept)))

    @staticmethod
    def _born(fr: Any) -> float | None:
        """When the document a frame shows was made: what tells one document from the next (None: it cannot be read)."""
        for _ in range(2):
            try:
                return fr.evaluate(BORN_JS)
            except Exception:
                continue
        return None

    def _shown(self, pg: Any, rec: dict | None) -> bool:
        """One of the noted documents is on the page — still, or again (a step back may bring a page back as it was left); a page or a frame that cannot be read may show it: the guard holds."""
        if not rec or not rec["docs"]:
            return False
        top = self._born(pg.main_frame)
        if top is None:
            return True
        want = {doc for was, doc in rec["docs"] if was == top}
        if not want or top in want:
            return bool(want)
        for fr in list(pg.frames):
            if fr is not pg.main_frame and ((born := self._born(fr)) in want or born is None and not fr.is_detached()):
                return True
        return False

    def holds_value(self, pg: Any) -> bool:
        """A protected value is on the page: a document it was typed in is still there — or a field that took one has something in it again (a step back, the site sending the form back)."""
        rec = self._rec("typed", pg)
        if not rec:
            return False
        if self._shown(pg, rec):
            return True
        for fr in list(pg.frames) if rec["names"] else ():
            try:
                if fr.evaluate(REFILLED_JS, sorted(rec["names"])):
                    return True
            except Exception:
                if fr is pg.main_frame:
                    return True
        return False

    def dotted(self, pg: Any) -> bool:
        """A field that took a sensitive value holds something: no picture shows it (`shoot`), masks or not."""
        names = sorted((self._rec("typed", pg) or {}).get("dots") or ())
        for fr in list(pg.frames) if names else ():
            try:
                if fr.evaluate(REFILLED_JS, names):
                    return True
            except Exception:
                if fr is pg.main_frame:
                    return True
        return False

    def shot_guard(self, pg: Any) -> None:
        """No picture of a page a private file was uploaded on (it may show the document) until it moved on."""
        if self._shown(pg, self._rec("sent", pg)):
            raise refuse("shot_file")

    def reload_guard(self, pg: Any) -> None:
        """A robot never loads the page again that a form's POST answered with: the browser would send the form again (`submit` notes it) — a second account, a second order."""
        if self._shown(pg, self._rec("posted", pg)):
            raise refuse("sent_again")

    FREE = ("radio", "select", "text", "label", "link", "choice")

    def _rule(self, pg: Any, kinds: list[dict], a: dict, el: Any) -> None:
        if any(k["kind"] == "tick" for k in kinds):
            raise refuse("use_accept")
        bad = [k["kind"] for k in kinds if k["kind"] not in self.FREE]
        sends = any(k.get("sends") for k in kinds)
        front, away, other = self._front(pg, el) if set(bad) & {"button", "other"} and "file" not in bad else ("", False, "")
        if not away:
            if bad and self.holds_value(pg):
                if front == "cookie":
                    raise refuse("cookie_only", other=words("cookie_other", label=other[:60]) if other else "")
                raise refuse("use_upload" if bad[0] == "file" else "notice_close" if front else "use_submit")
            if sends:
                raise refuse("use_submit", "sends_form")
        if "button" in bad and (what := self._legal(pg)):
            raise refuse("legal", what=what)
        if a.get("judge") and el is not None and kinds[0]["kind"] not in ("text", "select", "file"):
            self._judged(a, el, away)

    @staticmethod
    def _judged(a: dict, el: Any, away: bool = False) -> None:
        """The caller's own look at the very element that is pressed."""
        if why := a["judge"]({**el.evaluate_handle("(e, max) => [e, max]", ACCEPT_MAX).evaluate(ACCEPT_JS), "away": away}):
            raise FormError(why, "judge")

    def _front(self, pg: Any, el: Any) -> tuple[str, bool, str]:
        """`closes` of the notice the element is a button of."""
        got = el.evaluate(NOTICE_JS) if el is not None else None
        if got and got["framed"] and (rec := self._rec("typed", pg)):
            fr = el.owner_frame()
            if fr is None or (born := self._born(fr)) is None or born in {doc for _top, doc in rec["docs"]}:
                got["over"] = False
        return closes(got)

    @staticmethod
    def _legal(pg: Any) -> str:
        """What in any document of the page only the member signs under (`legal`)."""
        for fr in list(pg.frames):
            try:
                what = legal(fr.evaluate(TEXT_JS))
            except Exception:
                if fr is pg.main_frame:
                    raise
                continue
            if what:
                return what
        return ""

    def rule_click(self, pg: Any, a: dict, el: Any) -> None:
        if a.get("rules") != "signup" and not a.get("judge"):
            return
        try:
            el.scroll_into_view_if_needed(timeout=CLICK_MS)
        except Exception as e:
            if moved(e):
                raise
        if a.get("rules") == "signup":
            self._rule(pg, el.evaluate(KIND_JS), a, el)
        else:
            self._judged(a, el)

    def rule_point(self, pg: Any, a: dict, x: float, y: float) -> None:
        if a.get("rules") != "signup":
            return
        fr, el = pg.main_frame, None
        for _ in range(8):
            el = fr.evaluate_handle(POINT_JS, [x, y]).as_element()
            inner = el.content_frame() if el is not None and el.evaluate("e => e.tagName") in ("IFRAME", "FRAME") else None
            if inner is None:
                break
            left, top = el.evaluate(INNER_JS)
            fr, x, y = inner, x - left, y - top
        kind = el.evaluate(KIND_JS)[:1] if el is not None else [{"kind": "other", "tag": "", "type": ""}]
        self._rule(pg, kind, a, el)

    def rule_key(self, pg: Any, a: dict, key: str, text: str = "") -> None:
        if a.get("rules") != "signup":
            return
        base = key if key in (" ", "+") else str(key or "").rsplit("+", 1)[-1]
        enter = base in ("Enter", "NumpadEnter", "\n", "\r") or "\n" in text or "\r" in text
        space = base in (" ", "Space") or " " in text
        if not (enter or space):
            return
        el = self.w.focused_element(pg)
        el = el.evaluate_handle(DEEP_FOCUS_JS).as_element() if el is not None else None
        k = el.evaluate("e => {" + _LIB + " return kindOf(e); }") if el is not None else {"kind": "other", "tag": "BODY"}
        if k["kind"] == "tick" and (space or enter):
            raise refuse("use_accept")
        if enter:
            free = k["tag"] in ("TEXTAREA", "EDITABLE") or k["kind"] == "link" or (
                k["kind"] in ("choice", "radio") and k["tag"] not in ("INPUT", "SELECT"))
        else:
            free = k["kind"] in self.FREE or k["tag"] in ("BODY", "HTML")
        if not free and self.holds_value(pg) and not self._front(pg, el if k["kind"] in ("button", "other") else None)[1]:
            raise refuse("use_submit")
        if el is None or enter and k["tag"] in ("TEXTAREA", "EDITABLE"):
            return
        if enter and k["tag"] in ("INPUT", "SELECT") and k["kind"] in ("text", "select", "radio") and el.evaluate(SEARCH_JS) is False:
            raise refuse("use_submit", "sends_form")
        if k["kind"] in ("button", "link", "radio", "choice"):
            self._rule(pg, el.evaluate(KIND_JS)[:1], a, el)

    def _way(self, pg: Any, fr: Any) -> str:
        """What stands before a selector of an embedded frame's document, so that the page's own commands find it."""
        steps = []
        while fr is not None and fr is not pg.main_frame:
            steps.insert(0, f"{fr.frame_element().evaluate(SELECTOR_JS)} >> internal:control=enter-frame >> ")
            fr = fr.parent_frame
        return "".join(steps)

    def form_probe(self, bid: str, pg: Any, a: dict) -> dict:
        """What the site's page asks for: every document of the site in this page, read once each."""
        from . import browser
        want = str(a.get("expect_host") or "").strip().lower()
        if not want:
            raise refuse("no_host")
        docs = [f for f in list(pg.frames) if browser.same_site(browser.host_of(f.url), want)]
        if not docs:
            raise refuse("other_site", host=browser.host_of(pg.url) or "a page without a site", want=want)
        hide = hide_of(a)
        out: dict[str, Any] = {"url": pg.url, "title": self.w.title_of(pg, bid), "heads": [], "fields": [], "buttons": [],
                               "files": [], "errors": [], "embedded": [], "captcha": False, "captcha_done": False}
        read, unread, frames = 0, 0, []
        for fr in docs:
            got = None
            for n in range(3 if fr is pg.main_frame else 2):
                try:
                    got, way = fr.evaluate(PROBE_JS, [FIELDS_MAX, OPTIONS_MAX]), self._way(pg, fr)
                    break
                except Exception:
                    got = None
                    if fr.is_detached():
                        break
                    pg.wait_for_timeout(400)
            if got is None:
                unread += 0 if fr.is_detached() else 1
                continue
            read += 1
            for row in (*got["fields"], *got["buttons"], *got["files"]):
                for r in (row, *[o for o in row.get("options") or [] if isinstance(o, dict)]):
                    for k in ("selector", "opener", "form"):
                        if r.get(k):
                            r[k] = way + r[k]
            for k in ("heads", "fields", "buttons", "files", "errors"):
                out[k] += got[k]
            out["captcha"] = out["captcha"] or got["captcha"]
            out["captcha_done"] = out["captcha_done"] or got["captcha_done"]
            if got.get("more"):
                out["more_fields"] = out.get("more_fields", 0) + got["more"]
            frames += got["frames"]
        if not read:
            raise FormError(words("loading"), "loading")
        if unread:
            out["unread"] = unread
        hosts = [browser.host_of(u) for u in frames]
        out["embedded"] = [h for h in dict.fromkeys(hosts) if h and not browser.same_site(h, want)][:5]
        return self._cut(out, hide)

    def _cut(self, v: Any, hide: Hide, key: str = "") -> Any:
        """The site's words masked, then cut (never the other way round); selectors and addresses whole."""
        if isinstance(v, dict):
            return {k: self._cut(x, hide, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self._cut(x, hide, key) for x in v]
        if isinstance(v, str) and key not in ("selector", "opener", "form", "url"):
            return hide.cut(v, LABEL_MAX, RAW_MAX)
        return hide.selector(v) if isinstance(v, str) and key != "url" else hide.deep(v)

    def accept_probe(self, bid: str, pg: Any, a: dict) -> dict:
        """The words beside a box, switch or button that agrees to something, whole (`cut` when longer than ACCEPT_MAX), and the links in them — for the caller to decide on."""
        return self._find(pg, a["selector"], lambda el: self._accept(bid, pg, a, el)[1], state="attached")

    def _accept(self, bid: str, pg: Any, a: dict, el: Any) -> tuple[Any, dict]:
        el = el.evaluate_handle(BOX_JS).as_element() or el
        got = el.evaluate_handle("(e, max) => [e, max]", ACCEPT_MAX).evaluate(ACCEPT_JS)
        href = got.pop("href")
        self._where(pg, a, href, "other_site")
        return el, {**got, "url": href, "page": pg.url, "title": self.w.title_of(pg, bid)}

    def read_value(self, bid: str, pg: Any, a: dict) -> dict:
        """One element's value or text, for the app (a key the site shows once) — agent_api never hands it to a robot."""
        def read(el: Any) -> dict:
            href = el.evaluate("e => String(e.ownerDocument.location.href)")
            self._where(pg, a, href, "other_site")
            got = el.evaluate(READ_JS)
            if got["type"] == "password" and self.w.on_member(bid):
                raise refuse("read_member")
            v = got["v"].strip()
            if not v:
                raise refuse("read_empty")
            if len(v) > VALUE_MAX:
                raise refuse("read_long", n=len(v))
            return {"value": v, "url": href}
        return self._find(pg, a["selector"], read)

    def select(self, bid: str, pg: Any, a: dict) -> dict:
        """The first of `values` (one choice in its spellings) that the list has, each by its value, then by its label."""
        values = [str(v) for v in (a.get("values") or []) if str(v or "").strip()]
        if not values:
            raise refuse("no_values")
        secret = protected(a)

        def pick(el: Any) -> tuple[Any, dict]:
            el = self.w.control_of(el)
            f = el.evaluate(FIELD_JS)
            if f["tag"] != "select":
                raise refuse("not_select", what=f"<{f['tag']}>")
            if not f["shown"] and not el.is_visible():
                raise refuse("select_hidden")
            self._act(bid, pg, "select", el)
            self.value_guard(bid, pg, a, el)
            self.w.no_card(el)
            if f["disabled"]:
                raise refuse("select_off")
            got = el.evaluate(PICK_JS, values)
            if got["i"] < 0:
                opts = [str(o)[:60] for o in got["options"]]
                if not opts:
                    raise refuse("no_choices")
                raise refuse("no_option", options=", ".join(opts[:25]), data={"options": opts[:300]},
                             more=words("options_more", n=len(opts)) if len(opts) > 25 else "")
            if secret:
                self.note(pg, el, dots=bool(a.get("vault_field")))
            self.w.settled(pg, lambda: el.select_option(index=got["i"], timeout=WAIT_MS), bid)
            return got

        got = self._find(pg, a["selector"], pick, state="attached")
        return {"ok": True, **({} if secret else {"selected": re.sub(r"\s+", " ", str(got["label"])).strip()[:LABEL_MAX]}),
                "url": pg.url, "title": self.w.title_of(pg, bid)}

    def upload(self, bid: str, pg: Any, a: dict) -> dict:
        from . import browser
        member, look, private = self.w.on_member(bid), bool(a.get("look")), a.get("private", True)
        if member and private:
            raise refuse("upload_member")
        files = [{"name": os.path.basename(str(f.get("name") or "file")) or "file", "buffer": bytes(f.get("buffer") or b""),
                  "mimeType": str(f.get("mimeType") or "application/octet-stream"), "ref": str(f.get("ref") or ""),
                  "size": f.get("size")} for f in a.get("files") or []]
        if not files:
            raise refuse("no_files")
        if not look and any(bool(f["ref"]) != member for f in files):
            raise browser.Temporary(words("upload_moved"))
        for f in files:
            f["size"] = len(f["buffer"]) if f["buffer"] or not (look or f["ref"]) else f["size"]
            if f["size"] == 0:
                raise refuse("empty_file", name=f["name"])
        size = sum(f["size"] or 0 for f in files)
        if size > UPLOAD_MAX:
            raise refuse("too_big", mb=f"{size / 1048576:.0f}", max=UPLOAD_MAX // 1048576)
        site: list[str] = []

        def ready(el: Any, by: dict | None = None, f: dict | None = None, fr: Any = None) -> None:
            """The field itself: on the site, a file field that takes these files, and one that says what it asks for (or its button does)."""
            f = f or el.evaluate(FIELD_JS)
            if f["tag"] != "input" or f["type"] != "file":
                raise refuse("not_file", what=f"<{f['tag']}>" if f["tag"] != "input" else f"a field of type {f['type']}")
            self._act(bid, pg, "upload", el, fr)
            self._where(pg, a, f["href"])
            if el is not None:
                self.w.no_card(el)
            elif why := browser.card_field(f):
                raise ValueError(browser.CARD_REFUSAL.format(why=why))
            if a.get("field_words") and not says(f, a["field_words"]) and not (by and says(by, a["field_words"])):
                raise self._mute(f if f["label"] or f["near"] or not by else by)
            if len(files) > 1 and not f["multiple"]:
                raise refuse("one_file")
            for x in files:
                if not takes(f["accept"], x["name"], x["mimeType"]):
                    raise refuse("file_type", accept=f["accept"][:LABEL_MAX], name=x["name"], mime=x["mimeType"],
                                 data={"accept": f["accept"][:200]})
            site[:] = [self._site_of(pg, f["href"])]
            if look:
                return
            if private:
                self.note(pg, el)
                self.note(pg, el, "sent")
            elif (rec := self._rec("typed", pg)):
                rec["names"].discard(f["name"] or f["id"])

        told: list[int] = []
        sent = [{k: f[k] for k in ("name", "mimeType", "buffer")} for f in files]
        refs = [f["ref"] for f in files]

        def put(el: Any) -> None:
            el = self.w.control_of(el)
            ready(el)
            if look:
                return
            if member:
                with self._member_field(pg, el) as (sess, oid):
                    self.w.settled(pg, lambda: sess.send("DOM.setFileInputFiles", {"files": refs, "objectId": oid}), bid)
                return
            self.w.settled(pg, lambda: el.set_input_files(sent, timeout=30000), bid)

        def press(el: Any) -> None:
            """The button first (one that sends the form opens no file window), then the field its window is for."""
            by = el.evaluate(FIELD_JS)
            self._act(bid, pg, "upload", el)
            self._where(pg, a, by["href"])
            if by["submits"]:
                raise refuse("chooser_submits")
            if a.get("before") and told:
                raise refuse("no_chooser")
            if not el.evaluate(TIED_JS) and self.holds_value(pg):
                if not callable(a.get("before")):
                    raise refuse("not_opener")
                if not look:
                    told.append(1)
                    a["before"]()
            if look:
                site[:] = [self._site_of(pg, by["href"])]
                return
            if member:
                return self._member_window(bid, pg, el, refs, lambda e, f, fr: ready(e, by, f, fr))
            try:
                with pg.expect_file_chooser(timeout=CHOOSER_MS) as got:
                    el.click(timeout=CLICK_MS)
                chooser = got.value
            except Exception as e:
                if moved(e):
                    raise
                raise refuse("no_chooser") from None
            ready(chooser.element, by)
            self.w.settled(pg, lambda: chooser.set_files(sent, timeout=30000), bid)

        if a.get("via"):
            self._find(pg, a["via"], press)
        else:
            self._find(pg, a["selector"], put, state="attached")
        if look:
            return {"ok": True, "site": site[0]}
        return {"ok": True, "files": len(files), "url": pg.url, "title": self.w.title_of(pg, bid)}

    @staticmethod
    def _site_of(pg: Any, href: str) -> str:
        """The site a document is of, as Browser Link names sites; the page's own for a frame without an address."""
        from . import browser_link
        return browser_link._site_name(href) or browser_link._site_name(pg.url)

    @staticmethod
    @contextlib.contextmanager
    def _session(pg: Any, fr: Any) -> Any:
        """A CDP session of the app's own that holds frame `fr`: the frame's, when Chrome runs it apart from the page, else that of the nearest one around it."""
        sess = None
        while sess is None and fr is not None and fr is not pg.main_frame:
            try:
                sess = pg.context.new_cdp_session(fr)
            except Exception as e:
                if "separate CDP session" not in str(e):
                    raise
                fr = fr.parent_frame
        sess = sess or pg.context.new_cdp_session(pg)
        try:
            yield sess
        finally:
            with contextlib.suppress(Exception):
                sess.detach()

    @contextlib.contextmanager
    def _member_field(self, pg: Any, el: Any) -> Any:
        mark = secrets.token_hex(8)
        el.evaluate(MARK_JS, mark)
        try:
            with self._session(pg, el.owner_frame()) as sess:
                todo, oid = [sess.send("Page.getFrameTree")["frameTree"]], ""
                while todo and not oid:
                    t = todo.pop(0)
                    todo += t.get("childFrames") or []
                    try:
                        world = sess.send("Page.createIsolatedWorld", {"frameId": t["frame"]["id"], "worldName": "hcb-files"})
                        got = sess.send("Runtime.evaluate", {"expression": MARKED_JS % mark,
                                                             "contextId": world["executionContextId"]})
                    except Exception as e:
                        if "Browser Link" in str(e) and not t["frame"].get("parentId"):
                            raise
                        continue
                    oid = str((got.get("result") or {}).get("objectId") or "")
                if not oid:
                    raise RuntimeError("Element is not attached")
                yield sess, oid
        finally:
            with contextlib.suppress(Exception):
                el.evaluate(MARK_JS, "")

    def _member_window(self, bid: str, pg: Any, el: Any, refs: list[str], ready: Any) -> None:
        from . import browser_link
        fr = el.owner_frame() or pg.main_frame
        with self._session(pg, fr) as sess:
            was = sess.send("BrowserLink.fileChooser").get("backendNodeId")
            since = time.time()
            try:
                el.click(timeout=CLICK_MS)
            except Exception as e:
                if moved(e) or "Browser Link" in str(e):
                    raise
                raise refuse("no_chooser") from None
            end, node = time.time() + CHOOSER_MS / 1000, 0
            while not node:
                got = sess.send("BrowserLink.fileChooser").get("backendNodeId") or 0
                if got and (got != was or browser_link.chooser_since(bid, since)):
                    node = got
                elif time.time() > end:
                    raise refuse("no_chooser")
                else:
                    pg.wait_for_timeout(100)
            browser_link.chooser_used(bid)
            oid, mark = sess.send("DOM.resolveNode", {"backendNodeId": node})["object"]["objectId"], secrets.token_hex(8)

            def ask(js: str, *args: Any) -> Any:
                return sess.send("Runtime.callFunctionOn", {
                    "objectId": oid, "functionDeclaration": f"function(...a) {{ return ({js})(this, ...a); }}",
                    "arguments": [{"value": v} for v in args], "returnByValue": True})["result"].get("value")
            ask(MARK_JS, mark)
            try:
                field = next((x for f in (fr, *pg.frames) if (x := self._marked(f, mark))), None)
                ready(field, None if field else ask(FIELD_JS), None if field else fr)
                self.w.settled(pg, lambda: sess.send("DOM.setFileInputFiles", {"files": refs, "backendNodeId": node}), bid)
            finally:
                with contextlib.suppress(Exception):
                    ask(MARK_JS, "")

    @staticmethod
    def _marked(fr: Any, mark: str) -> Any:
        try:
            return fr.query_selector(f'[{MARK}="{mark}"]')
        except Exception:
            return None

    def check(self, bid: str, pg: Any, a: dict) -> dict:
        """Ticks (`on` False: unticks) a box, switch or choice, or presses a button that agrees — only with the words of it and beside it as they were read (`expect_label`, `expect_around`)."""
        on = bool(a.get("on", True))

        def tick(el: Any) -> dict:
            el, got = self._accept(bid, pg, a, el)
            self._act(bid, pg, "check", el)
            self._same_words(a, got)
            box = got["checked"] is not None
            if not box and got["kind"] != "button":
                raise refuse("not_box")
            said = {"ok": True, "kind": got["kind"], "label": got["label"]}
            if box and got["checked"] == on:
                return {**said, "changed": False, "checked": on}
            if not box:
                if got["submits"] or self.holds_value(pg):
                    raise refuse("use_submit")
                self.w.settled(pg, lambda: el.click(timeout=WAIT_MS), bid)
                return {**said, "changed": True, "checked": None}
            now = self._press_box(bid, pg, el, on)
            if now is not None and now != on:
                raise refuse("not_ticked")
            return {**said, "changed": True, "checked": now}

        return {**self._find(pg, a["selector"], tick, state="attached"), "url": pg.url,
                "title": self.w.title_of(pg, bid)}

    @staticmethod
    def _same_words(a: dict, got: dict) -> None:
        """The words of a box or button, and those beside it, are still the ones its caller read (`accept_probe`)."""
        for k in ("label", "around"):
            if a.get(f"expect_{k}") is not None and _norm(got[k]) != _norm(a[f"expect_{k}"]):
                raise refuse("label_changed")

    def _press_box(self, bid: str, pg: Any, el: Any, on: bool) -> bool | None:
        """The box pressed as a person does — and one the site hides behind a drawing of its own by the page's click() — and how it stands then (None: the page went on)."""
        def state() -> bool | None:
            try:
                return bool(el.evaluate("e => e.tagName === 'INPUT' ? e.checked : e.getAttribute('aria-checked') === 'true'"))
            except Exception:
                return None
        try:
            self.w.settled(pg, lambda: el.set_checked(on, timeout=TICK_MS), bid)
        except Exception as e:
            for _ in range(4):
                now = state()
                if now == on or now is None and moved(e):
                    return now
                pg.wait_for_timeout(200)
            self.w.settled(pg, lambda: el.evaluate("e => e.click()"), bid)
        for _ in range(4):
            if state() in (on, None):
                break
            pg.wait_for_timeout(200)
        return state()

    def submit(self, bid: str, pg: Any, a: dict) -> dict:
        """Presses the button that sends the form, in two steps: it is found, checked and tried without a press; then `before()` runs — the caller notes that the form goes out — and the button is pressed, once."""
        tok = f"hcb{time.time_ns()}"
        el, snap, clicks = self._find(pg, a["selector"], lambda e: self._ready(bid, pg, a, e, tok))
        self.w.soon(bid)
        if callable(a.get("before")):
            a["before"]()
        want = str(a.get("expect_host") or "").strip().lower()
        net: dict[str, Any] = {"out": [], "at": time.time()}

        def asked(req: Any) -> None:
            method = ""
            try:
                method = str(req.method or "GET").upper()
                nav = req.is_navigation_request() and req.frame is pg.main_frame
            except Exception:
                nav = False
            if nav:
                net.update(method=method, status=None)
            if nav or method not in _SAFE and req.resource_type != "ping" and not self._counter(req.url, want):
                net["out"].append([req, time.time(), None, 0.0])

        def ended(req: Any, status: int) -> None:
            for x in net["out"]:
                if x[0] == req:
                    x[2:] = [status, time.time()]

        def answered(resp: Any) -> None:
            try:
                ended(resp.request, resp.status)
                if resp.request.is_navigation_request() and resp.frame is pg.main_frame:
                    net["status"] = resp.status
            except Exception:
                pass

        def failed(req: Any) -> None:
            ended(req, 0)

        listeners = (("request", asked), ("response", answered), ("requestfailed", failed))
        for name, fn in listeners:
            pg.on(name, fn)
        try:
            return self._press(bid, pg, a, tok, (el, snap, clicks), net)
        finally:
            for name, fn in listeners:
                pg.remove_listener(name, fn)

    @staticmethod
    def _counter(url: str, want: str) -> bool:
        """A request that counts or watches the visit at another company: not the form."""
        from . import browser
        return bool(_COUNTERS.search(url.split("?", 1)[0])) and not browser.same_site(browser.host_of(url), want)

    def _press(self, bid: str, pg: Any, a: dict, tok: str, found: tuple, net: dict) -> dict:
        """`submit`'s second step: the press, and what the page did."""
        el, snap, clicks = found
        for n in range(3):
            try:
                self.w.settled(pg, lambda: el.click(timeout=CLICK_MS), bid)
                break
            except Exception as e:
                why = e
                try:
                    if clicks.evaluate("k => k.n"):
                        break
                except Exception:
                    break
            try:
                if n == 2 or not moved(why):
                    raise why
                el, snap, clicks = self._find(pg, a["selector"], lambda e: self._ready(bid, pg, a, e, tok))
            except Exception as e:
                raise refuse("not_clicked", why=_short(e)) from None
        got = self._compare(bid, pg, a, tok, snap, net)
        if got["outcome"] == "sent" and (rec := self._rec("typed", pg)):
            rec["docs"] = []
        if net.get("method") and not pg.is_closed() and (top := self._born(pg.main_frame)) is not None:
            rec = self._rec("posted", pg, {"docs": []})
            if net["method"] != "GET":
                rec["docs"] = [*rec["docs"], (top, top)][-60:]
            rec["answer"], rec["stood"] = top, snap["stood"]
        if got["outcome"] == "sent" and ((net.get("status") or 0) >= 400 or str(got["url"]).startswith("chrome-error:")):
            got["outcome"] = "unclear"
        return got

    def _ready(self, bid: str, pg: Any, a: dict, el: Any, tok: str) -> tuple[Any, dict, Any]:
        """`submit`'s first step: a visible button of the site that can be pressed, on a page without words only the member signs under."""
        kinds = el.evaluate(KIND_JS)
        if any(k["kind"] == "tick" for k in kinds):
            raise refuse("use_accept")
        if kinds[0]["kind"] not in ("button", "link", "other"):
            raise refuse("not_button", what=words(f"kind_{kinds[0]['kind']}"))
        try:
            el.click(trial=True, timeout=WAIT_MS)
        except Exception as e:
            if moved(e):
                raise
            why = _short(e)
            if not el.is_enabled():
                raise refuse("disabled") from None
            raise refuse("covered" if "intercepts" in why else "cannot_press", what=why.split(" intercepts")[0],
                         why=why) from None
        self._act(bid, pg, "submit", el)
        if self._front(pg, el)[1]:
            raise refuse("not_the_form")
        got = el.evaluate_handle("(e, max) => [e, max]", ACCEPT_MAX).evaluate(ACCEPT_JS)
        self._where(pg, a, got["href"], "other_site")
        self._same_words(a, got)
        rules, own, took = LEGAL if a.get("refuse") is None else [(w, re.escape(str(w))) for w in a["refuse"]], el.owner_frame(), 0
        for fr in list(pg.frames):
            try:
                text = fr.evaluate(TEXT_JS)
                if fr is not own:
                    fr.evaluate(BESIDE_JS, tok)
            except Exception:
                if fr is pg.main_frame:
                    raise
                continue
            took += len(_TOOK.findall(text))
            what = legal(text, rules)
            if what:
                raise refuse("legal", what=what)
        snap = {**el.evaluate(FORM_JS, tok), "took": took}
        rec = self._rec("posted", pg)
        if rec and rec.get("answer") == self._born(pg.main_frame):
            snap["stood"] = rec["stood"]
        return el, snap, el.evaluate_handle(CLICKS_JS)

    def _refused(self, pg: Any, fresh: list[dict], snap: dict, net: dict) -> list[dict]:
        """Those of the page's new errors that prove that the site did not take the form (`submit`)."""
        out = net["out"]
        ok, no = ([x for x in out if x[2] and lo <= x[2] < hi] for lo, hi in ((100, 400), (400, 500)))
        if len(ok) + len(no) < len(out) or any(n[1] > y[3] for n in no for y in ok):
            return []
        none = len(no) == len(out)
        hits = [e for e in fresh if not (out and _NEXT.search(e["message"]) and not _FAULT.search(e["message"])) and (
            e["how"] in ("said", "hard") or e["how"] == "mark" and (none or e["new"]) or e["how"] == "soft" and none)]
        return [] if hits and out and self._took(pg) > snap["took"] else hits

    @staticmethod
    def _took(pg: Any) -> int:
        """How often the page says that it took something (`_TOOK`)."""
        n = 0
        for fr in list(pg.frames):
            try:
                n += len(_TOOK.findall(fr.evaluate(TEXT_JS)))
            except Exception:
                continue
        return n

    def _compare(self, bid: str, pg: Any, a: dict, tok: str, snap: dict, net: dict) -> dict:
        from . import browser
        want = str(a.get("expect_host") or "").lower()
        t0, gone, held = time.time(), 0, 0
        last: dict[str, Any] = {}
        outcome = "unclear"
        while True:
            if pg.is_closed() or self.w.pages.get(bid) is not pg:
                other = self.w.pages.get(bid) or pg
                outcome = "unclear" if other.is_closed() else "sent"
                break
            seen, there = [], []
            for fr in list(pg.frames):
                try:
                    if fr is pg.main_frame or browser.same_site(browser.host_of(fr.url), want):
                        got = fr.evaluate(AFTER_JS, [tok, snap["sig"], snap["button"], snap["loose"], snap["stood"]])
                        seen.append(got)
                        if got["there"]:
                            there.append(got)
                except Exception:
                    continue
            spent = time.time() - t0
            waits = net.get("status") is None and any(x[2] is None and x[1] - net["at"] < SUBMIT_SENT_S for x in net["out"])
            if seen:
                last = {"captcha": any(g["captcha"] for g in seen),
                        "errors": [e for g in there for k in ("fresh", "old") for e in g[k] if e["how"] != "native"]}
                back = [e for g in there for e in g["held"]] if not net["out"] else []
                held = held + 1 if back and self._took(pg) <= snap["took"] else 0
                no = [] if waits or not there else self._refused(
                    pg, [{**e, "new": not g["same"]} for g in there for e in g["fresh"]], snap, net)
                if no or held > 1:
                    last["errors"] = no or back
                    outcome = "rejected"
                    break
                gone = 0 if there or waits else gone + 1
                if gone >= 3:
                    outcome = "sent"
                    break
            if spent > SUBMIT_BUSY_S or (spent > SUBMIT_WAIT_S and not waits and not (there and any(g["busy"] for g in there))):
                outcome = "unclear" if there or not seen else "sent"
                break
            pg.wait_for_timeout(350)
        errors = [{"field": e.get("field") or "", "message": e.get("message") or ""} for e in last.get("errors") or []]
        now = self.w.pages.get(bid) or pg
        shut = now.is_closed()
        hide = hide_of(a)
        return {"outcome": outcome, "exists": exists(errors), "errors": self._cut(errors[:8], hide),
                "captcha": bool(last.get("captcha")), "url": "" if shut else now.url,
                "title": "" if shut else self.w.title_of(now, bid)}

    def shoot(self, pg: Any, hide: Hide, shots: list[dict]) -> list[bytes]:
        """The pictures of `shots` (Playwright's screenshot arguments; one without a `path` is only answered) with every protected string and every field that took a sensitive value covered."""
        names = sorted((self._rec("typed", pg) or {}).get("dots") or ())
        try:
            for n in range(COVER_TRIES):
                tok = f"hcb{time.time_ns()}"
                try:
                    masks, sure = self._cover(pg, hide, tok, True, names)
                    if sure:
                        out = [pg.screenshot(**s, mask=masks, mask_color="#111111") for s in shots]
                        if self._cover(pg, hide, tok, False, names)[1]:
                            return out
                except Exception as e:
                    if n == COVER_TRIES - 1 or not moved(e):
                        raise
                pg.wait_for_timeout(300)
            raise refuse("shot_value")
        except Exception:
            for s in shots:
                try:
                    os.unlink(s.get("path") or "")
                except OSError:
                    pass
            raise
        finally:
            for fr in list(pg.frames):
                try:
                    fr.evaluate(UNCOVER_JS)
                except Exception:
                    pass

    @staticmethod
    def _cover(pg: Any, hide: Hide, tok: str, tag: bool, names: Any = ()) -> tuple[list, bool]:
        """(the locators to cover, whether everything was read and can be covered)."""
        masks, sure = [], hide.look(pg)
        for fr in list(pg.frames):
            try:
                got = fr.evaluate(COVER_JS, [hide.sources, tok, tag, list(names)])
            except Exception:
                sure = sure and fr.is_detached()
                continue
            if got["n"]:
                masks.append(fr.locator(f'[data-hcb-cover="{tok}"]'))
            sure = sure and not got["left"]
        if hide:
            n, read = _closed(pg, hide, tok if tag else "")
            if n and tag:
                masks += [fr.locator(f'[data-hcb-cover="{tok}"]') for fr in list(pg.frames)]
            sure = sure and read and (tag or not n)
        return masks, sure


def _closed(pg: Any, hide: Hide, tok: str) -> tuple[int, bool]:
    try:
        cdp = pg.context.new_cdp_session(pg)
        todo = [cdp.send("DOM.getDocument", {"depth": -1, "pierce": True})["root"]]
    except Exception:
        return 0, True
    n, hosts = 0, []
    try:
        while todo:
            x = todo.pop()
            for r in x.get("shadowRoots") or []:
                if r.get("shadowRootType") == "closed":
                    hosts.append((x["backendNodeId"], r))
            todo += [*(x.get("children") or []), *(x.get("shadowRoots") or []), *([x["contentDocument"]] if x.get("contentDocument") else [])]
        for host, root in hosts:
            said = _inside(cdp, root)
            if hide.text(said) == said and not (hide.shut and said.strip()):
                continue
            obj = cdp.send("DOM.resolveNode", {"backendNodeId": host})["object"]["objectId"]
            drawn = cdp.send("Runtime.callFunctionOn", {"objectId": obj, "returnByValue": True, "functionDeclaration": CLOSED_JS,
                                                        "arguments": [{"value": "" if hide.shut else tok}]})["result"].get("value")
            if drawn and hide.shut:
                return n, False
            n += 1 if drawn else 0
    except Exception:
        return n, False
    finally:
        try:
            cdp.detach()
        except Exception:
            pass
    return n, True


CLOSED_JS = """function (tok) { const r = this.getBoundingClientRect(); if (!(r.width > 0 && r.height > 0)) return false;
  for (let p = this; p; p = p.parentElement || (p.getRootNode().host || null)) if (p.hasAttribute('data-hcb-cover')) return false;
  if (tok) this.setAttribute('data-hcb-cover', tok); return true; }"""


def _inside(cdp: Any, root: dict) -> str:
    """The text of a closed part: what stands in it, and what its fields hold."""
    out, todo = [], [root]
    while todo:
        x = todo.pop()
        name = str(x.get("nodeName") or "").upper()
        if name in ("SCRIPT", "STYLE", "TEMPLATE"):
            continue
        if x.get("nodeType") == 3:
            out.append(str(x.get("nodeValue") or ""))
        elif name in ("INPUT", "TEXTAREA", "SELECT"):
            obj = cdp.send("DOM.resolveNode", {"backendNodeId": x["backendNodeId"]})["object"]["objectId"]
            got = cdp.send("Runtime.callFunctionOn", {"objectId": obj, "returnByValue": True, "functionDeclaration":
                           "function () { return this.type === 'password' ? '' : String(this.value || ''); }"})
            out.append(f" {got['result'].get('value') or ''} ")
        todo += reversed([*(x.get("shadowRoots") or []), *(x.get("children") or [])])
    return "".join(out)
