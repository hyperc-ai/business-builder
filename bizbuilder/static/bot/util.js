
import { detect, lang, t } from "./i18n.js";

export const S = { boot: null, chatId: null, chats: new Map(), waking: false, gate: "", gmailAway: false };

const bus = new EventTarget();
export function emit(name, detail) { bus.dispatchEvent(new CustomEvent(name, { detail })); }
export function on(name, fn) { const f = e => fn(e.detail); bus.addEventListener(name, f); return () => bus.removeEventListener(name, f); }

const PERSON_WINDOW_MS = 600000;
let personAt = Date.now();
for (const ev of ["pointerdown", "keydown", "wheel", "touchstart"]) {
  addEventListener(ev, () => { personAt = Date.now(); }, { capture: true, passive: true });
}
export const personHere = () => !document.hidden && Date.now() - personAt < PERSON_WINDOW_MS;
const personIdle = () => Math.max(0, Math.round((Date.now() - personAt) / 1000));

export function timeZone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; }
}

export function headers(background = false) {
  const active = !background && personHere();
  const hd = { "X-HCB-UI": "1", "X-HCB-Client": "app", "X-HCB-Active": active ? "1" : "0", "X-HCB-Lang": detect() };
  if (active) hd["X-HCB-Idle"] = String(personIdle());
  const tz = timeZone();
  if (tz) hd["X-HCB-TZ"] = tz;
  return hd;
}

export class ApiError extends Error {
  constructor(status, detail, body = null) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
    this.status = status; this.detail = detail; this.body = body;
    this.state = body && typeof body === "object" && typeof body.state === "string" ? body.state : "";
  }
  get retryable() { return this.status === 0 || [409, 502, 503, 504].includes(this.status) || this.state === "waking"; }
}

export function rawFetch(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { ...headers(!!opts.background), ...(opts.headers || {}) }, cache: "no-store" };
  if (opts.signal) init.signal = opts.signal;
  if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  return fetch(path, init);
}

export async function api(path, opts = {}) {
  let r;
  try {
    r = await rawFetch("api/" + String(path).replace(/^\//, ""), { ...opts, method: opts.method || (opts.body !== undefined ? "POST" : "GET") });
  } catch (e) {
    if (e && e.name === "AbortError") throw e;
    throw new ApiError(0, e && e.message ? e.message : "network error");
  }
  if (r.ok && opts.as === "blob") {
    let b;
    try { b = await r.blob(); } catch (e) { throw new ApiError(0, e && e.message ? e.message : "network error"); }
    if (S.waking) setWaking(false);
    return b;
  }
  const txt = await r.text().catch(() => "");
  let data = null;
  try { data = txt ? JSON.parse(txt) : null; } catch { data = txt; }
  if (!r.ok) {
    let d = data && typeof data === "object" && data.detail !== undefined ? data.detail : data;
    const err = new ApiError(r.status, d || r.statusText, data && typeof data === "object" ? (data.detail && typeof data.detail === "object" ? { ...data, ...data.detail } : data) : null);
    const signin = r.status === 401 && ((r.headers.get("X-HyperC-Auth") || "").trim().toLowerCase() === "sign-in" || err.state === "signin");
    if (signin) { emit("gate", "signin"); signInAgain(); }
    else if (err.state === "waking") setWaking(true);
    else if (err.state === "no_plan" || err.state === "trial_ended") emit("gate", err.state);
    throw err;
  }
  if (S.waking) setWaking(false);
  return data;
}

export function setWaking(on) {
  if (S.waking === !!on) return;
  S.waking = !!on;
  emit("waking", S.waking);
}

const SIGN_IN_KEY = "hcb.bot.signin.reload";
export function signInAgain() {
  if (!personHere()) return false;
  try {
    const last = Number(sessionStorage.getItem(SIGN_IN_KEY) || 0);
    if (Date.now() - last < 60000) return false;
    sessionStorage.setItem(SIGN_IN_KEY, String(Date.now()));
  } catch { return false; }
  location.reload();
  return true;
}

export const sleep = ms => new Promise(r => setTimeout(r, ms));
export const BACKOFF_S = [1, 2, 5, 10, 30];

export function sseParser(onEvent, onRetry) {
  let buf = "", data = [], type = "", lastId = "";
  const line = l => {
    if (l === "") {
      if (data.length) onEvent({ type: type || "message", data: data.join("\n"), lastEventId: lastId });
      data = []; type = "";
      return;
    }
    if (l[0] === ":") return;
    const i = l.indexOf(":");
    const field = i < 0 ? l : l.slice(0, i);
    let value = i < 0 ? "" : l.slice(i + 1);
    if (value[0] === " ") value = value.slice(1);
    if (field === "data") data.push(value);
    else if (field === "event") type = value;
    else if (field === "id") { if (!value.includes("\0")) lastId = value; }
    else if (field === "retry") { if (/^\d+$/.test(value) && onRetry) onRetry(Number(value)); }
  };
  return chunk => {
    buf += String(chunk || "");
    const re = /\r\n|\r|\n/g;
    let at = 0, m;
    while ((m = re.exec(buf))) {
      if (m[0] === "\r" && m.index === buf.length - 1) break;
      line(buf.slice(at, m.index));
      at = re.lastIndex;
    }
    buf = buf.slice(at);
  };
}

export function saveBlob(blob, name) {
  const u = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = u;
  a.download = name;
  a.hidden = true;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(u), 60000);
}

export function listOf(r, key) {
  if (Array.isArray(r)) return r;
  if (r && Array.isArray(r[key])) return r[key];
  if (r && Array.isArray(r.items)) return r.items;
  return [];
}

export function h(tag, attrs, ...kids) {
  const el = tag === "svg" || tag === "path" || tag === "circle" ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.setAttribute("class", Array.isArray(v) ? v.filter(Boolean).join(" ") : v);
    else if (k === "text") el.textContent = String(v);
    else if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (k === "dataset") for (const [dk, dv] of Object.entries(v)) el.dataset[dk] = String(dv);
    else if (k === "style") continue;
    else if (k === "value" && "value" in el) el.value = String(v);
    else if (k === "checked" || k === "selected" || k === "disabled" || k === "hidden") el[k] = !!v;
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  append(el, kids);
  return el;
}

function append(el, kids) {
  for (const c of kids) {
    if (c === null || c === undefined || c === false) continue;
    if (Array.isArray(c)) append(el, c);
    else if (c instanceof Node) el.appendChild(c);
    else el.appendChild(document.createTextNode(String(c)));
  }
}

export function safeHref(u) {
  if (typeof u !== "string" || !u.trim()) return null;
  try {
    const x = new URL(u.trim(), document.baseURI);
    return x.protocol === "https:" || x.protocol === "http:" ? x.href : null;
  } catch { return null; }
}

export function openExternal(u) {
  const href = safeHref(u);
  if (!href) return;
  const nat = window.HyperCBotNative;
  if (nat && typeof nat.openExternal === "function") { try { nat.openExternal(href); return; } catch (e) { console.warn("openExternal", e); } }
  window.open(href, "_blank", "noopener,noreferrer");
}

export function link(u, text) {
  const href = safeHref(u);
  if (!href) return document.createTextNode(text || String(u || ""));
  const a = h("a", { href, target: "_blank", rel: "noopener noreferrer" }, text || u);
  a.addEventListener("click", e => {
    const nat = window.HyperCBotNative;
    if (nat && typeof nat.openExternal === "function") { e.preventDefault(); openExternal(href); }
  });
  return a;
}

const URL_RE = /\bhttps?:\/\/[^\s<>"'`]+/gi;
export function linkify(text) {
  const frag = document.createDocumentFragment();
  const s = String(text ?? "");
  let at = 0;
  for (const m of s.matchAll(URL_RE)) {
    let u = m[0];
    const trail = u.match(/[.,;:!?)\]}»"']+$/);
    if (trail) u = u.slice(0, -trail[0].length);
    if (m.index > at) frag.appendChild(document.createTextNode(s.slice(at, m.index)));
    frag.appendChild(link(u, u));
    at = m.index + u.length;
  }
  if (at < s.length) frag.appendChild(document.createTextNode(s.slice(at)));
  return frag;
}

export function hostOf(u) {
  try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; }
}

export function when(ts) {
  if (!ts) return "";
  const n = Number(ts);
  if (!isFinite(n)) return "";
  const d = new Date(n > 1e12 ? n : n * 1000);
  const now = new Date();
  const loc = lang();
  try {
    const time = d.toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit" });
    if (d.toDateString() === now.toDateString()) return time;
    if (Math.abs(d - now) < 6 * 86400000) return `${d.toLocaleDateString(loc, { weekday: "short" })} ${time}`;
    return d.toLocaleDateString(loc, { year: "numeric", month: "short", day: "numeric" }) + " " + time;
  } catch { return d.toISOString().slice(0, 16).replace("T", " "); }
}

export function toast(text, ms = 4000) {
  const box = document.getElementById("toasts");
  if (!box) return;
  const el = h("div", { class: "toast", role: "status" }, String(text || ""));
  box.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

export function errorWords(e) {
  if (!e) return "";
  const d = e.detail !== undefined ? e.detail : e.message;
  if (typeof d === "string") return d;
  if (d && typeof d === "object") {
    for (const k of ["said", "words", "detail", "message", "code"]) if (typeof d[k] === "string" && d[k]) return d[k];
    return "";
  }
  return typeof e.message === "string" ? e.message : "";
}

export function sheet(title, content, { onClose } = {}) {
  const root = document.getElementById("modal-root");
  const close = () => { wrap.remove(); document.removeEventListener("keydown", esc); if (onClose) onClose(); };
  const esc = e => { if (e.key === "Escape") close(); };
  const wrap = h("div", { class: "modal" },
    h("div", { class: "modal-scrim", on: { click: close } }),
    h("div", { class: "modal-box", role: "dialog", "aria-modal": "true", "aria-label": title },
      h("div", { class: "modal-head" },
        h("div", { class: "modal-title" }, title),
        h("button", { class: "icon-btn", type: "button", "aria-label": t("close"), on: { click: close } }, "✕")),
      content));
  root.appendChild(wrap);
  document.addEventListener("keydown", esc);
  return { close, el: wrap };
}

export function newClientId() {
  try { if (crypto.randomUUID) return crypto.randomUUID(); } catch {  }
  const b = new Uint8Array(16);
  crypto.getRandomValues(b);
  return [...b].map(x => x.toString(16).padStart(2, "0")).join("");
}
