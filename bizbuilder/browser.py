"""The Chromium the robots drive with `hcb browser …` — and the member drives by hand from the Browser tab."""
from __future__ import annotations

import base64
import contextlib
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
import types
import urllib.parse
import weakref
from concurrent.futures import Future
from typing import Any

from . import browser_access, browser_engines, browser_forms, caller, cloud_browser, config, db, events, psl, site_limits

VIEWPORT = {"width": 1280, "height": 900}
VIEWPORTS = {"desktop": {"width": 1280, "height": 900}, "phone": {"width": 390, "height": 844}}
LAUNCH_ARGS = ["--no-sandbox", "--disable-dev-shm-usage"]
LOCALE = "en-US"
DESKTOP_UA_FORM = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 "
                   "Safari/537.36")
DESKTOP_DEVICE = "Desktop Chrome"
DESKTOP_FALLBACK_MAJOR = "153"
_seen_major: list[str] = [""]


def real_ua(version: str | None) -> str:
    m = re.match(r"\s*(\d{2,4})\.", str(version or ""))
    return DESKTOP_UA_FORM.format(major=m.group(1) if m else _seen_major[0] or DESKTOP_FALLBACK_MAJOR)
BOT_BID = "bot"
BOT_IDLE_CLOSE = 300
BOT_HOLD_TTL_S = 5
MOBILE = {"viewport": {"width": 412, "height": 860}, "device_scale_factor": 1, "is_mobile": True, "has_touch": True}
MOBILE_DEVICE = "Pixel 7"
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 "
             "Mobile Safari/537.36")
NET_CACHE_S = 60
NET_CACHE_MAX = 512
VERIFY_CMDS = ("verify_open", "verify_close", "signin_do")
VERIFY_KEY = ":verify"
VERIFY_FLAG = "--hcb-verify"
VERIFY_OPS = ("open", "fill", "click", "page_state")
PROBE_IDLE_S = 180
PROBE_FIELD_MS = 5000
PROBE_OPEN_MS = 30000
probes: dict[str, dict] = {}
NO_LAUNCH_CMDS = {"cast", "snap", "tabs", "persist", "close", "cu_shot", *VERIFY_CMDS}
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
RETRY_SAFE = {"text", "elements", "shot", "snap", "cast", "tabs", "wait", "account_email", "pay_read", "cu_shot",
              "page_url", "signin_probe", "save_image", *browser_forms.READS}
READ_CMDS = ("shot", "text", "elements", "eval", "cu_shot", "signin_probe", "save_image",
             *browser_forms.READS)
SPLIT_BOXES_MIN = 4
SPLIT_BOXES_UP = 4
_CODE_SIGNAL_JS = (
    "(e => { if (e.tagName !== 'INPUT') return e.isContentEditable ? 'editable text' : e.tagName.toLowerCase(); "
    "const t = String(e.type || '').toLowerCase(); "
    "if (!['', 'text', 'tel', 'number'].includes(t)) return 'an input of type ' + t; "
    "if (/(^|\\s)one-time-code(\\s|$)/i.test(e.getAttribute('autocomplete') || '')) return 'strong'; "
    "let lab = ''; try { lab = [...(e.labels || [])].map(l => l.textContent || '').join(' '); } catch (_) {} "
    "const raw = [e.getAttribute('name'), e.id, e.getAttribute('aria-label'), e.getAttribute('placeholder'), "
    "e.getAttribute('title'), lab].map(x => String(x || '')).join(' ').replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')"
    ".replace(/([a-z0-9])([A-Z])/g, '$1_$2').toLowerCase(); "
    "const n = raw.replace(/(^|[^a-z0-9])(postal|post|zip|promo|promotion|coupon|discount|gift|giftcard|voucher|"
    "redeem|referral|invite|invitation|country|area|phone|dial|tax|vat|currency|lang|language|region|product|item|"
    "sku|bar|qr|tracking|card|cvc|cvv)[-_ .]?code/g, '$1 '); "
    "if (n !== raw) return 'a shop or address code field'; "
    "if (/(^|[^a-z])(otp|mfa)|(otp|mfa)($|[^a-z])|code|passcode|verification|one[-_ ]?time|2fa/.test(n) || "
    "/(^|[^a-z0-9])pin([^a-z0-9]|$)/.test(n)) return 'strong'; "
    "if (/^(numeric|decimal)$/i.test(e.getAttribute('inputmode') || '') || (e.maxLength > 0 && e.maxLength <= 12)) "
    "return 'weak'; "
    "return 'no code field'; })")
SIGNIN_FIELDS_JS = (
    "(pathLike) => { const sig = " + _CODE_SIGNAL_JS + "; let ones = 0; "
    "for (const e of document.querySelectorAll('input')) { const t = String(e.type || '').toLowerCase(); "
    "if (t === 'hidden') continue; if (t === 'password') return true; const w = sig(e); "
    "if (w === 'strong' || (w === 'weak' && pathLike)) return true; "
    "if (w === 'weak' && e.maxLength === 1) ones++; } "
    f"return ones >= {SPLIT_BOXES_MIN}; }}")
_OTHER_FIELD = (
    r"comment|review|remark|message|\bnotes?\b|descri|story|title|subject|question|feedback|public|\bbio\b|about|\btags?\b|categor|"
    r"shop|store|company|business|seller|brand|\bnames?\b|called|call you|nick|handle|user|log ?in|password|phone|mobile|\bcell|\btel\b|"
    r"e-?mail address|(^|(your|the|my|new|enter|confirm) )e-?mail *[*:]*$|address|street|\bcity\b|\btown\b|state|country|\bzip\b|postal|"
    r"\burl\b|\bweb ?site\b|\bweb\b|homepage|\blinks?\b|https?:|www\.|search|\bquery\b|\bseek\b|looking for|\bfind\b|price|amount|quantity|"
    r"budget|\bbid\b|offer|birth|\bage\b|\bdate\b|\bcards?\b|iban|account|\btax\b|\bvat\b|\bssn\b|\bein\b|coupon|voucher|promo|referr|invit|"
    r"kommentar|nachricht|bemerkung|beschreib|\btitel\b|betreff|frage|\bfirma|gesch[äa]ft|laden|vorname|nachname|\bnamen?\b|benutzer|"
    r"passwor|kennwort|telefon|handy|mobil|adresse|stra(ß|ss)e|\bort\b|\bstadt\b|\bland\b|\bplz\b|such|preis|betrag|menge|geburt|konto|"
    r"commentaire|remarque|sujet|boutique|entreprise|\b(pr[ée])?nom\b|t[ée]l[ée]phone|\brue\b|\bville\b|\bpays\b|recherch|\bprix\b|"
    r"montant|compte|comentario|mensaje|asunto|tienda|empresa|\bnombre|apellido|usuario|contrase|tel[ée]fono|m[óo]vil|direcci|"
    r"\bcalle\b|ciudad|\bpa[ií]s\b|buscar|precio|importe|cuenta|commento|messaggio|oggetto|negozio|azienda|\bnome\b|cognome|utente|"
    r"indirizzo|\bvia\b|citt[àa]|\bcerca\b|prezzo|importo|opmerking|bericht|onderwerp|winkel|bedrijf|\bnaam\b|adres|straat|zoek|"
    r"prijs|rekening|komentarz|wiadomo|sklep|\bimi[ęe]\b|nazw|ulica|miasto|szukaj|\bcena\b|kwota|"
    r"коммент|сообщен|магазин|\bимя\b|телефон|адрес|поиск|цена|комент|повідом|крамниц|ім.я|пошук|ціна")
_WAS_SENT = (
    r"\bcodes?\b|c[oó]digo|codice|\bкод|verif|\bmail|e-?mail|\bsent\b|\bsend|\bsms\b|\btext(ed)?\b|inbox|wrote to|geschickt|gesendet|gesandt|nachricht|postfach|envoy|enviad|"
    r"enviamos|correo|inviat|posta|verzonden|gestuurd|wys[łl]a|skick|надісла|надсила|пошт|отправ|письм|送信|メール|发送|邮件|이메일")
_FROM_MAIL = (
    r"\b(from|in|by) (the|your|our|this|that) (e ?mail|mail|text|sms|inbox|letter)\b|\bwe (just |have |'ve )?(e ?mailed|mailed|sent|texted|wrote)\b|"
    r"\b(aus|in|per|von) (der |deiner |ihrer |unserer )?(e ?mail|mail|sms)\b|geschickt|gesendet|gesandt|\b(par|dans l[ea']|du|de l.) ?(e ?mail|mail|sms|courriel)\b|"
    r"envoy[ée]|\b(del|por|en el) correo\b|\benviad|\benviamos\b|\b(dalla|nella|via) (e ?mail|mail)\b|\binviat|\bdo e ?mail\b|\b(uit|in) de (e ?mail|mail)\b|"
    r"gestuurd|verzonden|\bz (e ?maila|maila)\b|wys[łl]a|\bskicka|из письма|из смс|отправил|з листа|надісла|メールの|送信|邮件中|이메일의")
_WAS_NAMED = (r"\b(?:sent|mailed|texted|wrote)\s+(?:to\s+)?you\s+(?:an?|the|your|one)\s+(?:(?!e-?mail|mail|message|letter|text)[\p{L}\d-]+\s+){0,2}",
              r"(?![\p{L}-]|\s+(?:e-?mail|mail|message|letter|text))")
_NO_NAMES = r"^(e?mails?|messages?|letters?|texts?|link|your|yours|what|with|this|that|here|from|have|enter|type|please|write|give|they|them|when|where)$"
ONLY_FIELD_JS = (
    "e => { const w = " + _CODE_SIGNAL_JS + "(e); if (w !== 'no code field' || e.value) return false; "
    "const t = x => String(x.type || '').toLowerCase(), all = [], roots = [e.ownerDocument]; "
    "for (let i = 0; i < roots.length; i++) for (const x of roots[i].querySelectorAll('*')) { "
    "if (x.shadowRoot) roots.push(x.shadowRoot); "
    "if ((/^(TEXTAREA|SELECT)$/.test(x.tagName) || x.isContentEditable && !x.parentElement?.isContentEditable || "
    "x.tagName === 'INPUT' && !/^(hidden|submit|button|image|reset|checkbox|radio)$/.test(t(x))) && "
    "x.getClientRects().length && getComputedStyle(x).visibility !== 'hidden') all.push(x); } "
    "if (all.length !== 1 || all[0] !== e || t(e) === 'tel') return false; "
    "const by = String(e.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean).map(i => e.ownerDocument.getElementById(i)); "
    "let near = ''; for (let p = e, i = 0; p && i < 3 && !near; p = p.parentElement, i++) for (let s = p.previousSibling; s && !near; "
    "s = s.previousSibling) if (!/^(SCRIPT|STYLE)$/.test(s.nodeName)) near = String(s.textContent || '').trim(); "
    "const own = [...[...(e.labels || []), ...by].map(x => x ? x.textContent : ''), e.getAttribute('aria-label'), "
    "e.getAttribute('placeholder'), e.getAttribute('title')].map(x => String(x || '').trim()).filter(Boolean); "
    "const says = [...(own.length ? own : [near.length <= 80 ? near : '']), e.getAttribute('name'), e.id]"
    ".map(x => String(x || '').replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_.\\s-]+/g, ' ').trim().toLowerCase()); "
    f"const other = new RegExp({json.dumps(_OTHER_FIELD)}), sent = new RegExp({json.dumps(_WAS_SENT)}, 'i'), "
    f"from = new RegExp({json.dumps(_FROM_MAIL)}), none = new RegExp({json.dumps(_NO_NAMES)}), "
    f"[was, end] = {json.dumps(_WAS_NAMED)}; "
    "const page = e.ownerDocument.title + ' \\n' + String((e.ownerDocument.body || {}).innerText || ''); "
    "if (says.some(x => other.test(x)) || !sent.test(page)) return false; "
    "if (!says.some(x => from.test(x) || (x.match(/\\p{L}{4,}/gu) || []).some(w => !none.test(w) && new RegExp(was + w + end, 'iu').test(page)))) return false; "
    "return !/^(search|searchbox)$/.test(e.getAttribute('role') || '') && "
    "!/^(email|tel|name|username|street|address|organi[sz]ation|url|bday|cc-)/i.test(e.getAttribute('autocomplete') || ''); }")
CODE_FIELD_JS = "e => { const w = " + _CODE_SIGNAL_JS + "(e); return w === 'strong' || w === 'weak' ? 'ok' : w; }"
CODE_KINDS = ("mailbox", "phone", "totp")
PROBE_SEL_MAX = 300
PROBE_TEXT_MAX = 20000
_OFFER_WORDS = (
    "anmelden|einloggen|zur anmeldung|zum login|jetzt anmelden|se connecter|connexion|s'identifier|me connecter|"
    "iniciar sesi[oó]n|inicia sesi[oó]n|acceder|entrar|accedi|entra|iniciar sess[aã]o|fazer login|inloggen|aanmelden|"
    "zaloguj( si[eę])?|logowanie|logga in|log ind|logg inn|kirjaudu( sis[aä][aä]n)?|p[rř]ihl[aá]sit( se)?|"
    "bejelentkez[eé]s|bel[eé]p[eé]s|giri[sş]( yap)?|autentificare|увійти|вхід|войти|вход|σύνδεση|ログイン|サインイン|登录|登入|로그인")
_SIGNOUT_WORDS = (
    "abmelden|ausloggen|se d[eé]connecter|d[eé]connexion|me d[eé]connecter|cerrar sesi[oó]n|disconnetti|"
    "terminar sess[aã]o|uitloggen|afmelden|wyloguj( si[eę])?|logga ut|log ud|logg ut|kirjaudu ulos|odhl[aá]sit( se)?|"
    "kijelentkez[eé]s|[cç][iı]k[iı][sş] yap|deconectare|вийти з акаунт[ау]|выйти из аккаунта|αποσύνδεση|ログアウト|サインアウト|登出|退出登录|로그아웃")
_WITH_WORDS = (
    "anmeld|einlogg|weiter|fortfahr|connect|contin|identif|inici|acced|entr|sess|inlogg|aanmeld|doorgaan|verder|zalog|kontynu|"
    "logga|logg |forts[aä]tt|войти|вход|продолж|увійти|вхід|продовж|続|ログイン|登录|登入|로그인|계속")
SIGNIN_PROBE_JS = (
    "([pathLike, ssoHosts, selMax, textMax]) => { const sig = " + _CODE_SIGNAL_JS + "; "
    "const fieldsSignin = (" + SIGNIN_FIELDS_JS + ")(pathLike); "
    "const vis = e => { try { if (!e.getClientRects().length) return false; const s = getComputedStyle(e); "
    "return s.visibility !== 'hidden' && s.display !== 'none'; } catch (_) { return false; } }; "
    "const q = v => String(v).replace(/\\\\/g, '\\\\\\\\').replace(/\"/g, '\\\\\"'); "
    "const sel = e => { if (!e) return null; const tag = e.tagName.toLowerCase(); let s = null; "
    "if (e.id && /^[A-Za-z][\\w-]*$/.test(e.id) && document.querySelectorAll('#' + e.id).length === 1) s = '#' + e.id; "
    "else if (e.getAttribute('name')) s = tag + '[name=\"' + q(e.getAttribute('name')) + '\"]'; "
    "else if (e.getAttribute('autocomplete')) s = tag + '[autocomplete=\"' + q(e.getAttribute('autocomplete')) + '\"]'; "
    "else if (tag === 'input' && String(e.type || '').toLowerCase() === 'password') s = 'input[type=password]'; "
    "return s && s.length <= selMax ? s : null; }; "
    "const words = e => [e.innerText || '', e.getAttribute('aria-label') || '', e.getAttribute('title') || '', "
    "e.tagName === 'INPUT' && /^(submit|button)$/i.test(e.type || '') ? (e.getAttribute('value') || '') : '']"
    ".join(' ').replace(/\\s+/g, ' ').trim().slice(0, 200); "
    "const OFFER = /^(hello )?(log ?(in|on)|sign ?(in|on))( (here|now|to (your )?account))?$"
    "|^(log ?(in|on)|sign ?(in|on)) ?(\\/|or|and|&) ?(register|sign ?up|join|create (an )?account)$"
    "|^(register|sign ?up|join|create (an )?account) ?(\\/|or|and|&) ?(log ?(in|on)|sign ?(in|on))$/; "
    "const ON = /(^|[^a-z])(log|sign)[ -]?on(?![a-z])/i; "
    f"const OFFER_ANY = /^({_OFFER_WORDS})$/, SIGNOUT_ANY = /^({_SIGNOUT_WORDS})$/, WITH_ANY = /{_WITH_WORDS}/; "
    "const bare = t => String(t || '').toLowerCase().normalize('NFC').replace(/[\\s\\u00a0]+/g, ' ')"
    ".replace(/^[^\\p{L}\\p{N}]+|[^\\p{L}\\p{N}]+$/gu, ''); "
    "const says = (e, rx) => [e.innerText, e.getAttribute('aria-label'), e.getAttribute('title'), "
    "e.tagName === 'INPUT' ? e.getAttribute('value') : ''].some(t => t && rx.test(bare(t))); "
    "const offer = e => says(e, OFFER_ANY) || [e.innerText || '', e.getAttribute('aria-label') || '', e.getAttribute('title') || '', "
    "e.tagName === 'INPUT' ? (e.getAttribute('value') || '') : ''].some(t => OFFER.test(String(t).toLowerCase()"
    ".replace(/[^a-z0-9&\\/ ]+/g, ' ').replace(/\\s+/g, ' ').trim())); "
    "const out = {signin_fields: !!fieldsSignin, password: null, identifier: null, code: null, split: 0, "
    "submit: null, sso: [], sso_start: {}, email_code: false, email_link: false, passkey: false, wallet: false, "
    "wallet_qr: false, captcha: false, sms: false, links: [], buttons: [], offer_links: [], offers: 0, loose: 0, signouts: 0, ways: []}; "
    "let ones = [], pwEl = null, codeEl = null, idEl = null; "
    "for (const e of document.querySelectorAll('input')) { const t = String(e.type || '').toLowerCase(); "
    "if (t === 'hidden' || !vis(e) || e.disabled) continue; "
    "const ac = String(e.getAttribute('autocomplete') || '').toLowerCase(); "
    "if (/(^|\\s)webauthn(\\s|$)/.test(ac)) out.passkey = true; "
    "if (t === 'password') { if (!pwEl) { pwEl = e; out.password = sel(e) || 'input[type=password]'; } continue; } "
    "const w = sig(e); "
    "if (w === 'weak' && e.maxLength === 1) { ones.push(e); continue; } "
    "if (w === 'strong' || (w === 'weak' && ((/^numeric$/i.test(e.getAttribute('inputmode') || '') && "
    "e.maxLength > 0 && e.maxLength <= 8) || pathLike))) { if (e.maxLength === 1) { ones.push(e); continue; } "
    "if (!codeEl) { codeEl = e; out.code = sel(e) || 'input[autocomplete=\"one-time-code\"]'; } continue; } "
    "const nm = (String(e.getAttribute('name') || '') + ' ' + String(e.id || '')).toLowerCase(); "
    "if (t === 'email' || /(^|\\s)(username|email)(\\s|$)/.test(ac) || /email|user|login/.test(nm)) { "
    "if (!idEl) { idEl = e; out.identifier = sel(e) || 'input'; } } } "
    "if (ones.length >= " + str(SPLIT_BOXES_MIN) + ") { out.split = ones.length; if (!codeEl) { codeEl = ones[0]; "
    "out.code = sel(ones[0]) || 'input[autocomplete=\"one-time-code\"]'; } } "
    "const clicks = [...document.querySelectorAll('a[href], button, [role=button], input[type=submit], "
    "input[type=button]')].filter(vis); "
    "const SSO = /(continue|sign in|log in|login|signin) with (google|apple|github|microsoft)/i; "
    "const SIGNOUT = /(^|[^a-z])(log ?out|sign ?out|log ?off|sign ?off)([^a-z]|$)/i; "
    "const SIGNOUT_HREF = /(^|[^a-z])(log[-_]?out|sign[-_]?out|log[-_]?off|sign[-_]?off)([^a-z]|$)/i; "
    "const hrefPart = e => { try { const u = new URL(e.getAttribute('href') || '', location.href); "
    "return u.pathname + u.search; } catch (_) { return ''; } }; "
    "for (const e of clicks) { const w = words(e); const m = w.match(SSO); let p = m ? m[2].toLowerCase() : ''; "
    "const any = !p && w.length <= 45 && WITH_ANY.test(w.toLowerCase()) && w.match(/(^|[^a-z])(google|apple|github|microsoft)([^a-z]|$)/i); "
    "if (any) p = any[2].toLowerCase(); "
    "if (!p && e.tagName === 'A') { try { const u = new URL(e.href, location.href); "
    "const hp = ssoHosts[u.hostname.toLowerCase()]; if (hp && new RegExp(hp[1]).test(u.pathname || '/')) p = hp[0]; "
    "} catch (_) {} } "
    "if (p) { if (!out.sso.includes(p)) out.sso.push(p); if (!out.sso_start[p]) out.sso_start[p] = sel(e); } "
    "if (SIGNOUT.test(w) || says(e, SIGNOUT_ANY) || (e.tagName === 'A' && SIGNOUT_HREF.test(hrefPart(e)))) { out.signouts++; continue; } "
    "if (!/^https?:/i.test(e.href || 'https:') && e.tagName === 'A') continue; "
    "if (/log ?in|sign ?in/i.test(w) || ON.test(w) || says(e, OFFER_ANY) || (e.tagName === 'A' && [/log-?in|sign-?in/i, ON].some(rx => rx.test(e.getAttribute('href') || '')))) { "
    "if (p) continue; out.loose++; if (offer(e)) { out.offers++; if (e.tagName === 'A') out.offer_links.push(e.href); } "
    "if (e.tagName === 'A') out.links.push(e.href); else out.buttons.push(sel(e)); } } "
    "for (const f of document.querySelectorAll('iframe')) { const s = String(f.getAttribute('src') || '').toLowerCase(); "
    "if (/recaptcha|hcaptcha|turnstile|challenges\\.cloudflare\\.com/.test(s)) out.captcha = true; "
    "if (/accounts\\.google\\.com\\/gsi/.test(s) && !out.sso.includes('google')) out.sso.push('google'); } "
    "if (document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]')) out.captcha = true; "
    "const txt = String((document.body && document.body.innerText) || '').slice(0, textMax); "
    "if (/(e-?mail|send) (me )?(a )?(sign-?in |one-?time |login |verification )?code|passwordless/i.test(txt)) "
    "out.email_code = true; "
    "if (/(e-?mail|send) (me )?(a )?(sign-?in |login |magic )?link|magic link/i.test(txt)) out.email_link = true; "
    "if (/passkey|security key/i.test(txt)) out.passkey = true; "
    "if (/connect (a |your )?wallet|metamask|phantom/i.test(txt)) out.wallet = true; "
    "if (/wallet ?connect|scan (the )?qr/i.test(txt)) out.wallet_qr = true; "
    "if (/\\btext me\\b|\\bsms\\b|phone number/i.test(txt)) out.sms = true; "
    "const near = (b, at) => { if (!at) return null; const s = 'form:has(' + at + ') ' + b.tagName.toLowerCase() + "
    "(b.hasAttribute('type') ? '[type=\"submit\"]' : ':not([type])'); "
    "try { return s.length <= selMax && document.querySelector(s) === b ? s : null; } catch (_) { return null; } }; "
    "const form = (pwEl || codeEl || idEl || {}).form; "
    "const sub = form ? [...form.querySelectorAll('button, input[type=submit]')].filter(vis)"
    ".find(b => String(b.type || 'submit').toLowerCase() === 'submit') : null; "
    "out.submit = sub ? sel(sub) || near(sub, pwEl ? out.password : codeEl ? out.code : out.identifier) : null; "
    "const at = form || pwEl || idEl || codeEl || clicks.find(e => Object.values(out.sso_start).includes(sel(e))); "
    "if (at) { let box = at.closest('form') || at; for (let i = 0; i < 3 && box.parentElement && box.parentElement !== document.body && "
    "clicks.filter(e => box.parentElement.contains(e)).length <= 12; i++) box = box.parentElement; "
    "for (const e of clicks) { if (!box.contains(e) || e === sub || out.ways.length >= 6) continue; const w = words(e); "
    "if (!w || w.length > 60 || Object.values(out.sso_start).includes(sel(e)) && sel(e) || (e.tagName === 'A' && "
    "!/oauth|openid|saml|sso|auth|connect|login|signin/i.test(e.getAttribute('href') || ''))) continue; "
    "const s = sel(e); out.ways.push(w + (s ? ' → ' + s : '')); } } "
    "out.links = [...new Set(out.links)].slice(0, 5); out.buttons = out.buttons.filter(Boolean).slice(0, 5); "
    "return out; }")
CHOOSER_JS = (
    "([tag, want]) => { const vis = e => { try { return e.getClientRects().length > 0; } catch (_) { return false; } }; "
    "const W = String(want || '').trim().toLowerCase(); "
    "const addrs = e => (([e.getAttribute('data-identifier'), e.getAttribute('data-email'), "
    "String(e.innerText || e.value || ''), e.getAttribute('aria-label')].filter(Boolean).join(' ').toLowerCase()"
    ".match(/[^\\s<>()\"',;:]+@[^\\s<>()\"',;:]+/g)) || []).map(x => x.replace(/\\.+$/, '')); "
    "let list = [...document.querySelectorAll('[data-identifier], [data-email]')].filter(vis); "
    "if (!list.length) { const t = String((document.body && document.body.innerText) || '').slice(0, 4000); "
    "if (!/(choose|select|pick) an account|continue as/i.test(t)) return null; "
    "list = [...document.querySelectorAll('button, [role=button], [role=link], input[type=submit], a[href]')]"
    ".filter(vis).filter(e => /@/.test(String(e.innerText || e.value || e.getAttribute('aria-label') || ''))); } "
    "const seen = new Set(), accts = []; "
    "for (const e of list) { const a = addrs(e)[0] || ''; const k = a || ('#' + accts.length); "
    "if (seen.has(k)) continue; seen.add(k); accts.push([e, a]); } "
    "if (!accts.length) return null; "
    "const mark = (e, t) => { e.setAttribute('data-hcb-pick', t); return '[data-hcb-pick=\"' + t + '\"]'; }; "
    "let el = null; "
    "if (W) { const hit = accts.find(([e, a]) => a === W || addrs(e).includes(W)); el = hit ? hit[0] : null; } "
    "else if (accts.length === 1) el = accts[0][0]; "
    "const other = [...document.querySelectorAll('button, [role=button], [role=link], li, a[href]')].filter(vis)"
    ".find(e => /use another account|add (another )?account|another account/i.test(String(e.innerText || '')"
    ".slice(0, 80)) && !addrs(e).length) || null; "
    "return {sel: el ? mark(el, tag) : '', n: accts.length, other: other ? mark(other, tag + 'o') : ''}; }")


def signin_like(url: str | None, fields: bool) -> bool:
    if fields:
        return True
    from . import browser_logins
    return browser_logins.login_like(url, path_only=True)


MASKED_URLS_MAX = 64
_masked_urls: dict[str, tuple[frozenset, float]] = {}
_masked_lock = threading.Lock()


def mask_url(url: str | None) -> None:
    """A tab's address that came from a mailed sign-in link: flagged (with its token parts) for MASKED_TOKEN_TTL_S."""
    u = str(url or "")
    if not u:
        return
    try:
        from . import vault
        parts = frozenset(vault.token_parts(u))
    except Exception:
        parts = frozenset()
    now = time.time()
    with _masked_lock:
        _masked_urls.pop(u, None)
        _masked_urls[u] = (parts, now + MASKED_TOKEN_TTL_S)
        for old in [k for k, (_p, until) in _masked_urls.items() if until <= now]:
            _masked_urls.pop(old, None)
        for old in list(_masked_urls)[:-MASKED_URLS_MAX]:
            _masked_urls.pop(old, None)


def url_masked(url: str | None) -> bool:
    """Whether the address is a mailed link's (mask_url), or holds one of its token parts — while its flag lasts."""
    u = str(url or "")
    if not u:
        return False
    now = time.time()
    with _masked_lock:
        live = [(k, parts) for k, (parts, until) in _masked_urls.items() if until > now]
    return any(k == u for k, _p in live) or any(p in u for _k, parts in live for p in parts)


MASKED_TOKEN_TTL_S = 86400
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.I)


def _origin_of(u: str) -> str:
    try:
        p = urllib.parse.urlsplit(u)
        return f"{p.scheme}://{p.netloc}/" if p.scheme and p.netloc else ""
    except ValueError:
        return ""


def _unflag(text: str) -> str:
    if not text or not _masked_urls:
        return text

    def one(m: re.Match) -> str:
        u = m.group(0)
        for cut in (u, u.rstrip(".,;:!?")):
            if url_masked(cut):
                return _origin_of(cut) + u[len(cut):]
        return u
    return _URL_IN_TEXT_RE.sub(one, text)


def shown_url(u: Any, business_id: str | None = None) -> str:
    return _masked("" if u is None else str(u), business_id)
JPEG_QUALITY = 65
SHOT_COPIES = 20
EVAL_TIMEOUT_MS = 30000
ACCESS_IDLE_S = 1800
COVERED_EVERY_S = 1.5
CAST_RETRY_S = 60
WAIT_MAX_S = 30
PERSIST_EVERY = 20
PERSIST_AFTER = 3
STORAGE_EVERY_S = 600
STORAGE_ORIGINS_MAX = 8
STORAGE_ORIGIN_MAX = 256 * 1024
STORAGE_TOTAL_MAX = 2 * 1024 * 1024
STORAGE_READ_MS = 3000
STORAGE_RESTORE_MS = 5000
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
PAYMENT_HOSTS: list[str] = []
CARD_AUTOCOMPLETE: set[str] = set()
CARD_NAME_RE = re.compile(r"(?!x)x", re.I)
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


class Busy(TimeoutError):
    pass


SITE_LIMIT_CMDS = {"open", "tab_new", "nav", "click", "mouse", "eval", "press", "key", "keys", "upload", "submit",
                   "check"}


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
_refused: dict[str, str] = {}
_pinned: dict[str, float] = {}
_handed_by: dict[str, str] = {}
_shared: set[str] = set()
_parked: dict[str, dict] = {}
SWEEP_S = 30
_clock = threading.RLock()
_control: dict[str, dict] = {}
_robot_use: dict[str, dict[str, float]] = {}
_use_lock = threading.Lock()
_pay_mode: dict[str, dict] = {}
_pay_ended: dict[str, dict] = {}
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
_marked: dict[str, browser_access.Marks] = {}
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
BLIND_CMDS = {"mouse", "drag", "wheel", "key", "keys", "press", "type", "click", "eval", *browser_forms.ACTS}
MANUAL_BLIND_S = 3
PAINT_CMDS = {"shot", "click", "mouse", "drag", "wheel", "press", "key", "keys", "type", "wait", *browser_forms.ACTS}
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


_gate_said: dict[str, float] = {}
_gate_on: dict[str, float] = {}


def gate_note(bid: str | None, url: str | None, *, run_id: str | None = None, current: bool = True) -> bool:
    if not bid or bid in (BOT_BID, "_global"):
        return False
    try:
        hit = browser_engines.gate_refused(url)
    except Exception:
        hit = False
    if not hit:
        if current and _gate_on.pop(bid, None) is not None:
            _gate_signal(bid)
        return False
    now = time.time()
    was = gate_shown(bid)
    _gate_on[bid] = now
    if now - _gate_said.get(bid, 0.0) >= GATE_EVENT_S:
        _gate_said[bid] = now
        _announce(bid, WORDS["gate_event_member" if on_member(bid) else "gate_event"], once=True,
                  run_id=run_id)
    elif not was:
        _gate_signal(bid)
    return True


def _gate_signal(bid: str) -> None:
    try:
        events.state(bid, "browser")
    except Exception:
        pass


def gate_shown(bid: str | None) -> bool:
    """Whether business `bid`'s current page was Google's gate when the worker last looked (within GATE_EVENT_S)."""
    t = _gate_on.get(bid or "")
    return bool(t) and time.time() - t < GATE_EVENT_S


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
        _rec_stop(bid, "idle")
        _announce(bid, f"browser control is back with the robot (no manual input for {HUMAN_IDLE // 60} minutes)")
        return {"who": "robot", "since": None, "last_input": None}
    return dict(c) if c else {"who": "robot", "since": None, "last_input": None}


def take(bid: str, task: int | None = None, url: str | None = None, *, member: bool = True) -> dict:
    """The member drives."""
    now = time.time()
    with _clock:
        c = _control.get(bid)
        if c and c["who"] == "human":
            c["last_input"] = now
            if task:
                c["task"] = task
            out = dict(c)
            new = False
            if member and _agent_since.get(bid) == c["since"]:
                _agent_since.pop(bid, None)
                if _rec_off.get(bid) == "next":
                    _rec_off[bid] = c["since"]
        else:
            _control[bid] = {"who": "human", "since": now, "last_input": now, **({"task": task} if task else {})}
            out = dict(_control[bid])
            new = True
            off = _rec_off.get(bid)
            if not member:
                _agent_since[bid] = now
            elif off == "next":
                _rec_off[bid] = now
            elif off is not None:
                _rec_off.pop(bid, None)
        want = member and bid != BOT_BID and _rec_off.get(bid) != out["since"] and bid not in recording and \
            not _on_their_computer(bid)
        if not want and member and task and bid in recording and not recording[bid].get("task_id"):
            recording[bid]["task_id"] = task
    if want:
        _rec_maybe_start(bid, out.get("task"), url, out["since"])
    if new:
        _announce(bid, "the member took control of the browser — the robot's browser commands wait until it is "
                       "given back", kind="user")
    return out


def drop_control(bid: str) -> None:
    _control.pop(bid, None)
    _viewers.pop(bid, None)
    with _clock:
        recording.pop(bid, None)
        _rec_off.pop(bid, None)
        _agent_since.pop(bid, None)
        _rec_checked.pop(bid, None)


def release(bid: str, reason: str = "", *, note: bool = True) -> dict:
    """The robot drives again."""
    with _clock:
        had = _control.pop(bid, None)
        if not note:
            recording.pop(bid, None)
            _rec_checked.pop(bid, None)
    if had:
        _post("persist", business_id=bid)
        _rec_stop(bid, "release")
        _announce(bid, "browser control is back with the robot" + (f" ({reason})" if reason else ""))
    else:
        with _clock:
            recording.pop(bid, None)
    return {"who": "robot", "since": None, "last_input": None}


recording: dict[str, dict] = {}
REC_AGENT_QUIET_S = 2.0
_rec_off: dict[str, Any] = {}
_agent_since: dict[str, float] = {}
_rec_checked: dict[str, float] = {}
REC_CHECK_S = 1.0
REC_FRAME_DEPTH = 4
rec_stats = {"field_evals": 0, "press_evals": 0}


def _rec_reason(bid: str, task: int | None) -> dict | None:
    if task:
        from . import vault
        t = vault.credential_task(bid, task)
        if t:
            return {"task_id": t["id"], "login_name": t["vault_name"], "why": "task"}
    h = _open_handoff(bid)
    if not h or _signs_up(bid, h):
        return None
    if h.get("login_name"):
        return {"task_id": h["id"], "login_name": h["login_name"], "why": "handoff"}
    return {"task_id": h["id"], "login_name": "", "why": "login_like"}


def _open_handoff(bid: str) -> dict | None:
    """The newest page a robot handed to the member (or the session request standing for it)."""
    return db.q1("SELECT id, login_name, run_id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                 "category IN ('browser_handoff', 'browser_session') ORDER BY id DESC LIMIT 1", (bid,))


def _signs_up(bid: str, h: dict) -> bool:
    """The page is an account being opened, not a sign-in: a registration's robot handed it over, or a registration has the browser."""
    from . import registration_records, registration_run
    run = db.q1("SELECT role FROM runs WHERE id=?", (h["run_id"],)) if h.get("run_id") else None
    return bool(run) and registration_records.is_role(run["role"]) or bool((registration_run.holder(bid) or {}).get("taken"))


def _rec_site(url: str | None, *, strict: bool = True) -> tuple[str, str]:
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return "", ""
    h = host_of(u)
    from . import signin_record
    if not h or signin_record.sso_provider(h) or signin_record.webmail_preset(h) or account_page(u):
        return "", ""
    if strict and signin_record.provider_site(h):
        return "", ""
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return "", ""
    return site(h), f"{p.scheme.lower()}://{p.netloc.lower().rsplit('@', 1)[-1]}"


def _rec_login_site(bid: str, name: str) -> tuple[str, str]:
    try:
        from . import vault
        row = vault.resolve(name, bid).get("row") or {}
        return _rec_site(row.get("url"), strict=False)
    except Exception:
        return "", ""


def _rec_maybe_start(bid: str, task: int | None, url: str | None, since: float) -> None:
    """take()'s start of a recording, when there is a reason (`_rec_reason`)."""
    try:
        now = time.time()
        if not task and not url and now - _rec_checked.get(bid, 0.0) < REC_CHECK_S:
            return
        _rec_checked[bid] = now
        why = _rec_reason(bid, task)
        if not why:
            return
        s, origin = _rec_site(url, strict=False)
        if not s:
            f = _frames.get(bid) or {}
            s, origin = _rec_site(f.get("url"))
        if not s and why.get("login_name"):
            s, origin = _rec_login_site(bid, why["login_name"])
        rec = {"site": s, "origin": origin, "started": now, "task_id": why["task_id"], "login_name": why["login_name"],
               "why": why["why"], "armed": why["why"] != "login_like", "events": [], "dirty": True, "field": "",
               "pops": set(), "home": None, "agent": set()}
        with _clock:
            if bid not in recording and _rec_off.get(bid) != since and (_control.get(bid) or {}).get("since") == since:
                recording[bid] = rec
    except Exception as e:
        print(f"[browser] {bid}: recording not started ({type(e).__name__})", flush=True)


def _rec_add(bid: str, ev: dict) -> bool:
    """One event onto the business's armed recording (at most EVENTS_MAX, for at most RECORD_MAX_S)."""
    from . import signin_record
    now = time.time()
    with _clock:
        r = recording.get(bid)
        if not r or not r.get("armed"):
            return False
        if len(r["events"]) >= signin_record.EVENTS_MAX or now - r["started"] > signin_record.RECORD_MAX_S:
            return False
        r["events"].append({"t": round(now - r["started"], 2), **ev})
    return True


def _rec_write(bid: str, data: dict, stop: str) -> dict | None:
    try:
        from . import browser_logins, signin
        got = signin.recording_write(bid, data, stop)
        if got and got.get("task"):
            events.emit("user", browser_logins.WORDS["rec_noted"].format(site=got["site"], task=got["task"]),
                        business_id=bid)
        return got
    except Exception as e:
        print(f"[browser] {bid}: recording not written ({type(e).__name__})", flush=True)
        return None


def _rec_stop(bid: str, stop: str) -> dict | None:
    """The business's recording ends: written (a row, a draft, ONE checklist item) when it looks like a sign-in — in a thread of its own when the worker ends it (the HUMAN_IDLE sweep), else here."""
    with _clock:
        r = recording.pop(bid, None)
        _rec_checked.pop(bid, None)
    if not r or not r.get("armed") or not r.get("events"):
        return None
    data = {k: (list(v) if k == "events" else v) for k, v in r.items()
            if k in ("site", "origin", "started", "task_id", "login_name", "events")}
    if threading.current_thread() is _thread:
        threading.Thread(target=_rec_write, args=(bid, data, stop), daemon=True, name="hcb-recording").start()
        return None
    return _rec_write(bid, data, stop)


def _on_their_computer(bid: str) -> bool:
    """The business's page is on the member's own computer (Browser Link), or handed to them there (after a sign-in hand-off nothing is attached to it)."""
    return on_member(bid) or bid in _member_handoff


def _rec_drop(bid: str) -> None:
    with _clock:
        recording.pop(bid, None)
        _rec_checked.pop(bid, None)


def recording_state(bid: str) -> dict:
    from . import browser_logins
    with _clock:
        r = recording.get(bid)
        c = _control.get(bid) or {}
        off = _rec_off.get(bid)
        on = bool(r and r.get("armed"))
    return {"on": on, "off": off is not None and (off == "next" or off == c.get("since")),
            "words": {k: browser_logins.WORDS[k] for k in ("rec_notice", "rec_off", "rec_on_again")}}


def recording_set(bid: str, on: bool) -> dict:
    with _clock:
        c = _control.get(bid) or {}
        if on:
            _rec_off.pop(bid, None)
            _rec_checked.pop(bid, None)
            dropped = False
        else:
            dropped = recording.pop(bid, None) is not None
            mine = c.get("who") == "human" and _agent_since.get(bid) != c.get("since")
            _rec_off[bid] = c["since"] if mine else "next"
    return {**recording_state(bid), "dropped": dropped}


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



def _covered(bid: str) -> bool:
    return bid in _marked and not _human(bid)


def _publish(bid: str, jpeg: bytes, w: int | None, h: int | None, url: str, title: str | None, source: str) -> dict:
    m = _marked.get(bid)
    if m is not None:
        url, title = m.text(url), title if title is None else m.text(title)
    with _cv:
        prev = _frames.get(bid)
        f = {"seq": (prev["seq"] if prev else 0) + 1, "jpeg": jpeg, "w": w or VIEWPORT["width"],
             "h": h or VIEWPORT["height"], "url": url, "title": title if title is not None else (prev or {}).get("title", ""),
             "ts": time.time(), "source": source, **({"bare": bid} if m is not None and source != "covered" else {})}
        _frames[bid] = f
        _cv.notify_all()
        return f


def frame_meta(bid: str) -> dict | None:
    f = _frames.get(bid)
    if not f:
        return None
    st = _stack_meta.get(bid) or {}
    return {**{k: v for k, v in f.items() if k not in ("jpeg", "bare")}, "depth": int(st.get("depth") or 1),
            "can_done": bool(st.get("can_done"))}


def stack_meta(bid: str) -> dict:
    st = _stack_meta.get(bid) or {}
    return {"depth": int(st.get("depth") or 1), "can_done": bool(st.get("can_done")),
            "count": int(st.get("count") or 0)}


def _shown(f: dict | None, after: int = -1) -> dict | None:
    return f if f and f["seq"] > after and f.get("jpeg") is not None and not _bare(f) else None


def _bare(f: dict) -> bool:
    return bool(f.get("bare")) and _covered(f["bare"])


def _cast_down(bid: str) -> bool:
    if _covered(bid):
        return True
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
    if f is None or _bare(f):
        return True
    if _covered(bid):
        return time.time() - f["ts"] > COVERED_EVERY_S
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
  const sel = 'a,button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[onclick],[tabindex]';
  const out = []; const seen = new Set();
  // what a field or button is called for the other commands: a selector that finds it alone, never a guess
  const one = s => { try { return document.querySelectorAll(s).length === 1; } catch (e) { return false; } };
  const plain = el => (el.textContent || '').replace(/\\s+/g, ' ').trim();
  let said = null;
  const words = el => {                      // (a button with no id and no name: its words, when only it has them)
    const t = plain(el);
    if (!t || t.length > 60 || /["\\\\]/.test(t) || !/^(BUTTON|SUMMARY)$/.test(el.tagName) && !/^(button|tab|menuitem|option)$/.test(el.getAttribute('role') || '')) return {};
    if (!said) {                             // (read once: a long page has thousands of elements)
      said = new Map();
      for (const x of document.querySelectorAll('body *')) {
        if (x.childElementCount > 5 || /^(SCRIPT|STYLE)$/.test(x.tagName)) continue;
        const w = plain(x); if (w && w.length <= 60) (said.get(w) || said.set(w, []).get(w)).push(x);
      }
    }
    return (said.get(t) || []).some(x => !x.contains(el) && !el.contains(x)) ? {} : {selector: `text="${t}"`};
  };
  const named = el => {                      // (a box is known by its label on the page, not by its name in the form)
    const l = !/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) ? '' : [...(el.labels || [])].map(x => x.innerText || '').join(' ').replace(/\\s+/g, ' ').trim().slice(0, 480);
    return l ? {label: l} : {};
  };
  const at = el => {
    if (!/^(INPUT|SELECT|TEXTAREA|BUTTON)$/.test(el.tagName) && !el.isContentEditable) return words(el);
    const tag = el.tagName.toLowerCase(), q = v => '"' + v.replace(/["\\\\]/g, '\\\\$&') + '"';
    const id = el.getAttribute('id') || '', name = el.getAttribute('name') || '', val = el.getAttribute('value') || '';
    const pick = /^(radio|checkbox|submit)$/.test(el.type || '') && val.length <= 60 && val;
    const s = [id.length <= 100 && id && '#' + CSS.escape(id), name.length <= 100 && name && `${tag}[name=${q(name)}]`,
               name && pick && `${tag}[name=${q(name)}][value=${q(val)}]`].find(x => x && one(x));
    return s ? {selector: s} : words(el);
  };
  for (const el of document.querySelectorAll(sel)) {
    if (seen.has(el)) continue; seen.add(el);
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.right < 0 || r.top > innerHeight || r.left > innerWidth) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || +st.opacity === 0) continue;
    const t = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') ||
               el.getAttribute('name') || el.getAttribute('alt') || '').replace(/\\s+/g, ' ').trim().slice(0, 480);
    out.push({tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '', text: t, ...at(el), ...named(el),
              href: el.tagName === 'A' ? (el.getAttribute('href') || '').slice(0, 600) : '',
              x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
              w: Math.round(r.width), h: Math.round(r.height)});
    if (out.length >= 150) break;
  }
  return out;   // never field values
}"""
ELEMENTS_NAMED_JS = "() => { const nameOf = (() => {" + browser_forms._LIB + " return sel; })(); return (" + ELEMENTS_JS.replace(
    "...at(el), ...named(el)", "...named(el), selector: nameOf(el)") + ")(); }"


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
  out.terms_box = !!document.querySelector('form input[name=accept_terms]:not(:checked)');   // (a ticked one: a click would untick it)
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


_storage_log: dict[str, dict[str, str]] = {}

STORAGE_READ_JS = ("() => { try { const o = {}; for (let i = 0; i < localStorage.length; i++) { const k = "
                   "localStorage.key(i); if (k !== null) o[k] = localStorage.getItem(k); } return [location.origin, o]; "
                   "} catch (e) { return ['', null]; } }")
STORAGE_SET_JS = ("([items, mark]) => { const m = document.querySelector('meta[name=\"hcb-restore\"]'); "
                  "if (!m || m.content !== mark || document.scripts.length) return 'not_blank'; "
                  "try { if (localStorage.length !== 0) return 'kept'; "
                  "for (const [k, v] of Object.entries(items)) localStorage.setItem(k, v); return 'set'; } "
                  "catch (e) { return 'failed'; } }")
STORAGE_PEEK_JS = ("([_none, mark]) => { const m = document.querySelector('meta[name=\"hcb-restore\"]'); "
                   "if (!m || m.content !== mark || document.scripts.length) return null; "
                   "try { const o = {}; for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); "
                   "if (k !== null) o[k] = localStorage.getItem(k); } return o; } catch (e) { return null; } }")


def _storage_file(bid: str):
    return config.HOME / "browser" / bid / "storage.json"


def storage_origin(url: str | None) -> str:
    """`scheme://host[:port]` of an http(s) address, as the page's own `location.origin` says it — or ''."""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        port = p.port
    except ValueError:
        return ""
    host = (p.hostname or "").lower().rstrip(".")
    scheme = (p.scheme or "").lower()
    if scheme not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != (443 if scheme == "https" else 80):
        host = f"{host}:{port}"
    return f"{scheme}://{host}"


def storage_kind_ok(bid: str | None, kind: dict | None) -> bool:
    b = str(bid or "")
    if not b or b in (BOT_BID, "_global") or b.endswith(VERIFY_KEY):
        return False
    k = kind or {}
    return not (k.get("engine") or k.get("eng") is not None or k.get("remote") or
                k.get("kind") == cloud_browser.MEMBER)


def storage_sites(bid: str) -> set[str]:
    if not storage_kind_ok(bid, None):
        return set()
    from . import signin, vault
    sso = {h for hosts in vault.SSO_HOSTS.values() for h in hosts}
    out: set[str] = set()
    for r in db.q("SELECT name, url, scope FROM vault WHERE kind='login' ORDER BY name"):
        if r["name"].startswith("__") or not vault._in_scope(r, bid):
            continue
        h = host_of(r.get("url"))
        if h and h not in sso and h not in ACCOUNT_HOSTS and not h.endswith(ACCOUNT_SUFFIXES):
            out.add(site(h))
    for rec in signin.recipes_for(bid):
        h = host_of(rec.get("url"))
        if h and h not in sso and h not in ACCOUNT_HOSTS and not h.endswith(ACCOUNT_SUFFIXES):
            out.add(site(h))
        for st in rec.get("steps") or []:
            if st.get("type") == "sso":
                continue
            h = host_of(st.get("site")) or str(st.get("site") or "")
            if h and h not in sso:
                out.add(site(h))
    return {s for s in out if s}


def storage_origin_ok(origin: str, sites: set[str]) -> bool:
    o = storage_origin(origin)
    if not o or o != str(origin or "").rstrip("/"):
        return False
    h = host_of(o)
    if not h or h in ACCOUNT_HOSTS or account_page(o + "/") or provider_host(o + "/"):
        return False
    return site(h) in sites


def storage_read(bid: str) -> dict[str, dict]:
    try:
        d = json.loads(_storage_file(bid).read_text())
    except (OSError, ValueError):
        return {}
    o = d.get("origins") if isinstance(d, dict) else None
    if not isinstance(o, dict):
        return {}
    out = {}
    for k, v in o.items():
        if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("items"), dict):
            out[k] = {"at": float(v.get("at") or 0), "items": {str(a): str(b) for a, b in v["items"].items()}}
    return out


def storage_pack(old: dict[str, dict], got: dict[str, dict], sites: set[str], now: float) -> dict[str, dict]:
    out = {o: v for o, v in old.items() if storage_origin_ok(o, sites)}
    for o, items in got.items():
        if not storage_origin_ok(o, sites):
            continue
        if not items or len(json.dumps(items).encode()) > STORAGE_ORIGIN_MAX:
            out.pop(o, None)
            continue
        prev = out.get(o)
        if prev is None or prev.get("items") != items:
            out[o] = {"at": now, "items": dict(items)}
    order = sorted(out, key=lambda o: out[o]["at"])
    total = sum(len(json.dumps(v["items"]).encode()) for v in out.values())
    while order and (len(out) > STORAGE_ORIGINS_MAX or total > STORAGE_TOTAL_MAX):
        o = order.pop(0)
        total -= len(json.dumps(out.pop(o)["items"]).encode())
    return out


def storage_write(bid: str, origins: dict[str, dict]) -> bool:
    f = _storage_file(bid)
    if origins == storage_read(bid) and (bool(origins) == f.exists()):
        return False
    if not origins:
        f.unlink(missing_ok=True)
        return True
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps({"version": 1, "origins": origins}))
    os.replace(tmp, f)
    return True


def storage_review(bid: str, apply: bool) -> list[dict]:
    f = _storage_file(bid)
    if not f.exists() or _backends.get(bid):
        return []
    out = []
    try:
        d = json.loads(f.read_text())
        ok = isinstance(d, dict) and isinstance(d.get("origins"), dict)
    except (OSError, ValueError):
        ok = False
    if not ok:
        if apply:
            f.unlink(missing_ok=True)
        return [{"check": "browser_storage", "problem": WORDS["storage_bad"], "evidence": str(f.name),
                 "fix": WORDS["storage_bad_fix"], "applied": apply}]
    try:
        mode = os.stat(f).st_mode & 0o777
    except OSError:
        mode = 0o600
    if mode & 0o077:
        if apply:
            os.chmod(f, 0o600)
        out.append({"check": "browser_storage", "problem": WORDS["storage_mode"], "evidence": oct(mode),
                    "fix": WORDS["storage_mode_fix"], "applied": apply})
    saved = storage_read(bid)
    sites = storage_sites(bid)
    gone = sorted(o for o in saved if not storage_origin_ok(o, sites))
    if gone:
        if apply:
            storage_write(bid, {o: v for o, v in saved.items() if o not in gone})
        out.append({"check": "browser_storage", "problem": WORDS["storage_gone"],
                    "evidence": ", ".join(gone[:STORAGE_ORIGINS_MAX]), "fix": WORDS["storage_gone_fix"],
                    "applied": apply})
    return out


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


EVAL_ITEMS = 1_000_000


def no_loops(v: Any) -> Any:
    path: set[int] = set()
    sizes: dict[int, float] = {}

    def size(x: Any, deep: int = 0) -> float:
        if not isinstance(x, (dict, list)):
            return 1
        if id(x) in path or deep > 200:
            return float("inf")
        if id(x) not in sizes:
            path.add(id(x))
            n = 1 + sum(size(y, deep + 1) for y in (x.values() if isinstance(x, dict) else x))
            path.discard(id(x))
            sizes[id(x)] = n
        return sizes[id(x)]

    seen: set[int] = set()

    def once(x: Any, deep: int = 0) -> Any:
        if not isinstance(x, (dict, list)):
            return x
        if id(x) in seen or deep > 50:
            return "(this object again)"
        seen.add(id(x))
        return {k: once(y, deep + 1) for k, y in x.items()} if isinstance(x, dict) else [once(y, deep + 1) for y in x]
    return once(v) if size(v) > EVAL_ITEMS else v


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


ACCOUNT_HOSTS = {"mail.google.com", "passwords.google.com", "myaccount.google.com", "takeout.google.com",
                 "drive.google.com", "photos.google.com", "contacts.google.com", "calendar.google.com",
                 "keep.google.com", "myactivity.google.com", "payments.google.com", "pay.google.com",
                 "admin.google.com", "console.cloud.google.com", "sheets.google.com", "slides.google.com",
                 "outlook.live.com", "outlook.office.com", "outlook.office365.com", "onedrive.live.com",
                 "account.live.com", "account.microsoft.com", "myaccount.microsoft.com", "mysignins.microsoft.com",
                 "portal.azure.com", "admin.microsoft.com",
                 "mail.yahoo.com", "www.icloud.com", "account.apple.com",
                 "chat.google.com", "voice.google.com", "messages.google.com", "gemini.google.com",
                 "tasks.google.com", "teams.microsoft.com", "teams.live.com", "www.office.com",
                 "m365.cloud.microsoft",
                 "outlook.cloud.microsoft", "teams.cloud.microsoft", "admin.cloud.microsoft", "entra.microsoft.com",
                 "admin.exchange.microsoft.com", "privacy.apple.com", "app.fastmail.com"}
ACCOUNT_SUFFIXES = (".sharepoint.com",)
ACCOUNT_PATHS = {"github.com": r"^/(settings|organizations/[^/]+/settings|[^/]+/[^/]+/settings)(/|$)",
                 "appleid.apple.com": r"^/account",
                 "login.yahoo.com": r"^/(myaccount|account/(security|personalinfo|preferences|activity|manage))(/|$)",
                 "docs.google.com": r"^/(((document|spreadsheets|presentation|forms|drawings)(/u/\d+)?/?)?$"
                                    r"|picker(/|$))",
                 "gist.github.com": r"^/(?!discover/?$)(?!([^/]+/)?([0-9a-f]{20,40}|[0-9]{1,12})"
                                    r"(/raw(/[^/]+){0,2}|/revisions|/[0-9a-f]{40}"
                                    r"|/archive/[0-9a-f]{7,40}\.(zip|tar\.gz)|\.(js|json))?/?$)",
                 "script.google.com": r"^/(?!macros/|a/macros/|a/[^/]+/macros/)"}
DEVELOPER_PAGES = {"console.cloud.google.com": r"^/", "portal.azure.com": r"^/", "entra.microsoft.com": r"^/",
                   "app.fastmail.com": r"^/(login|settings/security/tokens)(/|$)",
                   "github.com": r"^/(settings|organizations/[^/]+/settings)/"
                                 r"(developers|apps|applications|installations|tokens|personal-access-tokens)(/|$)"}
FRAME_ACCOUNT = {"docs.google.com": r"^/picker(/|$)", "drive.google.com": r"^/picker(/|$)"}
FRAME_EMBEDS = {"calendar.google.com": (r"^/calendar/((u|b)/\d+/)?(html)?embed/?$",
                                       r"(?i)^[^@\s/]+@group\.(v\.)?calendar\.google\.com$")}
FRAME_PUBLIC = {"calendar.google.com": r"^/calendar/((u|b)/\d+/)?appointments/schedules/[^/]+/?$"}
CONSENT_URLS = (r"^accounts\.google\.com/signin/oauth/(v2/)?(consent|consentsummary)",
                r"^accounts\.google\.com/o/oauth2/device",
                r"^(www\.)?google\.com/device",
                r"^github\.com/login/oauth/authorize",
                r"^github\.com/login/device",
                r"^github\.com/apps/[^/]+/installations",
                r"^login\.microsoftonline\.com/.*consent",
                r"^account\.live\.com/consent/update(/|$)",
                r"^login\.microsoftonline\.com/[^/]+/oauth2/(v2\.0/)?deviceauth",
                r"^(www\.)?microsoft\.com/([a-z]{2}-[a-z]{2}/)?devicelogin",
                r"^login\.microsoft\.com/device",
                r"^login\.live\.com/oauth20_remoteconnect")
CONSENT_TEXT = ((r"^appleid\.apple\.com/auth/authorize",
                 r"(?i)share my email|hide my email|do you want to (continue|sign in to)", True, "all"),
                (r"^login\.(microsoftonline\.com|live\.com)/",
                 r"(?i)permissions requested|let this app access|this app would like to|are you trying to sign in to"
                 r"|accept for your organi[sz]ation", False, "form"))
CONSENT_PROBE_JS = (
    "() => { const c = (window.$Config && typeof window.$Config === 'object') ? window.$Config : {};"
    " const vis = e => !!(e && e.getClientRects().length);"
    " const form = [...document.querySelectorAll('input, textarea')].some(e => vis(e) &&"
    " (e.tagName === 'TEXTAREA' || /^(|text|email|password|tel|number|search)$/i.test(e.getAttribute('type') || '')))"
    " || !!document.querySelector('#KmsiCheckboxField, input[name=\"DontShowAgain\"]');"
    " return {text: (document.body && document.body.innerText) || '',"
    " lang: (document.documentElement && document.documentElement.lang) || '', form: form,"
    " pgid: String(c.pgid || c.sPageId || ''), post: String(c.urlPost || '').split('?')[0]}; }")
ACCOUNT_CMDS = {"click", "mouse", "press", "key", "keys", "type", "eval", "drag", "wheel", "wait", *READ_CMDS,
                *browser_forms.ACTS}
GATE_EVENT_S = 3600
WORDS = {
    "click_matches": "{n} elements fit this selector, and one was pressed (`pressed`). Meant another? Name it more exactly: "
                     "its id, or text=…",
    "pay_ended": "this pay robot's run has ended: do nothing more — end your turn",
    "picture_none": "this selector matches no picture (an <img>, or something with one in it)",
    "picture_loading": "the page has not loaded this picture yet: scroll to it (`hcb browser scroll`), then save it",
    "picture_other": "the page shows another picture there now: run it again",
    "picture_gone": "the browser does not hold this picture's file any more: load the page again (`hcb browser reload`), "
                    "then save it at once",
    "picture_big": "the picture is larger than {mb} MB",
    "type_cut": "the field took only the first {n} of {all} characters: that is its limit. Type a shorter text, or in parts where it "
                "takes several",
    "handed_tab": "The page the robot asks you about is in front again. Look at it, then press once more.",
    "account_page": "refused: {host} is a provider's account page (the member's mail, files, calendar, code or "
                    "settings) — a robot never opens or reads one: go back (`hcb browser back`) or open another page; "
                    "for what it shows, ask the member (`hcb blocked --reason need_user`)",
    "provider_eval": "refused: {host} is a provider's sign-in or account host — a robot runs no script there (click, "
                     "type and read its pages instead)",
    "sso_exact": "refused: the field is on {host}, but “{name}” is typed only on {provider}'s sign-in page "
                 "({hosts}) — open the provider's sign-in from the site's “Sign in with {provider}” button",
    "gate_handoff": "browser handoff: refused — the page is Google's “Couldn't sign you in”, which refuses the member "
                    "too",
    "verify_closed": "the test browser is closed (it was idle, stuck or the app stopped)",
    "verify_no_business": "no such business to test for",
    "verify_no_kind": "no {kind} test browser here",
    "verify_net": "refused: {why} — the test browser opens public pages only",
    "verify_op": "the test browser has no step “{op}”",
    "verify_not_http": "the sign-in page's address must start with https://",
    "verify_no_element": "the step names no field or button",
    "verify_no_site": "a value is typed only with its own site to check it against",
    "verify_stuck": "the page did not answer the test browser for {held} — the app closed the test browser",
    "verify_cloud_connect": "the test browser in the cloud could not be reached",
    "gate_event": "browser: Google refused this business's browser (“Couldn't sign you in”) — robots cannot use 'Sign "
                  "in with Google' here; the Browser tab says what to do instead",
    "gate_event_member": "browser: Google refused the robot in Chrome on your computer (“Couldn't sign you in”) — it "
                         "accepts you there: the Browser tab says how to sign in without the robot",
    "storage_bad": "The browser's saved site storage (storage.json) cannot be read",
    "storage_bad_fix": "removed it — the browser keeps its own copy; the next save writes a new one",
    "storage_mode": "The browser's saved site storage (storage.json) is readable by other users of this machine",
    "storage_mode_fix": "made it readable by the app alone (0600)",
    "storage_gone": "The browser's saved site storage holds sites this business no longer has a login or sign-in steps "
                    "for",
    "storage_gone_fix": "dropped those sites from it",
}


def developer_page(url: str | None, access_site: str) -> bool:
    """One of DEVELOPER_PAGES, for the robot of an access job at that very company (`access_site`)."""
    from . import connect_oauth
    u = urllib.parse.urlsplit(str(url or ""))
    host = (u.hostname or "").rstrip(".").lower()
    return bool(access_site and host in DEVELOPER_PAGES and re.match(DEVELOPER_PAGES[host], u.path or "/")
                and connect_oauth.belongs(f"https://{host}/", access_site))


def account_page(url: str | None, access_site: str = "") -> str:
    try:
        u = urllib.parse.urlsplit(str(url or ""))
        host = (u.hostname or "").rstrip(".").lower()
    except ValueError:
        return ""
    if not host or u.scheme not in ("http", "https"):
        return ""
    if developer_page(url, access_site):
        return ""
    if host in ACCOUNT_HOSTS or host.endswith(ACCOUNT_SUFFIXES):
        return "" if _consent_rules(url)[1] else host
    rx = ACCOUNT_PATHS.get(host)
    return host if rx and re.match(rx, u.path or "/") and not _consent_rules(url)[1] else ""


def account_refused(msg: Any) -> str:
    pre, _, post = WORDS["account_page"].partition("{host}")
    m = re.search(re.escape(pre) + r"([a-z0-9.-]+)" + re.escape(post[:40]), str(msg or ""))
    return m.group(1) if m else ""


def _embed_src(s: str) -> str:
    s = str(s or "").strip()
    if "@" in s or not re.fullmatch(r"[A-Za-z0-9+/_=-]{8,400}", s):
        return s
    raw = s.rstrip("=")
    for alt in (raw, raw.replace("-", "+").replace("_", "/")):
        try:
            got = base64.b64decode(alt + "=" * (-len(alt) % 4), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if "@" in got and got.isprintable():
            return got.strip()
    return s


def frame_account(url: str | None) -> str:
    try:
        u = urllib.parse.urlsplit(str(url or ""))
        host = (u.hostname or "").rstrip(".").lower()
    except ValueError:
        return ""
    if not host or u.scheme not in ("http", "https"):
        return ""
    if (pub := FRAME_PUBLIC.get(host)) and re.match(pub, u.path or "/"):
        return ""
    if host in FRAME_EMBEDS:
        path_rx, src_rx = FRAME_EMBEDS[host]
        srcs = [_embed_src(s) for s in urllib.parse.parse_qs(u.query or "", keep_blank_values=True).get("src") or []]
        if not (re.match(path_rx, u.path or "/") and srcs):
            return host
        return "" if all(re.match(src_rx, s) for s in srcs) else host
    rx = FRAME_ACCOUNT.get(host)
    return host if rx and re.match(rx, u.path or "/") else ""


def page_account(pg, access_site: str = "") -> str:
    try:
        if h := account_page(pg.url, access_site):
            return h
        for fr in pg.frames:
            if h := frame_account(fr.url):
                return h
    except Exception:
        return account_page(getattr(pg, "url", ""), access_site)
    return ""


def provider_host(url: str | None) -> str:
    try:
        u = urllib.parse.urlsplit(str(url or ""))
        host = (u.hostname or "").rstrip(".").lower()
    except ValueError:
        return ""
    if not host or u.scheme not in ("http", "https"):
        return ""
    if host in ACCOUNT_PATHS or host.endswith(ACCOUNT_SUFFIXES):
        return host
    from . import vault
    return host if any(host in hosts for hosts in vault.SSO_HOSTS.values()) else ""


def _consent_rules(url: str | None) -> tuple[str, bool, list[tuple[str, bool, str]]]:
    try:
        u = urllib.parse.urlsplit(str(url or ""))
        host = (u.hostname or "").rstrip(".").lower()
    except ValueError:
        return "", False, []
    if not host or u.scheme not in ("http", "https"):
        return "", False, []
    hp = f"{host}{u.path or '/'}"
    if any(re.match(rx, hp, re.I) for rx in CONSENT_URLS):
        return host, True, []
    texts = [(r[1], bool(r[2]) if len(r) > 2 else True, str(r[3] or "") if len(r) > 3 else "")
             for r in CONSENT_TEXT if re.match(r[0], hp, re.I)]
    return (host, False, texts) if texts else ("", False, [])


def consent_url(url: str | None) -> str:
    """The provider host of an address that is (CONSENT_URLS) or may be (CONSENT_TEXT: by its text, consent_page) a consent screen, or ''."""
    return _consent_rules(url)[0]


def consent_page(url: str | None, text: Any = None) -> str:
    host, by_url, texts = _consent_rules(url)
    if not host or by_url:
        return host
    try:
        t = text() if callable(text) else text
    except Exception:
        return host if any(closed for _trx, closed, _en in texts) else ""
    return host if t is None or _consent_shown(t, texts) else ""


def _consent_shown(t: Any, texts: list[tuple[str, bool, str]]) -> bool:
    """A read page shows a consent: `t` its text, or CONSENT_PROBE_JS's read ({text, lang, form, pgid, post})."""
    if not isinstance(t, dict):
        return any(re.search(trx, str(t)) for trx, _closed, _en in texts)
    body = str(t.get("text") or "")
    if any(re.search(trx, body) for trx, _closed, _en in texts):
        return True
    modes = {en for _trx, _closed, en in texts if en}
    if not modes:
        return False
    if "form" in modes and (re.search(r"consent", str(t.get("pgid") or ""), re.I)
                            or re.search(r"/consent(/|$)", str(t.get("post") or ""), re.I)):
        return True
    if not body.strip():
        return False
    if re.match(r"en([-_]|$)", str(t.get("lang") or "").strip(), re.I):
        return False
    return "all" in modes or not t.get("form")


def consent_probe(fr: Any) -> dict:
    """The app's own read of a page or frame for consent_page (CONSENT_PROBE_JS) — raises when it cannot be read."""
    v = fr.evaluate(CONSENT_PROBE_JS)
    if not isinstance(v, dict):
        raise ValueError("unreadable page")
    return v



_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
_aborts: dict[str, list[str]] = {}


def pay_mode(bid: str, state: dict | None) -> None:
    with _pay_lock:
        if state is None:
            _pay_mode.pop(bid, None)
            return
        over = _pay_ended.get(bid)
        if over and over["run_id"] == state.get("run_id"):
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
        _pay_ended[bid] = {"run_id": run_id, "host": pm.get("host"), "pay_rx": pm["pay_rx"], "live": True}
        return {"posted": pm.get("posted"), "ok": pm.get("ok")}


def _pay_over(bid: str, run_id: str | None) -> bool:
    """A robot's or the member's command is about to run on this business's browser (the worker): True when it is the ended pay robot's own (never run)."""
    with _pay_lock:
        over = _pay_ended.get(bid)
        if not over:
            return False
        if run_id and run_id == over["run_id"]:
            return True
        over["live"] = False
        return False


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
    parts = [rf"^[a-z][a-z0-9+.-]*://(?:[^/?#@]*@)?(?:[^/?#:@]*\.)?(?:{hosts})(?::\d+)?(?:[/?#]|$)"] if hosts else []
    sg = _site_guard.get(bid)
    if sg:
        parts.append(sg["js"])
    return re.compile("|".join(f"(?:{p})" for p in parts) if parts else r"(?!x)x", re.I)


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


def _pay_cmd(bid: str) -> bool:
    """The worker still runs a pay robot's own command on this browser (its run ended or not): what the page sends meanwhile is that robot's, also when the member took the browser while its click waited."""
    d = _doing
    run = d.get("run") if d.get("bid") == bid else None
    return bool(run) and run in ((_pay_mode.get(bid) or {}).get("run_id"), (_pay_ended.get(bid) or {}).get("run_id"))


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
    if "auth" in form or _one(form, "password") or _one(form, "email"):
        return "it is the page's register-or-log-in form (the robot logs in on the login page only)"
    ok = pm.get("ok") or {}
    if not ok and pm.get("stale"):
        return f"the cart may have changed since the app's pay check ({pm['stale']}) — nothing was paid"
    if not ok or time.time() - float(ok.get("at") or 0) > PAY_CHECK_TTL_S:
        return f"no pay check of this cart in the last {PAY_CHECK_TTL_S} s (`hcb trade pay-check`)"
    if path.rstrip("/") != str(ok.get("path") or "") + "/pay":
        return "it pays another cart than the one the app checked"
    return None


def _login_refusal(pm: dict, body: str) -> str | None:
    """Why the pay robot's POST to the site's login page is aborted (A3: the Vault's account), or None."""
    form = _fields(body)
    want = str(pm.get("user") or "").strip().lower()
    got = (_one(form, "email") or _one(form, "username")).lower()
    if not want:
        return "the Vault login has no username: the app cannot tell which account it logs in to"
    if got != want:
        return "it logs in to another account than the Vault login's"
    return None


def _plain_path(path: str) -> str:
    return re.sub(r"/{2,}", "/", urllib.parse.unquote(path)).rstrip("/") or "/"


def _tab_nav(request: Any) -> bool:
    """A request that takes a whole tab to another page — not one of a frame in it (a CAPTCHA's)."""
    if not request.is_navigation_request():
        return False
    try:
        return request.frame.parent_frame is None
    except Exception:
        return True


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
        if not near_site(host, pm.get("host")):
            return f"a page off {pm.get('host')} ({host})" if nav else None
        if method in _SAFE_METHODS:
            return None
        if pm.get("login_path") and path.rstrip("/") == str(pm["login_path"]).rstrip("/"):
            return _login_refusal(pm, body)
        if pm["pay_rx"].search(_plain_path(path)):
            why = _pay_post_refusal(pm, body, path)
            if why is None:
                pm["posted"] = {"at": time.time(), "path": path}
            return why
        if pm.get("other_pay_re") and re.search(pm["other_pay_re"], _plain_path(path)):
            return f"it pays something else than the cart the app checked ({path})"
        return None
    over = _pay_ended.get(bid)
    if over and over["live"] and method not in _SAFE_METHODS and near_site(host, over["host"]) and \
            over["pay_rx"].search(_plain_path(path)):
        return "the pay robot's run had ended: its pay form was not sent"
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
            if (not _human(bid) or _pay_cmd(bid)) and _robots_request(bid, request):
                method = str(request.method or "GET").upper()
                body = (request.post_data_buffer or b"").decode("utf-8", "replace") if method not in _SAFE_METHODS \
                    else ""
                nav = _tab_nav(request)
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
    _close_probes("retired")
    return True


def _probe_end(p: dict | None) -> bool:
    """Close one verify browser (its context, then its own Chromium — a local one's temporary profile goes with it; a cloud one's session is stopped by its own `stop`)."""
    if not p:
        return False
    for step in (lambda: p["ctx"].close(), lambda: p["browser"].close(), lambda: p["stop"]() if p.get("stop") else None):
        try:
            step()
        except Exception:
            pass
    return True


def _close_probes(why: str = "") -> int:
    """Every verify browser closed (shutdown, the worker retiring)."""
    n = 0
    for b_ in list(probes):
        n += _probe_end(probes.pop(b_, None))
    if n and why:
        print(f"[browser] {n} verify browser(s) closed ({why})", flush=True)
    return n



def _mark(bid: str | None, cmd: str = "", run: str | None = None) -> int:
    """The worker starts a piece of work on one business's browser (a command, a close, its upkeep) — or, None, ends it: what the watchdog sees, and since when."""
    global _doing
    n = next(_marks)
    _doing = {"bid": bid, "cmd": cmd, "run": run, "since": time.time(), "n": n, "t": threading.get_ident()} if bid else {}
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


def _chromium(bid: str, tag: str | None = None) -> tuple[list[int], dict[int, str]]:
    if tag is not None:
        udd = re.compile(r"(?:^|\s)" + re.escape(f"{VERIFY_FLAG}={tag}") + r"(?:\s|$)")
    else:
        d = config.HOME / "browser" / bid
        udd = re.compile(r"(?:^|\s)--user-data-dir=(?:" + "|".join(re.escape(h) for h in {str(d), os.path.realpath(d)})
                         + r")(?:/[^/\s]+)?(?:\s|$)")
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
    probe = probes.get(bid[:-len(VERIFY_KEY)]) if str(bid).endswith(VERIFY_KEY) else None
    if str(bid).endswith(VERIFY_KEY):
        b = {"kind": (probe or {}).get("kind") or "local", "sid": (probe or {}).get("sid")}
    else:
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
        if str(bid).endswith(VERIFY_KEY):
            roots, desc = _chromium(bid, tag=(probe or {}).get("tag") or "-none-")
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
    if first and bid != "_global" and not str(bid).endswith(VERIFY_KEY):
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
    access_now = [""]
    cmd_now = [""]
    based: dict[str, tuple[Any, Any]] = {}
    pages: dict[str, Any] = {}
    casts: dict[str, tuple[Any, Any]] = {}
    titles: dict[str, str] = {}
    last = {"title": 0.0, "sweep": 0.0, "persist": 0.0, "active": time.time(),
            "storage": time.time()}
    written: dict[str, tuple] = {}
    restoring: set[str] = set()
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
    agent_quiet: dict[str, float] = {}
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
    run_tab: dict[str, dict[str, Any]] = {}
    tab_by: dict[str, str] = {}
    returns: dict[str, browser_access.Return] = {}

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

    def claimed(bid: str, p, but: str | None) -> bool:
        """Another robot that is still at work, not run `but`, works in tab `p`."""
        rids = {r for r, q in (run_tab.get(bid) or {}).items() if q is p and r != but}
        return bool(rids) and robot_used(bid, ROBOT_USE_KEEP_S, skip=lambda r: r not in rids)

    def own_tab(bid: str, cmd: str, rid: str | None) -> None:
        cur = pages.get(bid)
        if not rid or bid not in contexts or bid in _pay_mode or cur is None:
            return
        mine, by = run_tab.setdefault(bid, {}), tab_by.get(bid)
        own = mine.get(rid)
        if by and by != rid:
            _shared.add(bid)
            mine[by] = cur
            if own is not None and own.is_closed():
                own = opener_of(bid, own)
                if own is None and claimed(bid, cur, rid):
                    pages[bid] = mine[rid] = new_page(bid)
                    tab_by[bid] = rid
                    tab_closed(bid, None, False)
                    return
            if own is not None and own is not cur and ours(bid, own):
                pages[bid] = own
                track(bid, own)
                front(bid, own)
        if cmd == "open" and claimed(bid, pages[bid], rid):
            free = None if pinned(bid) else next((p for p in mine.values() if not p.is_closed() and ours(bid, p) and
                                                  not claimed(bid, p, None)), None)
            pages[bid] = free or new_page(bid)
            mine[rid] = pages[bid]
        tab_by[bid] = rid

    def keep_tab(bid: str, cmd: str, rid: str | None) -> None:
        """After a robot's command: the tab it is in now is its own, unless another one works there and it only looked."""
        p, mine = pages.get(bid), run_tab.setdefault(bid, {})
        if not rid or p is None or bid not in contexts:
            return
        for r in [r for r, q in mine.items() if r != rid and q.is_closed() and opener_of(bid, q) is None and not robot_used(
                bid, ROBOT_USE_KEEP_S, skip=lambda x, r=r: x != r)]:
            mine.pop(r)
        if mine.get(rid) is p or cmd in ("tab", "tab_new") or not claimed(bid, p, rid):
            mine[rid] = p
            tab_by[bid] = rid
        else:
            tab_by[bid] = next((r for r, q in mine.items() if q is p), rid)

    def asked_tab(bid: str, cmd: str) -> None:
        """Before the member's command, or a look at the page for them: the tab of the robot that handed it over."""
        p = (run_tab.get(bid) or {}).get(_handed_by.get(bid) or "")
        cur = pages.get(bid)
        if p is None or p is cur or p.is_closed() or bid not in contexts or not ours(bid, p) or \
                tab_by.get(bid) == _handed_by.get(bid):
            return
        if by := tab_by.get(bid):
            run_tab[bid][by] = cur
        pages[bid], tab_by[bid] = p, _handed_by[bid]
        front(bid, p)
        if cmd in BLIND_CMDS:
            raise Temporary(WORDS["handed_tab"])

    def follow(bid: str, p) -> None:
        if bid in restoring:
            return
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
        try:
            gate_note(bid, p.url, run_id=run_now[0])
        except Exception:
            pass
        if bid in recording:
            rec_popup(bid, p)

    def on_nav(bid: str, p, fr) -> None:
        try:
            if fr is p.main_frame:
                gate_note(bid, fr.url, run_id=run_now[0], current=pages.get(bid) is p)
                if bid in recording:
                    rec_nav(bid, p, fr.url)
        except Exception:
            pass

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
        if bid != BOT_BID:
            try:
                p.on("framenavigated", lambda fr, bid=bid, p=p: on_nav(bid, p, fr))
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
        if bid in recording:
            rec_closed(bid, p)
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
                try:
                    gate_note(bid, nxt.url, run_id=run_now[0])
                except Exception:
                    pass
            else:
                pages.pop(bid, None)
                _gate_on.pop(bid, None)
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
        _rec_drop(bid)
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
            opts["locale"] = LOCALE
            ctx = pw.chromium.launch_persistent_context(str(d), headless=True, args=list(LAUNCH_ARGS), **opts)
            note_launched(ctx, opts["user_agent"])
            kinds[bid] = {"kind": "local", "why": why, "rung": "local", "touch": mobile, "mobile": mobile}
        if bid in stuck_closed and kinds[bid]["kind"] != cloud_browser.MEMBER:
            stuck_closed.discard(bid)
            drop_restored(bid, ctx)
        if bid in (BOT_BID,):
            ctx.route("**/*", net_route(bid))
            guarded_net.add(bid)
        restore_storage(bid, ctx)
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
        if _covered(bid):
            cast_stop(bid)
            return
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
            if _covered(bid):
                return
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
        if _covered(bid) and not chrome_blank(bid, pg):
            vw = size_of(bid, pg)
            try:
                jpeg = forms.shoot(pg, marks_of(bid, {}), [{"type": "jpeg", "quality": JPEG_QUALITY}])[0]
            except Exception:
                jpeg = browser_access.black(vw["width"], vw["height"])
            titles[bid] = title_of(pg, bid)
            f = _publish(bid, jpeg, vw["width"], vw["height"], pg.url, titles[bid], "covered")
            return {k: v for k, v in f.items() if k != "jpeg"}
        if chrome_blank(bid, pg):
            vw, (jpeg,) = blank_view(bid, pg, ({"format": "jpeg", "quality": JPEG_QUALITY},))
        else:
            vw = size_of(bid, pg)
            jpeg = None
        titles[bid] = title_of(pg, bid)
        f = _publish(bid, jpeg or pg.screenshot(type="jpeg", quality=JPEG_QUALITY), vw["width"], vw["height"],
                     pg.url, titles[bid], "covered" if jpeg and _covered(bid) else "screenshot")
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

    def on_blank(bid: str, ctx, o: str, js: str, arg: Any) -> Any:
        mark = secrets.token_hex(12)
        body = f'<!doctype html><html><head><meta name="hcb-restore" content="{mark}"></head><body></body></html>'

        def handle(route, request) -> None:
            try:
                if storage_origin(request.url) == o and request.is_navigation_request():
                    route.fulfill(status=200, body=body, headers={
                        "Content-Type": "text/html; charset=utf-8",
                        "Content-Security-Policy": "default-src 'none'; script-src 'none'",
                        "Cache-Control": "no-store"})
                else:
                    route.abort("blockedbyclient")
            except Exception:
                pass

        pg = None
        try:
            restoring.add(bid)
            pg = ctx.new_page()
            cdp = ctx.new_cdp_session(pg)
            cdp.send("Network.enable")
            cdp.send("Network.setBypassServiceWorker", {"bypass": True})
            pg.route("**/*", handle)
            pg.goto(o + "/", wait_until="domcontentloaded", timeout=STORAGE_RESTORE_MS)
            return pg.main_frame.evaluate(js, [arg, mark])
        finally:
            if pg is not None:
                try:
                    pg.close()
                except Exception:
                    pass
            restoring.discard(bid)

    def save_storage(bid: str, full: bool = False) -> None:
        ctx = contexts.get(bid)
        if ctx is None or bid in _forgotten or cloud_dead(bid) or not storage_kind_ok(bid, kinds.get(bid)):
            return
        try:
            sites = storage_sites(bid)
            old = storage_read(bid)
            if not sites and not old:
                return
            got: dict[str, dict] = {}
            for p in list(ctx.pages):
                if p.is_closed():
                    continue
                o = storage_origin(p.url)
                if not o or o in got or not storage_origin_ok(o, sites):
                    continue
                try:
                    h = p.main_frame.wait_for_function(STORAGE_READ_JS, polling=100, timeout=STORAGE_READ_MS)
                    try:
                        v = h.json_value()
                    finally:
                        h.dispose()
                except Exception:
                    continue
                if isinstance(v, list) and len(v) == 2 and v[0] == o and isinstance(v[1], dict):
                    got[o] = {str(k): str(x) for k, x in v[1].items()}
            if full:
                unrestored = {o for o, how in (_storage_log.get(bid) or {}).items() if how in ("failed", "not_blank")}
                for o in [o for o in old if o not in got and o not in unrestored and
                          storage_origin_ok(o, sites)][:STORAGE_ORIGINS_MAX]:
                    try:
                        v = on_blank(bid, ctx, o, STORAGE_PEEK_JS, None)
                    except Exception:
                        continue
                    if isinstance(v, dict):
                        got[o] = {str(k): str(x) for k, x in v.items()}
            storage_write(bid, storage_pack(old, got, sites, time.time()))
        except Exception as e:
            print(f"[browser] local storage not saved for {bid}: {type(e).__name__}", flush=True)

    def restore_storage(bid: str, ctx) -> None:
        _storage_log.pop(bid, None)
        if not storage_kind_ok(bid, kinds.get(bid)) or not _storage_file(bid).exists():
            return
        try:
            sites = storage_sites(bid)
            saved = storage_read(bid)
        except Exception as e:
            print(f"[browser] local storage not restored for {bid}: {type(e).__name__}", flush=True)
            return
        todo = sorted(((o, v) for o, v in saved.items() if storage_origin_ok(o, sites)),
                      key=lambda x: -x[1]["at"])[:STORAGE_ORIGINS_MAX]
        log: dict[str, str] = {}
        for o, v in todo:
            try:
                log[o] = str(on_blank(bid, ctx, o, STORAGE_SET_JS, v["items"]))
            except Exception as e:
                log[o] = "failed"
                print(f"[browser] local storage of one site not restored for {bid}: {type(e).__name__}", flush=True)
        _storage_log[bid] = log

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
        on = bid in _pay_mode or _pay_cmd(bid)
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
        if cmd in ("click", "mouse", "press", "key", "keys", "type", "eval", "drag", *browser_forms.ACTS):
            h_ = host_of(pg.url)
            if payment_host(h_):
                raise ValueError(f"refused: the page is a payment processor's ({h_}) — a robot never acts on one (a "
                                 "payment is the member's): go back or open another page, or tell the member")

    def provider_guard(bid: str, cmd: str) -> None:
        pg = pages.get(bid)
        if pg is None or pg.is_closed():
            return
        url = pg.url
        if cmd in ACCOUNT_CMDS and (h_ := page_account(pg, access_now[0])):
            raise ValueError(WORDS["account_page"].format(host=h_))
        if cmd == "eval" and (h_ := provider_host(url)):
            raise ValueError(WORDS["provider_eval"].format(host=h_))

    def uncovered(pg, el) -> bool:
        """A notice over the sign-in's button is taken away first (browser_forms.clear_way)."""
        try:
            return browser_forms.clear_way(pg, el)
        except Exception:
            return True

    def push(el, free: bool, timeout: int) -> None:
        """The sign-in's own button pressed."""
        if free:
            el.click(timeout=timeout)
        else:
            el.dispatch_event("click")

    def pressed(pg, sel: str, el, a: dict) -> dict:
        try:
            said = str(el.evaluate("e => (e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '')"
                                   ".replace(/\\s+/g, ' ').trim().slice(0, 480)") if el.evaluate(
                "e => !/^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) || /^(submit|button|reset)$/i.test(e.type || '')") else "")
            n = len(pg.query_selector_all(sel))
        except Exception:
            return {}
        said = browser_forms.hide_of(a).cut(said, 80, 480) if said else ""
        return {**({"pressed": said} if said else {}), **({"matches": n, "note": WORDS["click_matches"].format(n=n)} if n > 1 else {})}

    def by_words(pg, sel: str, el):
        """What `text=WORDS` means when several things on the page hold these words: the visible button or link that says exactly them, before a hint that only mentions them."""
        if not sel.startswith("text="):
            return el
        try:
            for x in pg.query_selector_all(sel)[:50]:
                if x.is_visible() and x.evaluate(
                        "(e, t) => { const c = e.closest('a,button,summary,label,input,[role=button],[role=link],[role=tab],"
                        "[role=menuitem],[role=option],[onclick]'), n = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();"
                        " return !!c && n(c.innerText || c.value) === n(t); }", sel[5:].strip().strip("\"'")):
                    return x
        except Exception:
            pass
        return el

    def marks_of(bid: str, a: dict) -> browser_access.Marks | None:
        m = _marked.get(bid)
        if a.get("marks"):
            from . import connections
            if not connections.offered():
                raise ValueError(browser_access.words("off"))
            if m is None:
                m = _marked[bid] = browser_access.Marks()
                cast_stop(bid)
            m.used = time.time()
        elif m is not None and bid not in contexts and time.time() - m.used > ACCESS_IDLE_S:
            _marked.pop(bid, None)
            return None
        if m is not None:
            m.way, m.dots = forms._way, not on_member(bid)
            if a.get("mask"):
                m.mask = browser_forms.Hide(a["mask"])
        return m

    def closed_guard(bid: str, cmd: str, a: dict, res: Any = None) -> Any:
        from . import connections
        if not connections.offered() or not (at := connections.closed_pages(bid)):
            return res
        pg = pages.get(bid) if bid in contexts else None
        live = pg is not None and not pg.is_closed()
        if res is None:
            urls = [a.get("url")] if cmd in ("open", "tab_new") else \
                [f.url for f in pg.frames] if live and (cmd in ACCOUNT_CMDS or cmd == "nav" and a.get("op") == "reload") else []
        elif cmd == "tabs" and isinstance(res, dict):
            return {**res, "tabs": [{**t, "url": f"https://{host_of(t.get('url'))}/", "title": ""}
                                    if browser_access.closed(t.get("url"), at) else t for t in res.get("tabs") or []]}
        else:
            urls = [pg.url] if live and cmd not in ("page_url", "close") else []
        for u in urls:
            if said := browser_access.closed(u, at):
                raise ValueError(said)
        return res

    def no_downloads(bid: str, m: browser_access.Marks) -> None:
        """An access job's browser saves no file: a key would lie on a disk."""
        ctx = contexts.get(bid)
        if ctx is None or m.quiet is ctx or on_member(bid):
            return
        try:
            cdp = ctx.browser.new_browser_cdp_session()
            try:
                cdp.send("Browser.setDownloadBehavior", {"behavior": "deny"})
            finally:
                cdp.detach()
        except Exception as e:
            raise ValueError(browser_access.words("no_quiet")) from e
        m.quiet = ctx

    def target_of(p) -> str:
        """A page's target id: its main frame's."""
        cdp = p.context.new_cdp_session(p)
        try:
            return str(cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"])
        finally:
            cdp.detach()

    def blank_page(bid: str, pg) -> None:
        """The page on a blank one with nothing to go back to; and nothing of its site's answers in the browser's cache on the disk (the member's own browser keeps its cache)."""
        pg.goto("about:blank", wait_until="commit", timeout=10000)
        cdp = pg.context.new_cdp_session(pg)
        try:
            cdp.send("Page.resetNavigationHistory")
            if not on_member(bid):
                cdp.send("Network.clearBrowserCache")
        finally:
            cdp.detach()

    def access_over(bid: str) -> None:
        try:
            live = live_pages(bid)
            for p in live[1:]:
                p.close()
            if live:
                pages[bid] = live[0]
                blank_page(bid, live[0])
        except Exception as e:
            print(f"[browser] {bid}: an access job's page did not close: {type(e).__name__}", flush=True)

    def leave_return(bid: str) -> None:
        """An approval's answer was caught: its page is left — the tabs opened from it closed, itself on a blank page with nothing to go back to —, so its address stands in no tab, no title and no history."""
        r = returns[bid]
        r.left = True
        ids, root, others = r.family(), None, []
        for p in live_pages(bid) if bid in contexts else []:
            try:
                tid = target_of(p)
            except Exception:
                continue
            if tid == r.root:
                root = p
            elif tid in ids:
                others.append(p)
        if root is not None:
            pages[bid] = root
        for p in others:
            try:
                p.close()
            except Exception:
                pass
        if root is not None:
            try:
                blank_page(bid, root)
            except Exception as e:
                print(f"[browser] {bid}: an approval's page was closed: {type(e).__name__}", flush=True)
                pages[bid] = new_page(bid)
                root.close()
        closed_cur.pop(bid, None)
        titles.pop(bid, None)
        note_stack(bid)
        remember(bid)

    def access_after(bid: str, m: browser_access.Marks, cmd: str, res: Any) -> Any:
        """After a command of an access job: the page of a caught answer left, the clipboard emptied, the page looked through again."""
        r, pg = returns.get(bid), pages.get(bid)
        if r is not None and not r.left:
            leave_return(bid)
            return {**res, "returned": True} if isinstance(res, dict) else res
        if pg is None or pg.is_closed() or chrome_blank(bid, pg) or cmd in ("tabs", "page_url", "expect_return", "end_return"):
            return res
        if cmd in browser_access.PRESSES and not on_member(bid):
            try:
                pg.evaluate(browser_access.EMPTY_JS)
            except Exception:
                pass
        m.look(pg)
        return m.told(cmd, res)

    def mark_read(bid: str, pg, a: dict) -> dict:
        m, W = a["_marks"], browser_access.words
        hosts = [str(h).strip().lower() for h in a.get("hosts") or [] if str(h or "").strip()]
        if not hosts:
            raise ValueError(W("no_hosts"))

        def here(u: str, key: str = "read_host", **kw: Any) -> str:
            h = host_of(u)
            if not any(same_site(h, x) for x in hosts):
                raise ValueError(W(key, host=h or "another site", **kw))
            return f"{h}{urllib.parse.urlsplit(u).path}"

        m.look(pg)
        if a.get("download"):
            return read_file(bid, pg, m, m.find(a["download"]), here)
        if a.get("n") is not None:
            got = m.now.get(int(a["n"])) or m.named.get(int(a["n"]))
            if got is None:
                raise ValueError(W("value_gone", n=int(a["n"])))
            v, url = got["v"], here(got["url"], "value_host", n=int(a["n"]))
        else:
            sel = m.find(a.get("selector") or "")

            def read(el: Any) -> dict:
                return {**el.evaluate(browser_forms.READ_JS), "href": el.evaluate("e => String(e.ownerDocument.location.href)"),
                        "field": el.evaluate("e => /^(INPUT|TEXTAREA)$/.test(e.tagName)")}
            got = forms._find(pg, sel, read)
            url, v = here(got["href"]), got["v"].strip()
            if got["type"] == "password" and on_member(bid):
                raise ValueError(W("read_member"))
            inside = {n: x["v"] for n, x in m.now.items() if any(r.search(v) for r in m.known[x["v"]]["rx"])}
            if not v:
                raise ValueError(W("read_none"))
            if not got["field"] and inside:
                if len(inside) > 1:
                    raise ValueError(W("read_several", values=", ".join(f"value {n}" for n in sorted(inside))))
                v = next(iter(inside.values()))
            elif not got["field"] and re.search(r"\s", v):
                one = re.fullmatch(r"[^:\n]{1,60}:\s*(\S+)", v)
                if not one:
                    raise ValueError(W("read_words"))
                v = one.group(1)
        if len(v) > browser_forms.VALUE_MAX:
            raise browser_forms.refuse("read_long", n=len(v))
        if v not in m.ids and len(v) >= browser_forms.MASK_MIN:
            m.mark(v)
        label = (m.known.get(v) or {}).get("label") or next((e["label"] for e in m.named.values() if e["v"] == v), "")
        return {"value": v, "label": label, "length": len(v), "url": url}

    def read_file(bid: str, pg, m: browser_access.Marks, sel: str, here: Any) -> dict:
        W = browser_access.words
        if on_member(bid):
            raise ValueError(W("download_member"))
        el = forms._find(pg, sel, lambda e: e)
        fr = el.owner_frame() or pg.main_frame
        here(fr.url)
        got: dict[str, Any] = {}
        cdp = pg.context.new_cdp_session(pg)

        def arrived(ev: dict) -> None:
            rid, head = ev["requestId"], {h["name"].lower(): h["value"] for h in ev.get("responseHeaders") or []}
            kind = head.get("content-type", "").lower()
            page = kind.startswith(("text/html", "application/xhtml")) and "attachment" not in head.get("content-disposition", "").lower()
            try:
                if ev.get("responseStatusCode") in (301, 302, 303, 307, 308) or page or got:
                    cdp.send("Fetch.continueRequest", {"requestId": rid})
                    return
                got.update(url=ev["request"]["url"], kind=kind, size=int(head.get("content-length") or 0))
                if got["size"] <= browser_access.DOWNLOAD_MAX:
                    b = cdp.send("Fetch.getResponseBody", {"requestId": rid})
                    raw = base64.b64decode(b["body"]) if b.get("base64Encoded") else b["body"].encode()
                    got.update(size=len(raw), raw=raw)
                cdp.send("Fetch.failRequest", {"requestId": rid, "errorReason": "Aborted"})
            except Exception:
                pass

        cdp.on("Fetch.requestPaused", arrived)
        try:
            cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"}]})
            fr.evaluate(browser_access.CATCH_JS)
            name = el.evaluate("e => (e.innerText || e.getAttribute('aria-label') || e.value || '').trim().slice(0, 120)")
            el.click(timeout=15000)
            end = time.time() + browser_access.DOWNLOAD_S
            while not got and time.time() < end:
                pg.wait_for_timeout(100)
                try:
                    f = fr.evaluate("() => window.__hcb_file || null")
                except Exception:
                    continue
                if f and f.get("href"):
                    here(f["href"])
                    f = fr.evaluate(browser_access.FETCH_JS, f["href"])
                    if f["ok"]:
                        got.update(url=f["url"], kind=f["kind"], size=f["size"], raw=(f["text"] or "").encode())
                    break
                if f and f.get("size"):
                    got.update(url=fr.url, kind=f["kind"], size=f["size"], raw=None if f["text"] is None else f["text"].encode())
                    if f["text"] is None and f["size"] <= browser_access.DOWNLOAD_MAX:
                        got.clear()
        finally:
            try:
                fr.evaluate("() => window.__hcb_undo && window.__hcb_undo()")
            except Exception:
                pass
            cdp.detach()
        if not got:
            raise ValueError(W("download_none"))
        url = here(got["url"])
        if got["size"] > browser_access.DOWNLOAD_MAX:
            raise ValueError(W("download_big", kb=browser_access.DOWNLOAD_MAX // 1024))
        try:
            text = (got.get("raw") or b"").decode("utf-8-sig")
        except UnicodeDecodeError:
            text = ""
        if not text.strip() or re.search(r"[\x00-\x08\x0e-\x1f]", text) or \
                got["kind"].startswith(("image/", "text/html", "application/pdf")):
            raise ValueError(W("download_kind"))
        for f in browser_access.judge([{"t": x, "c": 1} for x in text.splitlines()])[0]:
            m.mark(f["v"], f["label"])
        return {"value": text, "label": m.text(name), "length": len(text), "url": url}

    def click_checked(bid: str, pg, sel: str, a: dict) -> dict:
        for n in range(3):
            el = by_words(pg, sel, pg.wait_for_selector(sel, state="visible", timeout=15000))
            provider_guard(bid, "click")
            try:
                forms.rule_click(pg, a, el)
                free = True
                if a.get("signs_in"):
                    free = uncovered(pg, el)
                    provider_guard(bid, "click")
                what = pressed(pg, sel, el, a)
                settled(pg, lambda: push(el, free, 15000))
                return what
            except Exception as e:
                if n < 2 and "not attached" in str(e):
                    continue
                raise

    def provider_after(bid: str, cmd: str, res: Any) -> Any:
        pg = pages.get(bid)
        if pg is None or pg.is_closed():
            return res
        url = pg.url
        if cmd == "tabs" and isinstance(res, dict):
            tabs_ = []
            for t in res.get("tabs") or []:
                h_ = account_page(t.get("url"), access_now[0])
                tabs_.append({**t, "url": f"https://{h_}/", "title": ""} if h_ else t)
            res = {**res, "tabs": tabs_}
        elif cmd != "page_url" and (h_ := page_account(pg, access_now[0])):
            raise ValueError(WORDS["account_page"].format(host=h_))
        if isinstance(res, dict) and gate_note(bid, url, run_id=run_now[0]):
            res = {**res, "gate": "google"}
        return res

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
              end_link: bool = True, storage: bool = True) -> bool:
        cast_stop(bid)
        over = bid in _marked and (why in ("closed", "deleted", "shutdown") or
                                   why == "idle" and time.time() - _marked[bid].used > ACCESS_IDLE_S)
        if over and bid in contexts and not cloud_dead(bid):
            access_over(bid)
        guarded = bid in routed or bid in based or bid in _pay_mode
        routed.pop(bid, None)
        based.pop(bid, None)
        if bid in contexts and on_member(bid):
            leave(bid, why)
        if bid in contexts:
            if keep_session:
                save_session(bid)
                if storage:
                    save_storage(bid, full=True)
            ctx = contexts.pop(bid)
            k = kinds.get(bid) or {}
            if k.get("kind") == "cloud":
                if ((guarded or bid in returns) and not k.get("dead")) or sync_stop:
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
        run_tab.pop(bid, None)
        tab_by.pop(bid, None)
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
        if over:
            _marked.pop(bid, None)
            _parked.pop(bid, None)
            for at in [k_ for k_, v_ in _left.items() if k_[0] == bid and v_.get("tabs")]:
                _left.pop(at, None)
            if why != "deleted" and k.get("kind") != cloud_browser.MEMBER:
                stuck_closed.add(bid)
        if why in ("closed", "deleted", "shutdown", "idle") and bid in returns:
            returns.pop(bid).end()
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
                    forms.keep(pg)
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
        for r, p in list((run_tab.get(bid) or {}).items()):
            if n := next((n for q, n in zip(old, opened) if q is p), None):
                run_tab[bid][r] = n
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
            if now - _viewers.get(bid, 0) > VIEWER_TTL or _covered(bid):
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
            cloud_browser.sweep_async({k["sid"] for k in kinds.values() if k.get("kind") == "cloud"}
                                      | {p["sid"] for p in probes.values() if p.get("kind") == "cloud" and p.get("sid")})
        for bid, at in list(soon.items()):
            if now - at >= PERSIST_AFTER:
                _mark(bid, "upkeep")
                save_session(bid)
        if now - last["persist"] > PERSIST_EVERY:
            last["persist"] = now
            for bid in list(contexts):
                _mark(bid, "upkeep")
                save_session(bid)
        if now - last["storage"] > STORAGE_EVERY_S:
            last["storage"] = now
            for bid in list(contexts):
                _mark(bid, "upkeep")
                save_storage(bid)
        netted = [b_ for b_ in guarded_net if b_ in contexts and b_ in pages]
        member_guarded = pumped()
        probed = [p_["page"] for p_ in probes.values() if p_.get("page") is not None and not p_["page"].is_closed()]
        recs = [pages[b_] for b_ in list(recording) if b_ in pages and not pages[b_].is_closed()]
        for bid in [b_ for b_, r in returns.items() if not r.left]:
            _mark(bid, "upkeep")
            leave_return(bid)
        waits = [b_ for b_, r in returns.items() if r.waits()]
        if not casts and not routed and not netted and not member_guarded and not probed and not recs and not waits:
            return
        if casts and now - last["title"] > 2:
            last["title"] = now
            for bid, (pg, _) in casts.items():
                _mark(bid, "live view")
                titles[bid] = title_of(pg, bid)
        _mark(None)
        pump = next(iter(casts.values()))[0] if casts else next(
            (p for b_ in [*routed, *netted, *member_guarded, *waits] if (p := pump_page(b_)) is not None), None) or next(
            iter(probed), None) or next(iter(recs), None)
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

    def rec_armed(bid: str) -> dict | None:
        r = recording.get(bid) if bid != BOT_BID and not on_member(bid) else None
        return r if r and r.get("armed") else None

    def rec_host(url: Any) -> str:
        u = str(url or "")
        return host_of(u) if re.match(r"^https?://", u, re.I) else ""

    def rec_path(url: Any) -> str:
        try:
            return urllib.parse.urlsplit(str(url or "")).path or "/"
        except ValueError:
            return "/"

    def rec_kept(r: dict, p, host: str, url: Any) -> str:
        from . import signin_record
        how = signin_record.kept(host, r.get("site") or "", popup=p in r["pops"], path=rec_path(url))
        if how in ("site", "popup") and account_page(str(url or "")):
            return ""
        return how

    def rec_quiet(bid: str) -> bool:
        """An agent's command (or its redirects and popups, REC_AGENT_QUIET_S after it) is under way: not noted."""
        return time.monotonic() < agent_quiet.get(bid, 0.0)

    def rec_chain(p) -> list:
        """`p`, the page that opened it, the one that opened that … (at most 8)."""
        out: list = []
        q = p
        while q is not None and len(out) < 8 and not any(q is x for x in out):
            out.append(q)
            q = openers.get(q)
        return out

    def rec_take_site(bid: str, r: dict, p, url: Any = None) -> None:
        if r.get("site") or p is None:
            return
        fam = rec_chain(p)
        agent = r.get("agent") or ()
        home = r.get("home")
        if home is None:
            home = pages.get(bid)
        if home is not None and not any(q is home for q in fam) and not any(q is p for q in rec_chain(home)):
            return
        for n, q in enumerate(fam):
            if q in agent:
                continue
            try:
                u = url if (n == 0 and url) else q.url
            except Exception:
                return
            s_, o_ = _rec_site(u)
            if s_:
                with _clock:
                    if not r.get("site"):
                        r["site"], r["origin"] = s_, o_
                        r["pops"].update(fam[:n])
                return

    def rec_nav(bid: str, p, url: str) -> None:
        """A tracked page's main frame committed: its host, path class and at most 3 filtered path words — a webmail host's bare host — when kept; never the query, the fragment or a segment the filter refused."""
        try:
            r0 = recording.get(bid) if bid != BOT_BID else None
            if r0 is not None and rec_quiet(bid):
                with _clock:
                    r0.setdefault("agent", set()).add(p)
                return
            r = rec_armed(bid)
            host = rec_host(url)
            if r is None or not host:
                return
            if p in (r.get("agent") or ()):
                with _clock:
                    r["agent"].discard(p)
            if not r.get("site"):
                rec_take_site(bid, r, p, url)
            how = rec_kept(r, p, host, url)
            if not how:
                return
            from . import signin_record
            ev = signin_record.nav_event(host, url, webmail=how == "webmail")
            if openers.get(p) is not None and how != "webmail":
                ev["pop"] = 1
            if how == "sso":
                ev["sso"] = 1
            _rec_add(bid, ev)
        except Exception as e:
            print(f"[browser] {bid}: nav not noted ({type(e).__name__})", flush=True)

    def rec_popup(bid: str, p) -> None:
        """A popup opened from a kept page (the site, a provider's sign-in host, a kept popup): kept, with its opener's host and its own."""
        try:
            r0 = recording.get(bid) if bid != BOT_BID else None
            if r0 is not None and rec_quiet(bid):
                with _clock:
                    r0.setdefault("agent", set()).add(p)
                return
            r = rec_armed(bid)
            op = openers.get(p)
            if r is None or op is None:
                return
            if not r.get("site"):
                rec_take_site(bid, r, op)
            oh = rec_host(op.url)
            how = rec_kept(r, op, oh, op.url)
            if how != "webmail" and (op in r["pops"] or how in ("site", "sso")):
                with _clock:
                    r["pops"].add(p)
                ev = {"kind": "popup", "opener_host": oh, "host": rec_host(p.url)}
                from . import signin_record
                if ev["host"] and signin_record.rec_signin(ev["host"], rec_path(p.url)):
                    ev["sso"] = 1
                _rec_add(bid, ev)
        except Exception as e:
            print(f"[browser] {bid}: popup not noted ({type(e).__name__})", flush=True)

    def rec_closed(bid: str, p) -> None:
        try:
            r = rec_armed(bid)
            if r is None:
                return
            op = openers.get(p)
            if r.get("home") is p and op is not None:
                with _clock:
                    r["home"] = op
            if not r.get("site") and op is not None and p not in (r.get("agent") or ()):
                rec_take_site(bid, r, op)
            if p not in r["pops"]:
                return
            with _clock:
                r["pops"].discard(p)
            _rec_add(bid, {"kind": "popup_closed", "opener_host": rec_host(op.url) if op is not None else "",
                           "host": rec_host(p.url)})
        except Exception as e:
            print(f"[browser] {bid}: popup close not noted ({type(e).__name__})", flush=True)

    def rec_arm(bid: str, pg) -> None:
        try:
            r = recording.get(bid)
            if r is None or bid == BOT_BID or on_member(bid):
                return
            url = pg.url
            if not r.get("armed"):
                from . import browser_logins
                if not browser_logins.login_like(url, path_only=True):
                    with _clock:
                        if recording.get(bid) is r:
                            recording.pop(bid, None)
                    return
                with _clock:
                    r["armed"] = True
            if r.get("home") is None:
                with _clock:
                    r["home"] = pg
            if not r.get("site"):
                rec_take_site(bid, r, pg, url)
            if not r["events"] and pg not in (r.get("agent") or ()):
                rec_nav(bid, pg, url)
        except Exception as e:
            print(f"[browser] {bid}: recording not armed ({type(e).__name__})", flush=True)

    def rec_field(bid: str, pg) -> None:
        r = rec_armed(bid)
        if r is None:
            return
        with _clock:
            r["dirty"] = False
        try:
            from . import signin_record
            rx = [list(x) for x in signin_record.NAME_CLASSES]
            rec_stats["field_evals"] += 1
            h_ = pg.wait_for_function("(rx) => (" + signin_record.FIELD_JS + ")(document.activeElement, rx) || "
                                      "{none: true}", arg=rx, polling=50, timeout=signin_record.FIELD_TIMEOUT_MS)
            try:
                v = h_.json_value()
            finally:
                h_.dispose()
            if isinstance(v, dict) and v.get("none"):
                return
            host, furl = rec_host(pg.url), pg.url
            fr = pg.main_frame
            end = time.monotonic() + signin_record.FIELD_TIMEOUT_MS / 1000.0
            for _ in range(REC_FRAME_DEPTH):
                if not (isinstance(v, dict) and v.get("iframe")):
                    break
                left = int((end - time.monotonic()) * 1000)
                if left <= 0:
                    return
                h_ = fr.wait_for_function("() => document.activeElement || document.body", polling=50, timeout=left)
                try:
                    el = h_.as_element()
                    inner = el.content_frame() if el is not None else None
                finally:
                    h_.dispose()
                left = int((end - time.monotonic()) * 1000)
                if inner is None or left <= 0:
                    return
                fr = inner
                h_ = fr.wait_for_function("(rx) => (" + signin_record.FIELD_JS + ")(document.activeElement, rx) || "
                                          "{none: true}", arg=rx, polling=50, timeout=left)
                try:
                    v = h_.json_value()
                finally:
                    h_.dispose()
                if isinstance(v, dict) and v.get("none"):
                    return
                host, furl = rec_host(fr.url), fr.url
            if not isinstance(v, dict) or v.get("iframe"):
                return
            how = rec_kept(r, pg, host, furl)
            if how in ("", "webmail"):
                return
            c = signin_record.classify_field(v)
            ev: dict[str, Any] = {"kind": "field", "host": host, "field": c["field"]}
            if c.get("digits"):
                ev["digits"] = c["digits"]
            sel = signin_record.clean_selector(v.get("sel"))
            if sel:
                ev["sel"] = sel
            if openers.get(pg) is not None:
                ev["pop"] = 1
            if how == "sso":
                ev["sso"] = 1
            with _clock:
                r["field"] = c["field"]
            _rec_add(bid, ev)
        except Exception as e:
            print(f"[browser] {bid}: field not noted ({type(e).__name__})", flush=True)

    def rec_press(bid: str, pg, x: float, y: float) -> None:
        r = rec_armed(bid)
        if r is None:
            return
        with _clock:
            r["dirty"] = True
        try:
            host = rec_host(pg.url)
            how = rec_kept(r, pg, host, pg.url)
            if how in ("", "webmail"):
                return
            from . import signin_record
            rx = [list(x_) for x_ in signin_record.PRESS_CLASSES]
            v: Any = None
            rec_stats["press_evals"] += 1
            try:
                h_ = pg.wait_for_function(signin_record.PRESS_JS, arg=[x, y, rx], polling=50,
                                          timeout=signin_record.PRESS_TIMEOUT_MS)
                try:
                    v = h_.json_value()
                finally:
                    h_.dispose()
            except Exception:
                v = None
            v = v if isinstance(v, dict) else {}
            cls = str(v.get("cls") or "other")
            ev: dict[str, Any] = {"kind": "press", "host": host,
                                  "role": v.get("role") if v.get("role") in signin_record.ROLES else "other",
                                  "label_class": cls if cls in signin_record.PRESS_LABELS else "other"}
            sel = signin_record.clean_selector(v.get("sel"))
            if sel:
                ev["sel"] = sel
            if openers.get(pg) is not None:
                ev["pop"] = 1
            if how == "sso":
                ev["sso"] = 1
            _rec_add(bid, ev)
        except Exception as e:
            print(f"[browser] {bid}: click not noted ({type(e).__name__})", flush=True)

    def rec_key(bid: str, pg, key: str) -> None:
        r = rec_armed(bid)
        base = str(key or "").rsplit("+", 1)[-1]
        if r is None or base not in ("Tab", "Enter", "NumpadEnter"):
            return
        with _clock:
            r["dirty"] = True
        if base == "Tab" or key not in ("Enter", "NumpadEnter"):
            return
        try:
            host = rec_host(pg.url)
            how = rec_kept(r, pg, host, pg.url)
            if how not in ("", "webmail"):
                _rec_add(bid, {"kind": "submit", "host": host, "field_kind": r.get("field") or "other",
                               **({"sso": 1} if how == "sso" else {})})
        except Exception as e:
            print(f"[browser] {bid}: submit not noted ({type(e).__name__})", flush=True)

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
        from . import signin
        want = a.get("expect_host")
        exact = a.get("expect_exact")
        if not want and exact is None:
            return
        href = str(el.evaluate("e => e.ownerDocument.location.href") or "")
        host = host_of(href)
        hosts = dict((exact or {}).get("hosts") or {}) if exact is not None else {}
        if exact is not None:
            try:
                u_ = urllib.parse.urlsplit(href)
                path = u_.path or "/"
                scheme_ok = u_.scheme in ("http", "https")
            except ValueError:
                path, scheme_ok = "", False
            rx = hosts.get(host)
            if not scheme_ok or rx is None or not re.match(rx, path):
                prov = str((exact or {}).get("provider") or "")
                raise ValueError(WORDS["sso_exact"].format(
                    host=f"{host}, not a sign-in page of it" if host in hosts else (host or "a page without a site"),
                    name=a.get("vault_name") or "", provider=signin.PROVIDER_NAMES.get(prov, prov or "the provider"),
                    hosts=", ".join(sorted(hosts)) or "none"))
        if want and not (exact is not None and (want in hosts or signin.sso_provider_company(
                f"https://{want}/") == exact.get("provider"))) and not same_site(host, want):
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

    def hold_value(pg, a: dict, el) -> None:
        """Right before one of the member's own details goes into `el` (browser_forms.protected): its page is noted as holding it, and a sensitive one or a password is drawn as dots from its first character on."""
        if browser_forms.protected(a):
            forms.note(pg, el, dots=bool(a.get("vault_field")))
            if a.get("vault_field"):
                dots(el)

    def vault_failed(e: Exception, value: str) -> Exception:
        if isinstance(e, browser_forms.FormError):
            return e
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

    forms = browser_forms.Forms(types.SimpleNamespace(
        pages=pages, provider_guard=provider_guard, settled=settled, control_of=control_of, no_card=no_card,
        on_member=on_member, chrome_blank=chrome_blank, title_of=title_of, focused_element=focused_element, tids=tids,
        soon=lambda bid: soon.setdefault(bid, time.time())))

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
            res["wall_again"] = True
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
                                     "wall_connecting_link" if a.get("mask_url") else
                                     "wall_connecting"].format(site=site, where=W[f"where_{cur}"],
                                                               url=_http(a["url"]) or "URL")) from e
        except cloud_browser.CloudUnavailable as e:
            fell_back(bid, e.code)
            res["wall_again"] = e.code in ("hub_busy", "hub_limit")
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
        if cloud_browser._registration(bid):
            return
        try:
            from . import browser_link
            browser_link.offer(site, bid, wall, trigger)
        except Exception as e:
            print(f"[browser] {bid} Browser Link not offered: {cloud_browser.redact(e)}", flush=True)

    def page_now(bid: str) -> dict:
        pg = pages.get(bid)
        if bid not in contexts or pg is None or pg.is_closed() or cloud_dead(bid):
            return {"url": None, "signin": False, "fields": False}
        url = pg.url
        if chrome_blank(bid, pg):
            gate_note(bid, url, run_id=run_now[0])
            return {"url": url, "signin": False, "fields": False, "gate": ""}
        fields = False
        top = host_of(url)
        from . import browser_logins
        path_like = bool(browser_logins.login_like(url, path_only=True))
        try:
            for fr in pg.frames:
                if (fr is pg.main_frame or same_site(host_of(fr.url), top)) and fr.evaluate(SIGNIN_FIELDS_JS,
                                                                                            path_like):
                    fields = True
                    break
        except Exception:
            fields = False
        return {"url": url, "signin": signin_like(url, fields), "fields": fields,
                "gate": "google" if gate_note(bid, url, run_id=run_now[0]) else ""}

    def signin_probe(bid: str) -> dict:
        pg = pages.get(bid)
        if bid not in contexts or pg is None or pg.is_closed() or cloud_dead(bid):
            return {"url": None}
        url = pg.url
        gate = "google" if gate_note(bid, url, run_id=run_now[0]) else ""
        return {"url": url, "title": title_of(pg, bid), "probe": {} if chrome_blank(bid, pg) else probe_found(pg),
                "gate": gate}

    def signin_state(bid: str, check: dict | None) -> dict:
        pg = pages.get(bid)
        if bid not in contexts or pg is None or pg.is_closed() or cloud_dead(bid):
            return {"open": False}
        gate_note(bid, pg.url, run_id=run_now[0])
        if chrome_blank(bid, pg):
            return {"open": True, "host": "", "path": "/", "probe": {}, "wall": None, "gate": False,
                    "consent": False, "account": "", "login_like": False, "password": False}
        return {"open": True, **probe_state(pg, check, _marked.get(bid))}

    def probe_found(pg) -> dict:
        """SIGNIN_PROBE_JS on every document of the page's own site, merged (signin_probe, a verify's page_state)."""
        url = pg.url
        top = host_of(url)
        from . import browser_logins, vault
        path_like = bool(browser_logins.login_like(url, path_only=True))
        sso_hosts = {h: [p, rx] for p, hosts in vault.SSO_HOSTS.items() for h, rx in hosts.items()}
        found: dict = {}
        for fr in list(pg.frames):
            try:
                if fr is not pg.main_frame and not same_site(host_of(fr.url), top):
                    continue
                got = fr.evaluate(SIGNIN_PROBE_JS, [path_like, sso_hosts, PROBE_SEL_MAX, PROBE_TEXT_MAX]) or {}
            except Exception:
                continue
            if fr is not pg.main_frame:
                got["frame"] = True
            if not found:
                found = got
                continue
            for k, v in got.items():
                if isinstance(v, bool):
                    found[k] = bool(found.get(k)) or v
                elif isinstance(v, list):
                    found[k] = list(dict.fromkeys([*(found.get(k) or []), *v]))
                elif isinstance(v, dict):
                    found[k] = {**v, **(found.get(k) or {})}
                elif v and not found.get(k):
                    found[k] = v
        return found

    def split_boxes(el, want: int = 0) -> list:
        tag = f"hcb{time.time_ns()}"
        try:
            n = el.evaluate(
                "(e, [m, up, tag, want]) => { const one = x => x.tagName === 'INPUT' && x.maxLength >= 0 && "
                "x.maxLength <= 1 && String(x.type || '').toLowerCase() !== 'hidden' && !x.disabled && "
                "!x.readOnly && x.getClientRects().length > 0; if (!one(e)) return 0; "
                "const boxes = r => [...r.querySelectorAll('input')].filter(one); let all = []; "
                "for (let p = e.parentElement, i = 0; p && i < up; p = p.parentElement, i++) { "
                "const b = boxes(p); if (b.length >= m) { all = b; break; } if (p === e.form) break; } "
                "if (!all.length && e.form) all = boxes(e.form); "
                "const k = all.indexOf(e); if (all.length < m || k < 0) return 0; "
                "const run = want > 0 && all.length - k >= want ? all.slice(k, k + want) : "
                "(want > 0 ? all.slice(0, want) : all); "
                "run.forEach((x, i) => x.setAttribute('data-hcb-box', tag + ':' + i)); return run.length; }",
                [SPLIT_BOXES_MIN, SPLIT_BOXES_UP, tag, int(want)])
        except Exception:
            return []
        if not n:
            return []
        out = []
        for i in range(int(n)):
            h = el.evaluate_handle("(e, k) => e.ownerDocument.querySelector(`input[data-hcb-box=\"${k}\"]`)",
                                   f"{tag}:{i}").as_element()
            if h is None:
                return []
            out.append(h)
        return out

    def code_field_guard(a: dict, el) -> None:
        if a.get("vault_kind") not in ("mailbox", "phone"):
            return
        try:
            what = el.evaluate(CODE_FIELD_JS)
            if what != "ok" and a.get("code_sent") and el.evaluate(ONLY_FIELD_JS):
                what = "ok"
        except Exception:
            what = "unreadable"
        if what != "ok":
            from . import mailbox, phonebox
            said = (phonebox if a.get("vault_kind") == "phone" else mailbox).words
            raise ValueError(said("not_code_field", field=str(what or "not one")[:40]))

    def focused_in(el):
        """The field that has the focus in `el`'s own document (inside open shadow roots too): an <input>, a <textarea> or a contenteditable element — else None."""
        try:
            return el.evaluate_handle(
                "e => { let f = e.ownerDocument.activeElement; while (f && f.shadowRoot && f.shadowRoot.activeElement) "
                "f = f.shadowRoot.activeElement; const d = e.ownerDocument; return (f && f !== d.body && "
                "f !== d.documentElement && (f.tagName === 'INPUT' || f.tagName === 'TEXTAREA' || "
                "f.isContentEditable)) ? f : null; }").as_element()
        except Exception:
            return None

    def dots_shown_back(pg, el, text: str) -> None:
        try:
            pg.wait_for_timeout(150)
            el.evaluate(
                "(e, [c, up]) => { const flat = s => String(s || '').replace(/[\\s\\-·•|\\/.]/g, ''); "
                "for (let p = e.parentElement, i = 0; p && i < up; p = p.parentElement, i++) { "
                "if (flat(p.innerText).includes(c)) { p.style.setProperty('-webkit-text-security', 'disc', "
                "'important'); p.setAttribute('data-hcb-masked', '1'); return true; } } return false; }",
                [text, SPLIT_BOXES_UP])
        except Exception:
            pass

    def cut_at(pg, selector: str, text: str) -> int | None:
        """How many characters the field kept when it cut what was typed short; None when it holds all of it, or something else than its beginning (a page that writes a number its own way)."""
        try:
            n = pg.eval_on_selector(selector, "(e, t) => { const v = e.value; t = t.replace(/\\r\\n?/g, '\\n'); return typeof v "
                                    "=== 'string' && v && v.length < t.length && t.startsWith(v) && t.slice(v.length).trim() ? "
                                    "[...v].length : 0; }", text)
        except Exception:
            return None
        return int(n) if n else None

    def fill_code(pg, a: dict, el, text: str) -> dict:
        code_field_guard(a, el)
        boxes = split_boxes(el, len(text))
        if boxes and len(boxes) >= len(text):
            for b_ in boxes:
                vault_guard(a, b_)
                code_field_guard(a, b_)
                no_card(b_)
            for b_ in boxes:
                dots(b_)
            for b_, ch in zip(boxes, text):
                b_.fill(ch, timeout=15000)
            return {"boxes": len(text)}
        try:
            what = el.evaluate("e => (e.tagName === 'INPUT' || e.tagName === 'TEXTAREA' || e.isContentEditable) ? "
                               "'' : '<' + e.tagName.toLowerCase() + '>'")
        except Exception:
            what = "not one"
        if what:
            from . import mailbox
            raise ValueError(mailbox.words("no_code_target", field=str(what)[:40]))
        dots(el)
        el.fill(text, timeout=15000)
        try:
            got = int(el.evaluate("e => String(e.value || '').length"))
        except Exception:
            got = len(text)
        if got < len(text):
            el.fill("", timeout=15000)
            el.focus()
            for ch in text:
                cur = focused_in(el)
                if cur is None:
                    from . import mailbox
                    raise ValueError(mailbox.words("no_focus"))
                vault_guard(a, cur)
                code_field_guard(a, cur)
                no_card(cur)
                dots(cur)
                pg.keyboard.type(ch)
                pg.wait_for_timeout(50)
            for b_ in boxes:
                dots(b_)
        dots(el)
        dots_shown_back(pg, el, text)
        return {"boxes": 0}

    def probe_page(bid: str):
        p = probes.get(bid)
        if p is None:
            raise ValueError(WORDS["verify_closed"])
        pg = p.get("page")
        if pg is None or pg.is_closed():
            live = [q for q in p["ctx"].pages if not q.is_closed()]
            if not live:
                raise ValueError(WORDS["verify_closed"])
            pg = p["page"] = live[-1]
        return pg

    def probe_close(bid: str, kill: bool = False) -> bool:
        """Close the business's verify browser."""
        p = probes.get(bid)
        if p is not None and kill and p.get("kind") == "local" and p.get("tag"):
            roots, desc = _chromium(f"{bid}{VERIFY_KEY}", tag=p["tag"])
            _kill([*roots, *desc])
        try:
            return _probe_end(p)
        finally:
            probes.pop(bid, None)
            probe_forget(bid, p)

    def probe_forget(bid: str, p: dict | None) -> None:
        if p is not None:
            for q in list(p.get("pages") or []):
                s_ = net_s.pop(q, None)
                if s_ is not None:
                    try:
                        s_.detach()
                    except Exception:
                        pass
            take_net_blocks(f"{bid}{VERIFY_KEY}")

    def probe_open(bid: str, a: dict) -> dict:
        """A fresh verify browser for the business (one at a time: an older one closes first)."""
        if not bid or bid in (BOT_BID, "_global") or bid in _forgotten:
            raise ValueError(WORDS["verify_no_business"])
        probe_close(bid)
        kind = a.get("kind") or "local"
        if kind == "cloud":
            return probe_open_cloud(bid, a)
        if kind != "local":
            raise ValueError(WORDS["verify_no_kind"].format(kind=kind))
        key = f"{bid}{VERIFY_KEY}"
        tag = secrets.token_hex(6)
        br = pw.chromium.launch(headless=True, args=[*LAUNCH_ARGS, f"{VERIFY_FLAG}={tag}"])
        p: dict = {"browser": br, "ctx": None, "page": None, "at": time.time(), "kind": kind, "tag": tag, "pages": []}
        probes[bid] = p
        try:
            ctx = br.new_context(viewport=dict(VIEWPORT), user_agent=real_ua(br.version), service_workers="block")
            p["ctx"] = ctx
            ctx.route("**/*", net_route(key))

            def on_page(q, p=p, key=key) -> None:
                p["page"] = q
                p["pages"].append(q)
                net_page(key, q)

            ctx.on("page", on_page)
            pg = ctx.new_page()
            if pg not in p["pages"]:
                on_page(pg)
            p["page"] = pg
        except Exception:
            if probes.get(bid) is p:
                probes.pop(bid, None)
            _probe_end(p)
            probe_forget(bid, p)
            raise
        take_net_blocks(key)
        return {"ok": True, "kind": kind, "version": br.version}

    def probe_open_cloud(bid: str, a: dict) -> dict:
        sid, cdp = str(a.get("sid") or ""), str(a.get("cdp_url") or "")
        if not sid or not cdp:
            raise ValueError(WORDS["verify_no_kind"].format(kind="cloud"))

        def stop(sid=sid) -> None:
            cloud_browser.verify_stop(sid)

        key = f"{bid}{VERIFY_KEY}"
        try:
            br = pw.chromium.connect_over_cdp(cdp, timeout=CONNECT_TIMEOUT_MS)
        except Exception as e:
            stop()
            print(f"[browser] {bid}: test browser in the cloud not reached: {cloud_browser.redact(e, cdp)}", flush=True)
            raise ValueError(WORDS["verify_cloud_connect"]) from None
        p: dict = {"browser": br, "ctx": None, "page": None, "at": time.time(), "kind": "cloud", "sid": sid,
                   "stop": stop, "tag": "", "pages": []}
        probes[bid] = p
        try:
            ctx = br.contexts[0] if br.contexts else br.new_context()
            p["ctx"] = ctx
            ctx.route("**/*", net_route(key))

            def on_page(q, p=p, key=key) -> None:
                p["page"] = q
                p["pages"].append(q)
                net_page(key, q)

            ctx.on("page", on_page)
            for q in list(ctx.pages):
                on_page(q)
            pg = ctx.pages[-1] if ctx.pages else ctx.new_page()
            if pg not in p["pages"]:
                on_page(pg)
            p["page"] = pg
        except Exception as e:
            if probes.get(bid) is p:
                probes.pop(bid, None)
            _probe_end(p)
            probe_forget(bid, p)
            print(f"[browser] {bid}: test browser in the cloud not set up: {cloud_browser.redact(e, cdp)}", flush=True)
            raise ValueError(WORDS["verify_cloud_connect"]) from None
        take_net_blocks(key)
        return {"ok": True, "kind": "cloud", "version": br.version}

    def probe_frames(bid: str, pg) -> None:
        """After an op: a frame that reached a refused host anyway (a redirect before a page's Fetch session) — the page goes blank and the op is refused (as net_frames on the bot's browser)."""
        try:
            why = next((w for f in pg.frames if (w := net_refusal(f.url))), "")
        except Exception:
            return
        if why:
            try:
                pg.goto("about:blank", wait_until="commit", timeout=10000)
            except Exception:
                pass
            raise ValueError(WORDS["verify_net"].format(why=why))

    def probe_state(pg, check: dict | None, marks: browser_access.Marks | None = None) -> dict:
        from . import browser_logins
        url = pg.url
        try:
            parts = urllib.parse.urlsplit(url)
            path = parts.path or "/"
        except ValueError:
            path = "/"
        found = probe_found(pg)
        try:
            w = pg.evaluate(cloud_browser.WALL_PROBE_JS) or {}
        except Exception:
            w = {"title": title_of(pg), "text": "", "dom": False}
        wall = cloud_browser.wall_of(w.get("title"), w.get("text"), None, bool(w.get("dom")), bool(w.get("pw")))
        out = {"host": host_of(url), "path": path, "probe": found, "wall": wall,
               "gate": bool(browser_engines.gate_refused(url)),
               "consent": consent_page(url, lambda: consent_probe(pg)),
               "account": page_account(pg),
               "login_like": bool(browser_logins.login_like(url, path_only=True)),
               "password": bool(found.get("password"))}
        from . import vault
        ck = check if isinstance(check, dict) else {}
        if any(out["host"] in hosts for hosts in vault.SSO_HOSTS.values()):
            try:
                got = pg.main_frame.evaluate(CHOOSER_JS, [f"p{time.time_ns()}", str(ck.get("chooser_for") or "")])
            except Exception:
                got = None
            got = got if isinstance(got, dict) else {}
            out["chooser"] = str(got.get("sel") or "")
            out["chooser_n"] = int(got.get("n") or 0)
            out["chooser_other"] = str(got.get("other") or "")
        top = host_of(url)
        if ck.get("selector"):
            out["selector"] = False
            for fr in list(pg.frames):
                try:
                    if fr is not pg.main_frame and not same_site(host_of(fr.url), top):
                        continue
                    if any(x.is_visible() for x in fr.query_selector_all(str(ck["selector"]))[:50]) \
                            if str(ck["selector"]).startswith("text=") else \
                            fr.evaluate("s => { let e = null; try { e = document.querySelector(s); } catch (_) {} "
                                        "return !!e && e.getClientRects().length > 0; }", str(ck["selector"])):
                        out["selector"] = True
                        break
                except Exception:
                    continue
        if ck.get("text"):
            try:
                body = pg.inner_text("body", timeout=5000)
            except Exception:
                body = ""
            hide = browser_forms.hide_of({"_marks": marks})
            out["text"] = str(ck["text"]).casefold() in hide.text(str(body or "")).casefold()
        return out

    def probe_do(bid: str, a: dict) -> dict:
        op = a.get("op")
        if op not in VERIFY_OPS:
            raise ValueError(WORDS["verify_op"].format(op=str(op)[:20]))
        pg = probe_page(bid)
        probes[bid]["at"] = time.time()
        if op == "page_state":
            return probe_state(pg, a.get("check"))
        if op == "open":
            url = str(a.get("url") or "")
            if not re.match(r"^https?://", url, re.I):
                raise ValueError(WORDS["verify_not_http"])
            if why_ := net_refusal(url):
                raise ValueError(WORDS["verify_net"].format(why=why_))
            if h_ := account_page(url):
                raise ValueError(WORDS["account_page"].format(host=h_))
            if payment_host(host_of(url)):
                raise ValueError(CARD_REFUSAL.format(why="a payment processor's page"))
            resp = pg.goto(url, wait_until="domcontentloaded", timeout=PROBE_OPEN_MS)
            try:
                pg.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            probe_frames(bid, pg)
            return {"ok": True, "status": resp.status if resp else None, "wall": wall_seen(pg, resp)}
        sel = str(a.get("selector") or "")
        if not sel:
            raise ValueError(WORDS["verify_no_element"])
        if op == "click":
            el = pg.wait_for_selector(sel, state="visible", timeout=PROBE_FIELD_MS)
            url = pg.url
            if h_ := page_account(pg):
                raise ValueError(WORDS["account_page"].format(host=h_))
            if payment_host(host_of(url)):
                raise ValueError(CARD_REFUSAL.format(why="a payment processor's page"))
            free = uncovered(pg, el)
            settled(pg, lambda: push(el, free, 10000))
            probe_frames(bid, pg)
            return {"ok": True}
        text = str(a.get("text") or "")
        if not a.get("expect_host") and a.get("expect_exact") is None:
            raise ValueError(WORDS["verify_no_site"])
        try:
            el = control_of(pg.wait_for_selector(sel, state="visible", timeout=PROBE_FIELD_MS))
            vault_guard(a, el)
            vault_field_guard(a, el)
            no_card(el)
            if a.get("vault_kind") in CODE_KINDS:
                return {"ok": True, **fill_code(pg, a, el, text)}
            if a.get("vault_field") == "secret":
                dots(el)
            el.fill(text, timeout=10000)
        except Exception as e:
            raise vault_failed(e, text) from None
        return {"ok": True}

    def probe_cmd(cmd: str, a: dict, bid: str) -> dict:
        if cmd == "verify_open":
            return probe_open(bid, a)
        if cmd == "verify_close":
            return {"ok": True, "closed": probe_close(bid)}
        return probe_do(bid, a)

    def probe_sweep() -> None:
        """A verify browser whose runner sent nothing for PROBE_IDLE_S (it ended without a verify_close) closes."""
        now = time.time()
        for b_, p in list(probes.items()):
            if now - float(p.get("at") or 0) > PROBE_IDLE_S:
                _mark(f"{b_}{VERIFY_KEY}", "verify_close")
                try:
                    probe_close(b_)
                finally:
                    _mark(None)

    def execute(cmd: str, a: dict, bid: str, manual: bool) -> Any:
        if cmd in ("page_url", "signin_probe") and handed(bid):
            page_for(bid)
        if cmd == "page_url":
            return page_now(bid)
        if cmd == "signin_probe":
            cur = pages.get(bid)
            if bid not in contexts and parked_rung(bid) or bid in contexts and live_pages(bid) and (
                    closed_cur.get(bid) is not None or cur is not None and cur.is_closed()):
                page_for(bid)
            got = signin_state(bid, a.get("check")) if a.get("state") else signin_probe(bid)
            if a.get("actor") == "robot" and not manual:
                reloaded.pop(bid, None)
                refreshed.discard(bid)
            return got
        if bid == BOT_BID and bid not in contexts and cmd in NO_LAUNCH_CMDS:
            return {"tabs": [], "closed": True} if cmd == "tabs" else {"ok": False, "closed": True}
        if bid == BOT_BID and cmd in ("open", "tab_new") and a.get("url") and (why_ := net_refusal(a["url"])):
            raise ValueError(f"refused: {why_} — the bot's browser opens public pages only")
        if cmd in ("cast", "snap") and bid not in contexts and (
                cloud_browser.rung_for(bid)[0] != "local" or (parked_rung(bid) or "local") != "local"):
            return {"ok": False, "closed": True}
        robot_ = a.get("actor") == "robot"
        if robot_ and not manual and bid != BOT_BID and cmd in ("open", "tab_new") and \
                (h_ := account_page(a.get("url"), access_now[0])):
            raise ValueError(WORDS["account_page"].format(host=h_))
        if robot_ and not manual and cmd in ("open", "tab_new"):
            h = site_hold(bid, cmd, a)
            if h:
                raise SiteLimited(site_limits.refusal(h), h["until"])
        pg = page_for(bid, a.get("url") if cmd in ("open", "grant_open") else None)
        if (m_ := a.get("_marks")) is not None:
            m_.dots = not on_member(bid)
            no_downloads(bid, m_)
            if (r_ := returns.get(bid)) is not None and r_.ctx is not contexts[bid] and cmd != "expect_return":
                try:
                    r_.arm(contexts[bid])
                except ValueError:
                    returns.pop(bid).end()
            if cmd in browser_access.READS and not chrome_blank(bid, pg):
                m_.look(pg)
        if robot_ and not manual and cmd == "eval" and on_member(bid):
            from . import browser_link
            raise ValueError(browser_link.WORDS["eval_refused"])
        if cmd == "save_image" and on_member(bid):
            from . import images
            raise ValueError(images.WORDS["err"]["member_computer"])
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
            if bid != BOT_BID:
                provider_guard(bid, cmd)
        rec_ = manual and not a.get("not_member") and bid != BOT_BID and bid in recording
        if rec_:
            rec_arm(bid, pg)
        if cmd in ("open", "tab_new", "grant_open") and (kinds.get(bid) or {}).get("kind") in REMOTE_KINDS and a.get("url") and \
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
            tried, t0 = 0, time.time()
            while (robot and not manual and resp is not None and tried < cloud_browser.REFUSED_RELOADS
                   and cloud_browser.signin_host(pg.url) and cloud_browser.refused_of(titles[bid], resp.status)
                   and bid not in _pay_mode and time.time() - t0 < cloud_browser.REFUSED_BUDGET_S):
                pg.wait_for_timeout(cloud_browser.REFUSED_WAIT_S * 1000)
                if control(bid)["who"] == "human":
                    break
                try:
                    r_ = pg.reload(wait_until="domcontentloaded", timeout=15000)
                except Exception:
                    break
                tried, resp = tried + 1, r_ or resp
                titles[bid] = title_of(pg, bid)
            if resp is not None and resp.status in site_limits.STATUSES:
                on_429(bid, resp.url, resp.status, (resp.headers or {}).get("retry-after"))
            res = {"url": pg.url, "title": titles[bid], "status": resp.status if resp else None,
                   "browser": (kinds.get(bid) or {}).get("kind", "local"), "rung": rung_of(bid)}
            if tried:
                res["reloads"] = tried
            wall = wall_seen(pg, resp, bid)
            if _note_refused(bid, pg.url, titles[bid], None if wall else res["status"]):
                W_ = cloud_browser.WORDS
                return {**res, "refused": True, "note": W_["refused"].format(
                    site=cloud_browser.site_of(pg.url), tried=W_["refused_tried"].format(n=tried) if tried else "")}
            return after_wall(bid, a, manual, wall, res) if wall else res
        elif cmd == "text":
            if chrome_blank(bid, pg):
                return {"url": pg.url, "title": "", "text": "", "note": cloud_browser.WORDS["blank_tab"]}
            txt = browser_forms.hide_of(a).text(pg.inner_text("body", timeout=15000))
            return {"url": pg.url, "title": title_of(pg, bid), "text": txt[: int(a.get("max", 40000))]}
        elif cmd == "click":
            if chrome_blank(bid, pg):
                raise ValueError(cloud_browser.WORDS["blank_no_element"].format(selector=a["selector"]))
            if robot and not manual and bid != BOT_BID:
                what = click_checked(bid, pg, a["selector"], a) or {}
            else:
                what = {}
                settled(pg, lambda: pg.click(a["selector"], timeout=15000), bid)
            soon.setdefault(bid, time.time())
            return {"url": pg.url, "title": title_of(pg, bid), **what}
        elif cmd == "type":
            if chrome_blank(bid, pg):
                raise ValueError(cloud_browser.WORDS["blank_no_element"].format(selector=a["selector"]))
            if browser_forms.checked(a):
                try:
                    el = control_of(pg.wait_for_selector(a["selector"], state="visible", timeout=15000))
                    forms.value_guard(bid, pg, a, el)
                    vault_guard(a, el)
                    vault_field_guard(a, el)
                    if robot:
                        no_card(el)
                    if a.get("vault_kind") in CODE_KINDS:
                        return {"ok": True, **fill_code(pg, a, el, a.get("text", ""))}
                    hold_value(pg, a, el)
                    el.fill(a.get("text", ""), timeout=15000)
                    if a.get("vault_kind") == "code" or a.get("vault_field"):
                        dots(el)
                except Exception as e:
                    if browser_forms.protected(a) and browser_forms.moved(e) and a.get("_again", 0) < 2:
                        a["_again"] = a.get("_again", 0) + 1
                        return execute(cmd, a, bid, manual)
                    raise vault_failed(e, a.get("text", "")) from None
            else:
                if robot:
                    fill_checked(pg, a["selector"], a.get("text", ""))
                    if not manual and (n := cut_at(pg, a["selector"], a.get("text", ""))) is not None:
                        return {"ok": True, "note": WORDS["type_cut"].format(n=n, all=len(a.get("text", "")))}
                else:
                    pg.fill(a["selector"], a.get("text", ""), timeout=15000)
            return {"ok": True}
        elif cmd == "press":
            if robot and not manual and not chrome_blank(bid, pg):
                no_card_focus(pg)
                forms.rule_key(pg, a, a.get("key", "Enter"))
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
            return {"value": no_loops(v)}
        elif cmd == "elements":
            if chrome_blank(bid, pg):
                return {"url": pg.url, "viewport": size_of(bid, pg), "elements": [],
                        "note": cloud_browser.WORDS["blank_tab"]}
            found = pg.evaluate(ELEMENTS_NAMED_JS if a.get("_marks") else ELEMENTS_JS)
            if a.get("mask") or a.get("_marks"):
                hide = browser_forms.hide_of(a)
                found = [{**{k: v for k, v in e_.items() if a.get("_marks") or k != "selector" or hide.text(v) == v},
                          "text": hide.cut(e_.get("text"), 80, 480), "href": hide.cut(e_.get("href"), 200, 600),
                          **({"label": hide.cut(e_["label"], 80, 480)} if e_.get("label") else {})}
                         for e_ in found]
            else:
                found = [{**e_, "text": e_["text"][:80], "href": e_["href"][:200],
                          **({"label": e_["label"][:80]} if e_.get("label") else {})} for e_ in found]
            return {"url": pg.url, "viewport": size_of(bid, pg), "elements": found}
        elif cmd == "save_image":
            if robot and not manual and not chrome_blank(bid, pg):
                forms.shot_guard(pg)
            return page_picture(pg, a["selector"], a.get("want") or "", int(a.get("most") or 0))
        elif cmd == "cu_shot":
            if robot and not manual and not chrome_blank(bid, pg):
                forms.shot_guard(pg)
                if a.get("mask"):
                    raise browser_forms.refuse("shot_value")
            return cu_shot(bid, pg, a)
        elif cmd in browser_forms.CMDS:
            return forms.run(cmd, bid, pg, a)
        elif cmd == "shot":
            hide = browser_forms.hide_of(a)
            if robot and not manual and not chrome_blank(bid, pg):
                forms.shot_guard(pg)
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
                shots = [{"path": str(path), "full_page": bool(a.get("full"))}]
                if a.get("copy_to"):
                    shots.append({**shots[0], "path": a["copy_to"], "type": "jpeg", "quality": 70})
                cover = bool(hide) or robot and forms.dotted(pg)
                if cover:
                    forms.shoot(pg, hide, shots)
                else:
                    pg.screenshot(**shots[0])
                vw = size_of(bid, pg)
                res = {"url": pg.url, "title": title_of(pg, bid), "path": str(path), "viewport": vw,
                       "full": bool(a.get("full")),
                       "scroll": pg.evaluate("() => ({x: Math.round(scrollX), y: Math.round(scrollY)})")}
                if not cover:
                    for s_ in shots[1:]:
                        pg.screenshot(**s_)
            if robot and not manual and bid != BOT_BID and (h_ := page_account(pg, access_now[0])):
                for f_ in (str(path), a.get("copy_to")):
                    try:
                        if f_:
                            os.unlink(f_)
                    except OSError:
                        pass
                raise ValueError(WORDS["account_page"].format(host=h_))
            res["screenshot_id"] = db.insert("screenshots", {"ts": ts, "business_id": a.get("business_id"),
                                                             "run_id": a.get("run_id"),
                                                             "url": _masked(hide.text(pg.url), bid),
                                                             "title": _masked(hide.text(res["title"]), bid),
                                                             "path": str(path)})
            return res
        elif cmd == "mouse":
            scroll_guard(pg, a)
            x, y = xy(pg, a, bid=bid)
            if robot and not manual and not chrome_blank(bid, pg):
                forms.rule_point(pg, a, x, y)
            act = a.get("action", "click")
            btn = a.get("button") or "left"
            if btn not in MOUSE_BUTTONS:
                raise ValueError(f"unknown mouse button {btn} (left, right or middle)")
            try:
                count = min(max(int(a.get("count") or 1), 1), 3)
            except (TypeError, ValueError):
                raise ValueError("count is 1, 2 or 3") from None
            if rec_ and act in ("click", "tap") and btn == "left":
                rec_press(bid, pg, x, y)
            elif rec_ and act == "down":
                with _clock:
                    (recording.get(bid) or {})["dirty"] = True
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
                if robot and not manual:
                    forms.rule_point(pg, a, *pts[0])
                pg.mouse.move(*pts[0])
                pg.mouse.down(button=btn)
                for p_ in pts[1:]:
                    pg.mouse.move(*p_, steps=max(1, steps // max(1, len(pts) - 1)))
                pg.mouse.up(button=btn)
                return {"url": pg.url, "points": len(pts)}
            x1, y1 = xy(pg, a, "x1", "y1", "fx1", "fy1", bid=bid)
            x2, y2 = xy(pg, a, "x2", "y2", "fx2", "fy2", bid=bid)
            if robot and not manual:
                forms.rule_point(pg, a, x1, y1)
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
                forms.rule_key(pg, a, a["key"])
            enter = a["key"] in ("Enter", "NumpadEnter")
            if rec_:
                rec_key(bid, pg, a["key"])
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
            if browser_forms.checked(a):
                try:
                    el = None if blank else focused_element(pg)
                    if el is None:
                        raise ValueError("no field has the focus — click it first (`hcb browser click-xy X Y`)")
                    forms.value_guard(bid, pg, a, el)
                    vault_guard(a, el)
                    vault_field_guard(a, el)
                    if robot:
                        no_card(el)
                    if a.get("vault_kind") in CODE_KINDS:
                        return {"ok": True, **fill_code(pg, a, el, text)}
                    hold_value(pg, a, el)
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
                    forms.rule_key(pg, a, "", text)
                if rec_ and (recording.get(bid) or {}).get("dirty"):
                    rec_field(bid, pg)
                if len(text) > 200:
                    pg.keyboard.insert_text(text)
                else:
                    pg.keyboard.type(text, delay=int(a.get("delay", 0)))
            return {"ok": True, "typed": len(text)}
        elif cmd == "nav":
            op = a.get("op")
            wu = "commit" if manual else "domcontentloaded"
            if op in ("back", "forward"):
                resp = (pg.go_back if op == "back" else pg.go_forward)(wait_until="commit", timeout=30000)
                if not manual and not chrome_blank(bid, pg):
                    pg.wait_for_function("document.readyState !== 'loading'", timeout=30000).dispose()
            elif op == "reload":
                if robot and not manual:
                    forms.reload_guard(pg)
                resp = pg.reload(wait_until=wu, timeout=45000)
            else:
                raise ValueError(f"unknown navigation {op}")
            if resp is not None and resp.status in site_limits.STATUSES:
                on_429(bid, resp.url, resp.status, (resp.headers or {}).get("retry-after"))
            titles[bid] = title_of(pg, bid)
            _note_refused(bid, pg.url, titles[bid], resp.status if resp else None)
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
        elif cmd == "mark_read":
            return mark_read(bid, pg, a)
        elif cmd == "expect_return":
            if on_member(bid):
                raise ValueError(browser_access.words("return_member"))
            r_ = browser_access.Return(a["address"], a["state_sha"], a["hook"], float(a["ttl_s"]))
            r_.arm(contexts[bid])
            old = returns.get(bid)
            returns[bid] = r_
            if old is not None:
                old.end()
                old.disarm()
            return {"ok": True}
        elif cmd == "end_return":
            if bid in returns:
                returns[bid].end()
            return {"ok": True}
        elif cmd == "grant_open":
            r_ = returns.get(bid)
            if on_member(bid):
                raise ValueError(browser_access.words("return_member"))
            if r_ is None or not r_.waits():
                raise ValueError(browser_access.words("return_first"))
            r_.arm(contexts[bid])
            r_.root, resp = target_of(pg), None
            try:
                resp = pg.goto(a["url"], wait_until="domcontentloaded", timeout=float(a.get("wait_s") or 45) * 1000)
                try:
                    pg.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
            except Exception:
                if not r_.caught:
                    raise
            if r_.caught:
                return {"ok": True, "url": "", "title": "", "status": None}
            titles[bid] = title_of(pg, bid)
            wall = wall_seen(pg, resp, bid)
            return {"ok": True, "url": pg.url, "title": titles[bid], "status": resp.status if resp else None,
                    **({"wall": wall, "note": browser_access.words("wall")} if wall else {})}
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
            if bid.endswith(VERIFY_KEY):
                _mark(bid, "verify_close")
                try:
                    probe_close(bid[:-len(VERIFY_KEY)], kill=True)
                except Exception as e:
                    print(f"[browser] {bid}: the stuck verify browser not closed cleanly: {type(e).__name__}",
                          flush=True)
                finally:
                    _mark(None)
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
            cmd, a, fut = _q.get(timeout=0.02 if casts or routed or guarded_net or probes or recording or pumped()
                                 or any(r.waits() or not r.left for r in returns.values()) else 0.5)
        except queue.Empty:
            try:
                if probes:
                    probe_sweep()
                maintain()
            except Exception as e:
                print(f"[browser] maintain failed: {e}", flush=True)
            finally:
                _mark(None)
                if _stuck:
                    unstick()
            if contexts or casts or probes:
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
                                bool(k_.get("captchas")) != cloud_browser.captchas_for(b_)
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
        if cmd == "signin_peek":
            b_ = a.get("business_id") or ""
            _mark(b_, "signin_peek")
            try:
                pg_ = (run_tab.get(b_) or {}).get(a.get("tab_of") or "") or pages.get(b_)
                open_ = robot_may("signin_probe", b_)[0] and b_ in contexts and pg_ is not None and pg_ is pages.get(b_) and \
                    not pg_.is_closed() and closed_cur.get(b_) is None and b_ not in reloaded and b_ not in cur_gone and \
                    not handed(b_) and not cloud_dead(b_) and not chrome_blank(b_, pg_)
                fut.set_result({"open": True, **probe_state(pg_, None)} if open_ else {"open": False})
            except Exception as e:
                fut.set_exception(RuntimeError(type(e).__name__))
            finally:
                _mark(None)
                if _stuck:
                    unstick()
            continue
        if cmd == "persist":
            _mark(a.get("business_id") or "_global", "persist")
            try:
                save_session(a.get("business_id") or "_global")
                save_storage(a.get("business_id") or "_global", full=True)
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
        if cmd in VERIFY_CMDS:
            b_ = str(a.get("business_id") or "")
            key_ = f"{b_}{VERIFY_KEY}"
            n_ = _mark(key_, cmd if cmd != "signin_do" else f"signin_do {a.get('op') or ''}".strip())
            try:
                fut.set_result(probe_cmd(cmd, a, b_))
            except Exception as e:
                st_ = _stuck.get(key_)
                if st_ is not None and st_.get("n") == n_:
                    e = Temporary(WORDS["verify_stuck"].format(held=_span(st_["at"] - st_["since"])))
                elif not isinstance(e, (ValueError, Temporary)):
                    e = RuntimeError(cloud_browser.redact((str(e) or type(e).__name__).split("Call log:", 1)[0]
                                                          .strip()))
                fut.set_exception(e)
            finally:
                _mark(None)
                if _stuck:
                    unstick()
            continue
        if cmd == "shutdown":
            for b_ in list(probes):
                try:
                    probe_close(b_)
                except Exception as e:
                    print(f"[browser] {b_}: verify browser not closed at shutdown: {type(e).__name__}", flush=True)
            for b_ in list(contexts):
                try:
                    close(b_, why="shutdown", storage=False)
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
            n_ = _mark(bid, a.get("_robot_cmd") or cmd,
                       a.get("run_id") if a.get("actor") == "robot" else None)
            who_now[0] = "robot" if a.get("actor") == "robot" or cmd in browser_access.APP_ONLY else "member"
            cmd_now[0] = cmd
            cls_now[0] = a.get("_lease_class")
            run_now[0] = a.get("run_id")
            access_now[0] = str(a.get("access_site") or "")
            _last_use[bid] = time.time()
            if a.get("actor") == "robot" or cmd in ("mark_read", "grant_open"):
                ok, why = robot_may(a.get("_robot_cmd") or cmd, bid)
                if not ok:
                    fut.set_exception(HumanInControl(why))
                    continue
            manual = bool(a.get("manual"))
            if (a.get("actor") == "robot" or manual) and _pay_over(bid, a.get("run_id")):
                fut.set_exception(ValueError(WORDS["pay_ended"]))
                continue
            if cmd == "close":
                close(bid, keep_session=not a.get("forget"), why="deleted" if a.get("forget") else "closed")
                if a.get("forget"):
                    if bid in probes:
                        try:
                            probe_close(bid)
                        except Exception as e:
                            print(f"[browser] {bid}: verify browser not closed: {type(e).__name__}", flush=True)
                    cloud_browser.forget(bid)
                    shutil.rmtree(config.HOME / "browser" / bid, ignore_errors=True)
                fut.set_result({"ok": True})
                continue
            if a.get("actor") == "robot" and not manual and bid != BOT_BID:
                own_tab(bid, cmd, a.get("run_id"))
            elif (manual or cmd == "cast") and bid in _handed_by:
                asked_tab(bid, cmd)
            if cmd not in ("cast", "snap", "persist"):
                last_cmd[bid] = time.time()
            if a.get("actor") == "robot" and cmd in READ_CMDS and bid in pages and \
                    ((kinds.get(bid) or {}).get("kind") in REMOTE_KINDS or (kinds.get(bid) or {}).get("remote")):
                private_frames(bid)
            if bid in guarded_net and bid in pages and cmd in READ_CMDS:
                net_frames(bid)
            robot_cmd = a.get("actor") == "robot" and not manual and bid != BOT_BID
            if cmd in browser_access.APP_ONLY and (a.get("actor") == "robot" or manual):
                raise ValueError(browser_access.words("app_only", cmd=cmd))
            if robot_cmd and bid in pages:
                provider_guard(bid, cmd)
            m = marks_of(bid, a)
            if m is not None:
                a = {**(m.before(cmd, a) if a.get("marks") or robot_cmd else a), "_marks": m}
            elif robot_cmd:
                closed_guard(bid, cmd, a)
            _busy.add(bid)
            limited_now.pop(bid, None)
            t_cmd = time.time()
            agent_in = manual and bool(a.get("not_member")) and bid != BOT_BID
            if agent_in:
                agent_quiet[bid] = float("inf")
            elif manual:
                agent_quiet.pop(bid, None)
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
                if agent_in:
                    agent_quiet[bid] = time.monotonic() + REC_AGENT_QUIET_S
            if (kinds.get(bid) or {}).get("kind") in REMOTE_KINDS and bid in pages:
                private_frames(bid)
            if bid in guarded_net and bid in pages:
                net_frames(bid, refuse=cmd != "tabs")
                blocked = take_net_blocks(bid)
                if blocked and isinstance(res, dict):
                    res = {**res, "blocked": blocked}
            if m is not None and (a.get("marks") or robot_cmd) and bid in contexts:
                res = access_after(bid, m, cmd, res)
            if robot_cmd:
                keep_tab(bid, cmd, a.get("run_id"))
            if bid in contexts:
                note_stack(bid)
            if manual and bid in casts and on_member(bid) and cmd in BLIND_CMDS | {"open", "nav", "tab"}:
                try:
                    snap(bid)
                except Exception:
                    pass
            remember(bid)
            _busy.discard(bid)
            if robot_cmd:
                res = provider_after(bid, cmd, res)
                if m is None:
                    res = closed_guard(bid, cmd, a, res)
            elif bid != BOT_BID and bid in pages and isinstance(res, dict) and cmd in ("open", "mouse", "key", "nav",
                                                                                         "tab", "done_tab", "close_tab"):
                gate_note(bid, pages[bid].url)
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
            if m is not None:
                res = res if cmd == "mark_read" else m.deep(res)
            elif a.get("mask"):
                res = browser_forms.Hide(a["mask"]).deep(res)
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
                hide = _marked.get(b_) or (browser_forms.Hide(a["mask"]) if a.get("mask") else None)
                fut.set_exception(e if hide is None else hide.error(e))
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
        if mask_cart_links(u) != u or url_masked(u):
            return f"{parts.scheme}://{parts.netloc}/"
        if parts.query and _ACTION_Q.search(parts.query):
            return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        pass
    return u


PICTURE_JS = """e => {
  const i = e.matches('img') ? e : e.querySelector('img');
  return i && {src: i.currentSrc || i.src || '', alt: i.alt || '', w: i.naturalWidth, h: i.naturalHeight};
}"""


def page_picture(pg, selector: str, want: str = "", most: int = 0) -> dict:
    i = pg.wait_for_selector(selector, state="attached", timeout=10000).evaluate(PICTURE_JS)
    if not i or not i["src"]:
        raise ValueError(WORDS["picture_none"])
    if not i["w"]:
        raise ValueError(WORDS["picture_loading"])
    inside = i["src"].startswith("data:")
    src = "data:" if inside else i["src"]
    if not want:
        return {"url": pg.url, "src": src, "alt": i["alt"][:500], "w": i["w"], "h": i["h"]}
    if src != want:
        raise ValueError(WORDS["picture_other"])
    data = ""
    if inside:
        head, _, body = i["src"].partition(",")
        data = body if head.endswith(";base64") else base64.b64encode(urllib.parse.unquote_to_bytes(body)).decode()
    else:
        cdp = pg.context.new_cdp_session(pg)
        try:
            cdp.send("Page.enable")
            frames, name = [cdp.send("Page.getResourceTree")["frameTree"]], want.split("#", 1)[0]
            for f in frames:
                frames += f.get("childFrames") or []
                if any(r.get("url") == name for r in f.get("resources") or []):
                    got = cdp.send("Page.getResourceContent", {"frameId": f["frame"]["id"], "url": name})
                    data = got["content"] if got.get("base64Encoded") else base64.b64encode(
                        got["content"].encode()).decode()
                    break
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
    if not data:
        raise ValueError(WORDS["picture_gone"])
    if most and len(data) * 3 // 4 > most + 2:
        raise ValueError(WORDS["picture_big"].format(mb=most >> 20))
    return {"data": data}


def _masked(text: Any, bid: str | None = None) -> str:
    try:
        from .sizing import mask_cart_links
        out = _unflag(mask_cart_links(text))
        out = cloud_browser.redact(out) if any(v in out for v in cloud_browser.secret_values()) else out
        from . import vault
        out = vault.redact(out) if out and vault._generated else out
        return vault.redact_business(out, bid) if out and bid else out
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


def robot_used_at(bid: str, within_s: float, skip=None) -> float:
    now = time.time()
    seen = {rid: ts for rid, ts in (_robot_use.get(bid) or {}).items() if now - ts <= within_s}
    if not seen:
        return 0.0
    marks = ",".join("?" for _ in seen)
    try:
        live = [r["id"] for r in db.q(f"SELECT id FROM runs WHERE id IN ({marks}) AND status IN ('queued','running')",
                                      list(seen))]
    except Exception:
        return 0.0
    return max((seen[rid] for rid in live if not (skip and skip(rid))), default=0.0)


def _flag_link(url: str | None) -> None:
    if not url:
        return
    mask_url(url)
    try:
        from . import vault
        vault.remember_generated(url, MASKED_TOKEN_TTL_S)
    except Exception:
        pass


def call(cmd: str, timeout: float = 90, **args: Any) -> dict:
    if args.get("business_id") == BOT_BID and cmd not in NO_LAUNCH_CMDS and BOT_BID not in _backends:
        why = bot_hold()
        if why:
            raise Held(f"the bot's browser waits: {why}")
    if cmd == "open" and args.get("mask_url") and not args.get("manual"):
        _flag_link(args.get("url"))
    fut: Future = Future()
    _put(cmd, args, fut, start=True)
    try:
        res = fut.result(timeout=timeout)
    except TimeoutError:
        if fut.cancel():
            raise Busy(f"browser busy: `{cmd}` waited {timeout:.0f} s for the shared browser worker"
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
            if cmd == "close":
                _robot_use[bid].pop(rid)
    if bid == BOT_BID:
        return res
    if cmd == "shot":
        events.emit("tool", _masked(f"browser screenshot: {res.get('title') or ''} {res.get('url')}", bid), run_id=rid,
                    business_id=bid, data={"screenshot_id": res["screenshot_id"]})
        events.state(bid, "browser")
    elif cmd == "open" and args.get("mask_url") and not args.get("manual"):
        from . import mailbox
        events.emit("tool", mailbox.words("console_link", name=args.get("vault_name") or ""), run_id=rid,
                    business_id=bid)
    elif cmd in ("open", "click", "nav", "mouse", "upload", "submit", "check") and not args.get("manual") and \
            not args.get("look"):
        events.emit("tool", f"browser {cmd}: {_masked(res.get('url'), bid)}", run_id=rid, business_id=bid)
    return res


def mark_read(bid: str, *, n: int | None = None, selector: str = "", download: str = "", hosts: Any = (), timeout: float = 60) -> dict:
    return call("mark_read", timeout, business_id=bid, marks=True, hosts=list(hosts),
                **({"n": n} if n is not None else {"download": download} if download else {"selector": selector}))


def expect_return(bid: str, address: str, gid: int, hook: Any, ttl_s: float) -> dict:
    """The answer to approval `gid` (connections.grant) is caught in the business's browser before it leaves: `hook(query)` is called once, in a thread of its own."""
    from . import connections
    if not connections.offered():
        raise ValueError(browser_access.words("off"))
    g = db.q1("SELECT state_sha FROM registration_grants WHERE id=? AND business_id=? AND used_at IS NULL", (gid, bid))
    if not g:
        raise ValueError(browser_access.words("return_first"))
    return call("expect_return", 60, business_id=bid, marks=True, address=address, state_sha=g["state_sha"], hook=hook, ttl_s=ttl_s)


def end_return(bid: str) -> dict:
    """Nobody waits for the approval any more: an answer that still comes is stopped and dropped."""
    return call("end_return", 60, business_id=bid) if backend_of(bid) else {"ok": True}


def open_approval(bid: str, url: str, wait_s: float = 45) -> dict:
    _flag_link(url)
    return call("grant_open", wait_s + 45, business_id=bid, marks=True, url=url, wait_s=wait_s)


def _signin_context(bid: str) -> bool:
    try:
        with _clock:
            if bid in recording or _rec_off.get(bid) is not None or (_control.get(bid) or {}).get("task"):
                return True
        return _open_handoff(bid) is not None
    except Exception:
        return True


def manual(bid: str, cmd: str, *, member: bool = True, **args: Any) -> dict:
    take(bid, member=member)
    link_ahead(bid, cmd, args.get("url") if cmd == "open" else None, initiator="member")
    res = call(cmd, business_id=bid, manual=True, timeout=60, **args, **({} if member else {"not_member": True}))
    if cmd in ("open", "nav", "tab_new") and res.get("url") and bid != BOT_BID:
        u_ = str(res.get("url") or "")
        if re.match(r"^https?://", u_, re.I) and _signin_context(bid):
            try:
                from . import signin_record
                p_ = urllib.parse.urlsplit(u_)
                u_ = f"{p_.scheme}://{p_.netloc.rsplit('@', 1)[-1]}" + signin_record.filter_path(p_.path)
            except ValueError:
                u_ = ""
        events.emit("tool", f"member navigated the browser: {_masked(u_, bid)}", business_id=bid)
    return res


def forget(bid: str) -> None:
    """A deleted business: close its Chromium and remove the profile."""
    _forgotten.add(bid)
    _frames.pop(bid, None)
    _control.pop(bid, None)
    with _clock:
        recording.pop(bid, None)
        _rec_off.pop(bid, None)
        _agent_since.pop(bid, None)
        _rec_checked.pop(bid, None)
    _robot_use.pop(bid, None)
    _handed_by.pop(bid, None)
    _shared.discard(bid)
    _gate_said.pop(bid, None)
    _gate_on.pop(bid, None)
    _storage_log.pop(bid, None)
    _refused.pop(bid, None)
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
        _handed_by.pop(bid, None)


def own_tab(bid: str, run_id: str | None) -> None:
    """The tab run `run_id` works in is the business's current one now, before the app reads which page that run hands to the member: another robot may have worked in another tab since."""
    if run_id and bid in _shared and backend_of(bid):
        with contextlib.suppress(Exception):
            call("page_url", business_id=bid, run_id=run_id, actor="robot", _robot_cmd="handoff", timeout=20)


def handed_tab(bid: str, run_id: str | None) -> None:
    """Run `run_id` handed its page over: until the pin goes the member sees that tab, whichever robot works in another one meanwhile (the worker's asked_tab)."""
    if run_id:
        _handed_by[bid] = run_id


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


def given_back_page(bid: str | None) -> str:
    left = _left.get((str(bid or ""), cloud_browser.MEMBER)) if not _backends.get(str(bid or "")) else None
    if left and left.get("why") == "given_back" and time.time() - left["at"] < PARKED_S and left.get("tabs"):
        return left["tabs"][min(left["cur"], len(left["tabs"]) - 1)]
    return ""


def _note_refused(bid: str, url: str, title: str | None, status: int | None) -> bool:
    """The worker's record of a page load: whether the business's page is the site's refusal page."""
    if cloud_browser.refused_of(title, status):
        _refused[bid] = url
        return True
    _refused.pop(bid, None)
    return False


def refused_site(bid: str) -> str:
    """The site whose refusal page the business's browser shows now, or '' (a page it moved on to by a click is not)."""
    u = _refused.get(bid)
    return cloud_browser.site_of(u) if u and page_url(bid) == u else ""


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
    left = given_back_page(bid) if not (cmd == "open" and url) else ""
    if left:
        return member_target(bid, left) == cloud_browser.MEMBER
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


def local_installed() -> bool:
    """Whether this machine has the robots' own browser."""
    return True


def on_member(bid: str | None) -> bool:
    """The business's browser is open on the member's own computer."""
    return bool(bid) and (_backends.get(str(bid)) or {}).get("kind") == cloud_browser.MEMBER


def handoff_member(bid: str, mode: str, device: str, inferred: bool = False) -> None:
    _member_handoff[bid] = {"mode": mode, "device": device, "at": time.time(),
                            **({"inferred": True} if inferred else {})}
    _rec_drop(bid)
    handoff_pin(bid)
    take(bid)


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
