
export const $ = (s, r = document) => r.querySelector(s);
export const $$ = (s, r = document) => [...r.querySelectorAll(s)];

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  let tip = null, attn = null;
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else if (k === "html") el.innerHTML = v;
      else if (k === "tip") tip = v;
      else if (k === "attn") attn = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "value") el.value = v;
      else if (k === "checked") el.checked = !!v;
      else el.setAttribute(k, v === true ? "" : v);
    }
  }
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  if (attn !== null) { el.classList.add("attn"); el.style.setProperty("--attn-d", `${attnDelay(attn)}ms`); }
  if (tip) applyTip(el, tip);
  return el;
}

export function predictionNotice(notice, businessId, { compact = false } = {}) {
  try {
    if (!notice || typeof notice !== "object" || Array.isArray(notice) || notice.status !== "superseded" ||
        typeof notice.label !== "string" || !notice.label.trim()) return null;
    const text = typeof notice.text === "string" ? notice.text.trim() : "";
    const bid = typeof businessId === "string" && /^[a-zA-Z0-9_-]{1,128}$/.test(businessId) ? businessId : null;
    const qid = Number.isSafeInteger(notice.question_id) && notice.question_id > 0 ? notice.question_id : null;
    const question = bid && qid ? h("a", { class: "prediction-review", href: `#/b/${encodeURIComponent(bid)}/tasks?q=${qid}`,
      tip: "Review the optional recalculation question; menus and trades can continue" },
      typeof notice.question_label === "string" && notice.question_label.trim() ? notice.question_label : "Review recalculation") : null;
    return h("div", { class: "prediction-notice" + (compact ? " compact" : ""), role: "note", "data-prediction-status": "superseded" },
      h("div", { class: "prediction-heading" }, h("span", { class: "prediction-mark", "aria-hidden": "true" }, "i"),
        h("b", null, notice.label)),
      text ? h("div", { class: "prediction-explanation" }, text) : null,
      question);
  } catch (_) {
    return null;
  }
}

const ATTN = new Map();
export function attnDelay(key) {
  if (key === true) return 0;
  const now = Date.now();
  if (!ATTN.has(key)) {
    ATTN.set(key, now);
    if (ATTN.size > 2000) ATTN.delete(ATTN.keys().next().value);
  }
  return Math.min(0, ATTN.get(key) - now);
}
const RISE = new Map();
export function attnRise(surface, n) {
  const r = RISE.get(surface);
  if (!r || n > r.n) RISE.set(surface, { n, key: `${surface}#${n}#${Date.now()}` });
  else r.n = n;
  return RISE.get(surface).key;
}

export const TOUCH = typeof matchMedia === "function" && matchMedia("(hover: none)").matches;
const HOLDS_BADGE = new Set(["BUTTON", "A", "SUMMARY", "LABEL"]);
let tipEl = null, tipTimer = null;

export function hideTip() {
  clearTimeout(tipTimer);
  if (tipEl) { tipEl.remove(); tipEl = null; }
}

export function showTip(anchor, text) {
  hideTip();
  tipEl = document.createElement("div");
  tipEl.className = "tippop";
  tipEl.setAttribute("role", "tooltip");
  tipEl.textContent = text;
  document.body.appendChild(tipEl);
  const r = anchor.getBoundingClientRect(), w = tipEl.offsetWidth, ht = tipEl.offsetHeight;
  const x = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8);
  let y = r.top - ht - 8;
  if (y < 8) y = r.bottom + 8;
  tipEl.style.left = `${x}px`; tipEl.style.top = `${y}px`;
  tipTimer = setTimeout(hideTip, 6000);
  setTimeout(() => document.addEventListener("pointerdown", hideTip, { once: true }), 0);
}

function tipBadge(text) {
  const q = document.createElement("span");
  q.className = "tipq";
  q.textContent = "?";
  q.setAttribute("aria-hidden", "true");
  const stop = e => { e.preventDefault(); e.stopPropagation(); };
  q.addEventListener("pointerdown", stop);
  q.addEventListener("mousedown", stop);
  q.addEventListener("click", e => { stop(e); showTip(q, q._tip); });
  q._tip = text;
  return q;
}

export function applyTip(el, text) {
  if (!el || !text) return el;
  el.dataset.tip = text;
  if (!el.getAttribute("title")) el.setAttribute("title", text);
  if (TOUCH && HOLDS_BADGE.has(el.tagName)) {
    const q = el.querySelector(":scope > .tipq");
    if (q) q._tip = text; else el.appendChild(tipBadge(text));
  }
  return el;
}

export function setText(el, text) {
  const q = el.querySelector(":scope > .tipq");
  el.textContent = text;
  if (q) el.appendChild(q);
  return el;
}

export const COMMON_TIPS = {
  "cancel": "Close this without changing anything",
  "close": "Close this panel",
  "save": "Save the changes in this section",
  "confirm": "Do it — the robot is instructed right away",
  "refresh": "Load the latest data again",
  "open": "Open it",
  "delete": "Delete it — asks you to confirm first",
  "go": "Send this to the robot",
  "answer": "Send your answer — the robot acts on it at once, or at its next run when it is only about later",
  "dismiss": "Close this question without answering; the robot is not resumed",
  "add": "Add this item",
  "reset": "Start over from a clean state",
  "pause": "Stop this robot's work; nothing runs until you resume",
  "resume": "Let the robot continue where it stopped",
  "run now": "Run it once now, outside its schedule",
  "read more": "Show the full description",
  "less": "Hide the full description",
  "history": "Every thinking process, including closed ones",
  "reveal": "Show the stored secret on screen",
  "log in": "Log in with your P34 key",
  "log out": "Forget the P34 key on this machine",
  "‹ prev": "Previous page",
  "next ›": "Next page",
  "use it": "Use the robot's recommendation",
  "×": "Close",
};

function labelOf(el) {
  let t = "";
  for (const n of el.childNodes) if (!(n.nodeType === 1 && n.classList.contains("tipq"))) t += n.textContent;
  return t.replace(/\s+/g, " ").trim();
}

function autoTip(root) {
  const list = root.matches && root.matches("button, a.btn, summary") ? [root] : [];
  if (root.querySelectorAll) list.push(...root.querySelectorAll("button, a.btn, summary"));
  for (const el of list) {
    if (el.dataset.tip || el.classList.contains("tipq")) continue;
    const label = labelOf(el);
    const t = el.getAttribute("title") || el.getAttribute("aria-label") || COMMON_TIPS[label.toLowerCase()] || "";
    if (t) applyTip(el, t);
  }
}

if (typeof MutationObserver === "function" && typeof document !== "undefined") {
  new MutationObserver(muts => { for (const m of muts) for (const n of m.addedNodes) if (n.nodeType === 1) autoTip(n); })
    .observe(document.documentElement, { childList: true, subtree: true });
}

export const bus = new EventTarget();
export function onBus(type, fn) { const f = e => fn(e.detail); bus.addEventListener(type, f); return () => bus.removeEventListener(type, f); }

export const PAGE = { nav: 0 };
export const stale = nav => nav !== PAGE.nav;
const leaving = new Set();
export function onLeave(fn) { leaving.add(fn); return () => leaving.delete(fn); }
export function leavePage() {
  const fns = [...leaving];
  leaving.clear();
  for (const fn of fns) { try { fn(); } catch (e) { console.warn("leave", e); } }
}

export function lifecycle(root) {
  const L = { dead: false, seen: false, t0: Date.now(), timers: [], offs: [] };
  L.alive = () => {
    if (L.dead) return false;
    if (root.isConnected) { L.seen = true; return true; }
    if (L.seen || Date.now() - L.t0 > 60000) L.dispose();
    return !L.dead;
  };
  const unleave = onLeave(() => L.dispose());
  L.dispose = () => { if (!L.dead) { L.dead = true; L.timers.forEach(clearInterval); L.offs.forEach(f => f()); unleave(); } };
  L.every = (ms, fn) => L.timers.push(setInterval(() => { if (L.alive() && root.isConnected) fn(); }, ms));
  L.on = off => L.offs.push(off);
  L.every(1000, () => {});
  return L;
}

export const MOTION = { idleMs: 0, last: Date.now(), still: false };
function setStill(on) { if (MOTION.still !== on) { MOTION.still = on; document.documentElement.classList.toggle("still", on); } }
function wake() { MOTION.last = Date.now(); if (MOTION.still && !document.hidden) setStill(false); }
function idleCheck() { if (!MOTION.still && (document.hidden || (MOTION.idleMs > 0 && Date.now() - MOTION.last > MOTION.idleMs))) setStill(true); }
if (typeof window !== "undefined" && typeof document !== "undefined") {
  for (const t of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart", "focus"]) window.addEventListener(t, wake, { capture: true, passive: true });
  document.addEventListener("visibilitychange", () => (document.hidden ? setStill(true) : wake()));
}

const MOTION_KEY = "hcb.motion";
const MOTION_CHOICES = ["on", "system", "off"];
const RM_MQ = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
let motionChoice = null;
export const systemReducesMotion = () => !!(RM_MQ && RM_MQ.matches);
export function motionPref() {
  if (motionChoice) return motionChoice;
  try { const v = localStorage.getItem(MOTION_KEY); if (MOTION_CHOICES.includes(v)) return v; } catch {  }
  return "on";
}
export function calm() { const p = motionPref(); return p === "off" || (p === "system" && systemReducesMotion()); }
function applyMotion() { if (typeof document !== "undefined") document.documentElement.classList.toggle("calm", calm()); }
export function setMotionPref(v) {
  if (!MOTION_CHOICES.includes(v)) return;
  motionChoice = v;
  try { localStorage.setItem(MOTION_KEY, v); } catch {  }
  applyMotion();
}
if (RM_MQ && RM_MQ.addEventListener) RM_MQ.addEventListener("change", applyMotion);
applyMotion();

export function svg(tag, attrs, parent) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const k in attrs || {}) el.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(el);
  return el;
}

export class ApiError extends Error {
  constructor(status, detail, body = null) { super(typeof detail === "string" ? detail : JSON.stringify(detail)); this.status = status; this.detail = detail; this.body = body; }
}

const PERSON_WINDOW_MS = 600000;
const TOUCH_EVENTS = ["pointerdown", "keydown", "wheel", "touchstart"];
let personAt = Date.now();
for (const ev of TOUCH_EVENTS) addEventListener(ev, () => { personAt = Date.now(); }, { capture: true, passive: true });
export const personHere = () => !document.hidden && Date.now() - personAt < PERSON_WINDOW_MS;
const personIdle = () => Math.max(0, Math.round((Date.now() - personAt) / 1000));

const SIGN_IN_AGAIN_MS = 60000;
const SIGN_IN_KEY = "hcb.signin.reload";
let signInWords = null, signInWaits = false;
function showSignInWords(words) {
  const box = document.getElementById("toasts");
  if ((signInWords && signInWords.isConnected) || !box) return;
  signInWords = h("div", { class: "toast warn signin" }, words || "Your HyperC sign-in ended — sign in again to go on.");
  box.appendChild(signInWords);
}
export function signInAgain(words) {
  if (!personHere()) {
    showSignInWords(words);
    if (!signInWaits) {
      signInWaits = true;
      const back = () => {
        if (!personHere()) return;
        signInWaits = false;
        for (const ev of TOUCH_EVENTS) removeEventListener(ev, back, true);
        document.removeEventListener("visibilitychange", back);
        signInAgain(words);
      };
      for (const ev of TOUCH_EVENTS) addEventListener(ev, back, { capture: true, passive: true });
      document.addEventListener("visibilitychange", back);
    }
    return false;
  }
  try {
    const last = Number(sessionStorage.getItem(SIGN_IN_KEY) || 0);
    if (Date.now() - last < SIGN_IN_AGAIN_MS) { showSignInWords(words); return false; }
    sessionStorage.setItem(SIGN_IN_KEY, String(Date.now()));
  } catch { showSignInWords(words); return false; }
  location.reload();
  return true;
}

export async function api(path, opts = {}) {
  const init = { method: opts.method || (opts.body !== undefined ? "POST" : "GET"), headers: { "X-HCB-UI": "1", "X-HCB-Client": "app" } };
  init.headers["X-HCB-Active"] = personHere() ? "1" : "0";
  if (init.headers["X-HCB-Active"] === "1") init.headers["X-HCB-Idle"] = String(personIdle());
  if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  if (opts.signal) init.signal = opts.signal;
  const r = await fetch("api/" + path.replace(/^\//, ""), init);
  let data = null;
  const txt = await r.text();
  try { data = txt ? JSON.parse(txt) : null; } catch { data = txt; }
  if (!r.ok) {
    let d = data && data.detail !== undefined ? data.detail : data;
    if (r.status === 401 && (r.headers.get("X-HyperC-Auth") || "").trim().toLowerCase() === "sign-in") {
      if (d && typeof d === "object" && typeof d.message === "string") d = d.message;
      signInAgain(typeof d === "string" ? d : "");
    }
    if (d && d.errors) d = d.errors.join("\n");
    throw new ApiError(r.status, d || r.statusText, data);
  }
  return data;
}

export const isNum = v => typeof v === "number" && isFinite(v);
export function num(v, d) {
  if (!isNum(v)) return "—";
  if (d !== undefined) return v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  const a = Math.abs(v);
  return a >= 1000 ? Math.round(v).toLocaleString("en-US") : a >= 100 ? v.toFixed(1) : a >= 1 ? v.toFixed(2) : v.toFixed(3);
}
export const int = v => isNum(v) ? Math.round(v).toLocaleString("en-US") : "—";
export const usd = (v, d = 2) => isNum(v) ? (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";
let BILLING = "credits";
export function setBilling(mode) { BILLING = mode === "byok" ? "byok" : "credits"; }
export function billingMode() { return BILLING; }
const amount = (v, d) => (v < 0 ? "−" : "") + Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
export const credits = (v, d = 2, short = false) => isNum(v) ? `${amount(v, d)} ${short ? "cr" : (Math.abs(v) === 1 && d === 0 ? "credit" : "credits")}` : "—";
export const llmCost = (v, d = 2, short = false) => BILLING === "byok" ? usd(v, d) : credits(v, d, short);
export function ago(ts) {
  if (!ts) return "—";
  const t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
  if (!isFinite(t)) return String(ts);
  let s = Math.round((Date.now() - t) / 1000);
  const fut = s < 0; s = Math.abs(s);
  const v = s < 60 ? `${s}s` : s < 3600 ? `${Math.round(s / 60)}m` : s < 86400 ? `${Math.round(s / 3600)}h` : `${Math.round(s / 86400)}d`;
  return fut ? `in ${v}` : `${v} ago`;
}
export function when(ts) {
  if (!ts) return "—";
  const d = new Date(typeof ts === "number" ? ts * 1000 : ts);
  return isFinite(d) ? d.toISOString().replace("T", " ").slice(0, 16) + " UTC" : String(ts);
}
export function agoFine(ts) {
  if (!ts) return "—";
  const t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
  if (!isFinite(t)) return String(ts);
  let s = Math.max(0, Math.round((Date.now() - t) / 1000));
  const p = n => String(n).padStart(2, "0");
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${p(s % 60)}s ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${p(Math.floor(s % 3600 / 60))}m ago`;
  return `${Math.floor(s / 86400)}d ${Math.floor(s % 86400 / 3600)}h ago`;
}
export function liveAgo(ts, { prefix = "", fine = true } = {}) {
  const el = document.createElement("span");
  el.className = "liveago";
  el._ago = { ts, prefix, fine };
  el.textContent = prefix + (fine ? agoFine(ts) : ago(ts));
  return el;
}
export function untilFine(ts) {
  const t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
  if (!isFinite(t)) return null;
  const s = Math.round((t - Date.now()) / 1000);
  if (s <= 0) return null;
  const p = n => String(n).padStart(2, "0");
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${p(s % 60)}s`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${p(Math.floor(s % 3600 / 60))}m ${p(s % 60)}s`;
  return `${Math.floor(s / 86400)}d ${Math.floor(s % 86400 / 3600)}h ${p(Math.floor(s % 3600 / 60))}m`;
}
export function untilCoarse(ts, precision = "m") {
  const t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
  if (!isFinite(t)) return null;
  const s = Math.round((t - Date.now()) / 1000);
  if (s <= 0) return null;
  const m = Math.ceil(s / 60);
  if (m < 60) return `${m}m`;
  const hh = Math.floor(m / 60);
  if (hh < 24) return precision === "h" ? `${hh}h` : `${hh}h ${String(m % 60).padStart(2, "0")}m`;
  return `${Math.floor(hh / 24)}d ${hh % 24}h`;
}
const untilLeft = (ts, precision) => precision === "s" ? untilFine(ts) : untilCoarse(ts, precision);
export function liveUntil(ts, { prefix = "", done = "", precision = "s" } = {}) {
  const el = document.createElement("span");
  el.className = "liveuntil";
  el._until = { ts, prefix, done, precision };
  const left = untilLeft(ts, precision);
  el.textContent = left === null ? done : prefix + left;
  el.classList.toggle("due", left === null);
  return el;
}
setInterval(() => {
  idleCheck();
  for (const el of document.querySelectorAll(".liveago")) {
    const a = el._ago; if (!a) continue;
    const t = a.prefix + (a.fine ? agoFine(a.ts) : ago(a.ts));
    if (el.textContent !== t) el.textContent = t;
  }
  for (const el of document.querySelectorAll(".liveuntil")) {
    const u = el._until; if (!u) continue;
    const left = untilLeft(u.ts, u.precision || "s"), t = left === null ? u.done : u.prefix + left;
    if (el.textContent !== t) { el.textContent = t; el.classList.toggle("due", left === null); }
  }
}, 1000);
export const clock = ts => new Date(ts * 1000).toTimeString().slice(0, 8);
export const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const MD_ITEM = /^(\s*)(?:([-*])|(\d{1,9})[.)])\s+(.*)$/;
const mdIndent = s => s.match(/^\s*/)[0].replace(/\t/g, "    ").length;
export function md(src) {
  const lines = String(src || "").replace(/<!--[\s\S]*?-->/g, "").split("\n");
  const out = [], lists = []; let code = false, fence = 0, table = [];
  const inline = s => esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+|mailto:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|\s)(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  const top = () => lists[lists.length - 1];
  const closeTo = depth => { while (lists.length > depth) out.push(`</li></${lists.pop().tag}>`); };
  const flushList = () => closeTo(0);
  const inItem = ind => lists.length > 0 && ind >= lists[0].indent + 2;
  const toItemAt = ind => { while (lists.length > 1 && ind < top().indent + 2) closeTo(lists.length - 1); };
  const item = (ind, tag, n, text) => {
    while (lists.length && ind + 1 < top().indent) closeTo(lists.length - 1);
    const nest = lists.length > 0 && lists.length < 4 && ind >= top().indent + 2;
    if (lists.length && !nest) {
      if (top().tag === tag) { out.push(`</li><li>${inline(text)}`); return; }
      closeTo(lists.length - 1);
    }
    out.push(tag === "ol" && n !== 1 ? `<ol start="${n}">` : `<${tag}>`, `<li>${inline(text)}`);
    lists.push({ tag, indent: ind });
  };
  const goesOn = i => {
    let j = i + 1;
    while (j < lines.length && !lines[j].trim()) j++;
    return j < lines.length && (MD_ITEM.test(lines[j]) || inItem(mdIndent(lines[j])));
  };
  const flushTable = () => {
    if (!table.length) return;
    const rows = table.filter(r => !/^\s*\|?\s*:?-{2,}/.test(r));
    out.push("<table>" + rows.map((r, i) => "<tr>" + r.replace(/^\s*\||\|\s*$/g, "").split("|")
      .map(c => i === 0 ? `<th>${inline(c.trim())}</th>` : `<td>${inline(c.trim())}</td>`).join("") + "</tr>").join("") + "</table>");
    table = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i], l = raw.replace(/\s+$/, ""), ind = mdIndent(l);
    if (code) {
      if (/^\s*```/.test(l)) { out.push("</pre>"); code = false; }
      else out.push(esc(raw.slice(Math.min(fence, raw.match(/^ */)[0].length))));
      continue;
    }
    if (/^\s*```/.test(l)) {
      flushTable();
      if (inItem(ind)) toItemAt(ind); else flushList();
      out.push("<pre>"); code = true; fence = raw.match(/^ */)[0].length; continue;
    }
    if (/^\s*\|.*\|\s*$/.test(l)) { flushList(); table.push(l); continue; } else flushTable();
    let m;
    if ((m = l.match(/^(#{1,4})\s+(.*)$/))) { flushList(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); continue; }
    if ((m = l.match(MD_ITEM))) { item(ind, m[2] ? "ul" : "ol", m[2] ? 1 : parseInt(m[3], 10), m[4]); continue; }
    if (lists.length) {
      if (!l.trim() && goesOn(i)) continue;
      if (l.trim() && inItem(ind)) { toItemAt(ind); out.push(`<div>${inline(l.trim())}</div>`); continue; }
      flushList();
    }
    if (!l.trim()) { out.push(""); continue; }
    if (/^---+$/.test(l.trim())) { out.push("<hr>"); continue; }
    if (l.startsWith(">")) { out.push(`<p class="dim">${inline(l.replace(/^>\s?/, ""))}</p>`); continue; }
    out.push(`<p>${inline(l)}</p>`);
  }
  if (code) out.push("</pre>");
  flushTable(); flushList();
  return out.join("\n");
}

export function toast(msg, level = "info", ms = 5000) {
  const t = h("div", { class: `toast ${level}` }, msg);
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), ms);
  return t;
}

export const apiErrorHooks = [];
export function failed(e) {
  if (e && e.name === "AbortError") return;
  for (const hook of apiErrorHooks) if (hook(e)) return;
  toast(String((e && e.message) || e || "Something went wrong"), "error", 8000);
}

export async function busyButton(btn, fn) {
  if (btn && (btn.disabled || btn.classList.contains("pending"))) return undefined;
  if (btn) { btn.disabled = true; btn.classList.add("pending"); btn.setAttribute("aria-busy", "true"); }
  try { return await fn(); }
  catch (e) { failed(e); return undefined; }
  finally {
    if (btn) { btn.classList.remove("pending"); btn.removeAttribute("aria-busy"); if (!btn._done) btn.disabled = false; }
  }
}
export const busy = fn => e => busyButton(e && e.currentTarget, () => fn(e));
export const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { failed(e); return undefined; } };

export function safeUrl(u, { hash = false, mailto = false } = {}) {
  const s = String(u ?? "").trim();
  if (/^https?:\/\/[^\s"<>\\]+$/i.test(s)) return s;
  if (hash && /^#\/[\w\-/?=&.%]*$/.test(s)) return s;
  if (mailto && /^mailto:[^\s"<>\\]+$/i.test(s)) return s;
  return null;
}

export const cartHref = t => (/^api\/portfolios\/\d+\/cart(\?as=member)?$/.test(String((t && t.open_cart) || "")) ? t.open_cart : null);

const Q_HEAD = /\b([Qq]uestions?)(\s+#?|\s*#)(\d+)(?![\d…]|\.\.\.)/g;
const Q_MORE = /^((?:\s*\(“[^”]{0,400}”\))?(?:\s*,\s*|\s+and\s+|\s*\/\s*))#(\d+)(?![\d…]|\.\.\.)/;
const Q_SKIP = "a, code, pre, textarea, button, input, select, option, script, style";
const keepClick = e => e.stopPropagation();
const qLink = (n, text) => h("a", { href: `#/tasks?q=${n}`, class: "qlink", onclick: keepClick, onkeydown: keepClick, onkeyup: keepClick }, text);
export function linkQuestions(el, { clipped = false } = {}) {
  if (!el || typeof document === "undefined") return el;
  const nodes = [];
  const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (n.parentElement && !n.parentElement.closest(Q_SKIP)) nodes.push(n);
  const last = nodes[nodes.length - 1];
  for (const node of nodes) {
    const s = node.data;
    const parts = [];
    let at = 0;
    Q_HEAD.lastIndex = 0;
    for (let m = Q_HEAD.exec(s); m; m = Q_HEAD.exec(s)) {
      let end = m.index + m[0].length;
      if (clipped && node === last && !s.slice(end).trim()) break;
      if (!m[2].includes("#") && +m[3] < 10) continue;
      const links = [[m.index, end, m[3]]];
      if (m[1].toLowerCase() === "questions") {
        for (let c = Q_MORE.exec(s.slice(end)); c; c = Q_MORE.exec(s.slice(end))) {
          const from = end + c[1].length, to = end + c[0].length;
          if (clipped && node === last && !s.slice(to).trim()) break;
          links.push([from, to, c[2]]);
          end = to;
        }
      }
      for (const [a, b, n] of links) { parts.push(s.slice(at, a), qLink(n, s.slice(a, b))); at = b; }
      Q_HEAD.lastIndex = end;
    }
    if (!parts.length) continue;
    parts.push(s.slice(at));
    node.replaceWith(...parts.filter(x => x !== ""));
  }
  return el;
}
const P_HEAD = /\b([Pp]ortfolios?)(\s+\(?\s*)#(\d+)(?![\w…]|\.\.\.)/g;
const P_MORE = /^(\s*,\s*|\s+and\s+)#(\d+)(?![\w…]|\.\.\.)/;
export function portfolioSpans(s, { clipped = false } = {}) {
  s = String(s ?? "");
  const out = [], cut = to => clipped && !s.slice(to).trim();
  P_HEAD.lastIndex = 0;
  for (let m = P_HEAD.exec(s); m; m = P_HEAD.exec(s)) {
    let end = m.index + m[0].length;
    if (cut(end)) break;
    const many = m[1].toLowerCase() === "portfolios";
    out.push([many || m[2].includes("(") ? end - m[3].length - 1 : m.index, end, +m[3]]);
    if (many) {
      for (let c = P_MORE.exec(s.slice(end)); c; c = P_MORE.exec(s.slice(end))) {
        const from = end + c[1].length, to = end + c[0].length;
        if (cut(to)) break;
        out.push([from, to, +c[2]]);
        end = to;
      }
    }
    P_HEAD.lastIndex = end;
  }
  return out;
}
const pLink = (bid, n, text) => h("a", { href: `#/b/${encodeURIComponent(bid)}/portfolios?p=${n}`, class: "plink",
  onclick: keepClick, onkeydown: keepClick, onkeyup: keepClick }, text);
export function linkPortfolios(el, bid, { clipped = false } = {}) {
  if (!el || !bid || typeof document === "undefined") return el;
  const nodes = [];
  const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (n.parentElement && !n.parentElement.closest(Q_SKIP)) nodes.push(n);
  const last = nodes[nodes.length - 1];
  for (const node of nodes) {
    const s = node.data, spans = portfolioSpans(s, { clipped: clipped && node === last });
    if (!spans.length) continue;
    const parts = [];
    let at = 0;
    for (const [a, b, n] of spans) { parts.push(s.slice(at, a), pLink(bid, n, s.slice(a, b))); at = b; }
    parts.push(s.slice(at));
    node.replaceWith(...parts.filter(x => x !== ""));
  }
  return el;
}

export function clipWords(s, n) {
  s = String(s ?? "");
  if (s.length <= n) return s;
  const cut = s.slice(0, n - 1), sp = cut.lastIndexOf(" ");
  return (sp > n * 0.5 ? cut.slice(0, sp) : cut).replace(/[\s,;:—-]+$/, "") + "…";
}

const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex='-1'])";
const shown = e => (e.checkVisibility ? e.checkVisibility() : e.getClientRects().length > 0) && !e.closest("[inert]");
export const focusables = root => [...root.querySelectorAll(FOCUSABLE)].filter(shown);
let openModal = null;

export function modal(content, { wide = false, onClose } = {}) {
  const prev = openModal, act = document.activeElement;
  const opener = prev && prev.box.contains(act) ? prev.opener : act !== document.body ? act : null;
  if (prev) prev();
  const ov = $("#overlay");
  const box = h("div", { class: "modal" + (wide ? " wide" : ""), role: "dialog", "aria-modal": "true", tabindex: "-1" }, content);
  ov.replaceChildren(box);
  const t0 = performance.now();
  let done = false;
  const close = () => {
    if (done) return;
    done = true;
    if (openModal === close) openModal = null;
    document.removeEventListener("keydown", onKey);
    if (ov.onclick === onBackdrop) ov.onclick = null;
    const focusWasInside = box.contains(document.activeElement);
    if (box.parentNode === ov) ov.replaceChildren();
    if (onClose) onClose();
    const a = document.activeElement;
    if (!openModal && opener && opener.isConnected && (focusWasInside || !a || a === document.body)) opener.focus({ preventScroll: true });
  };
  const onKey = e => {
    if (e.key === "Escape") { if (!e.defaultPrevented) close(); return; }
    if (e.key !== "Tab") return;
    const f = focusables(box), a = document.activeElement;
    if (!f.length) { e.preventDefault(); box.focus(); return; }
    if (!box.contains(a) || a === box) { e.preventDefault(); (e.shiftKey ? f[f.length - 1] : f[0]).focus(); }
    else if (e.shiftKey && a === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
    else if (!e.shiftKey && a === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
  };
  const onBackdrop = e => { if (e.target === ov && performance.now() - t0 > 300) close(); };
  ov.onclick = onBackdrop;
  document.addEventListener("keydown", onKey);
  Object.assign(close, { box, opener });
  openModal = close;
  const fields = focusables(box);
  const first = box.querySelector("[autofocus]") || fields.find(e => e.matches("input, select, textarea")) || fields[0];
  (first || box).focus({ preventScroll: true });
  return close;
}

export function steerBox(placeholder = "Optional comment for the robot (it follows it verbatim)…", key = null) {
  const ta = h("textarea", { placeholder, rows: 2, "data-draft": key ? `steer:${key}` : null });
  const el = h("details", { class: "steer" }, h("summary", { tip: "Add an instruction the robot follows verbatim when it does this" }, "steer comment"), ta);
  return { el, value: () => ta.value.trim(), clear: () => { ta.value = ""; el.open = false; } };
}

export function confirmAction({ title, text, okText = "Confirm", okTip = "", danger = false, steer = true, extra = null }) {
  return new Promise(resolve => {
    const s = steer ? steerBox() : null;
    if (s) s.el.open = false;
    let done = false;
    const finish = v => { if (!done) { done = true; close(); resolve(v); } };
    const close = modal(h("div", null,
      h("h2", null, title),
      text ? h("div", { class: "dim", html: md(text) }) : null,
      extra,
      s ? s.el : null,
      h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", tip: "Close this without doing anything", onclick: () => finish(null) }, "Cancel"),
        h("button", { class: "btn " + (danger ? "danger" : "primary"), tip: okTip || title, onclick: () => finish({ steer: s ? s.value() : "" }) }, okText))),
      { onClose: () => { if (!done) { done = true; resolve(null); } } });
  });
}

export function levelPips(level) {
  return h("span", { class: "levelpips", title: `Level ${level} of 5` }, [0, 1, 2, 3, 4].map(i => h("i", { class: i < level ? "on" : "" })),
    h("span", { class: "tiny muted", style: { marginLeft: "4px" } }, `L${level ?? 0}`));
}
export function badges(list) {
  return (list || []).map(b => h("span", { class: "badge " + (b.startsWith("HARD") ? "HARD" : b) }, b));
}
export function statusDot(status, busy) { return h("span", { class: `sd ${status || ""} ${busy ? "busy" : ""}`, title: status }); }
export function sw(label, checked, onchange, tip = "") {
  const inp = h("input", { type: "checkbox", checked, onchange: e => onchange(e.target.checked) });
  return h("label", { class: "switch", tip: tip || null }, inp, h("span", { class: "tr" }), h("span", null, label));
}
export function bar(pct, live = false) {
  return h("div", { class: "bar" + (live ? " live" : "") }, h("i", { style: { width: `${Math.max(2, Math.min(100, pct || 0))}%` } }));
}
export function stat(label, value, sub) {
  return h("div", { class: "stat" }, h("div", { class: "l" }, label), h("div", { class: "v" }, value), sub ? h("div", { class: "s" }, sub) : null);
}
export function miniSpark(series, { w = 120, h: H = 28, label = "", cls = "", zero = false, ref = null } = {}) {
  const pts = (series || []).filter(p => Array.isArray(p) && isFinite(p[0]) && p[1] !== null && isFinite(+p[1]));
  const s = svg("svg", { class: `minispark ${cls}`.trim(), viewBox: `0 0 ${w} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": label || "" });
  if (pts.length < 2) { s.classList.add("empty"); return s; }
  const r = zero ? 0 : (typeof ref === "number" && isFinite(ref) ? ref : null);
  const vals = pts.map(p => +p[1]);
  const lo = r !== null ? Math.min(r, ...vals) : Math.min(...vals), hi = r !== null ? Math.max(r, ...vals) : Math.max(...vals);
  const t0 = pts[0][0], t1 = pts[pts.length - 1][0];
  const pad = 3, x = t => pad + (w - 2 * pad) * (t - t0) / Math.max(1, t1 - t0);
  const y = v => hi === lo ? H / 2 : H - pad - (H - 2 * pad) * (v - lo) / (hi - lo);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(+p[1]).toFixed(1)}`).join(" ");
  const base = r !== null ? y(r).toFixed(1) : H;
  svg("path", { class: "area", d: `${d} L${x(t1).toFixed(1)},${base} L${x(t0).toFixed(1)},${base} Z` }, s);
  if (r !== null) svg("path", { class: zero ? "zero" : "ref", d: `M0,${base} L${w},${base}`, "vector-effect": "non-scaling-stroke" }, s);
  svg("path", { class: "ln", d, "vector-effect": "non-scaling-stroke" }, s);
  return s;
}
export function statSpark(t) {
  return h("div", { class: "stat statspark", "data-tile": t.id || null, tip: t.tip || null },
    h("div", { class: "l" }, t.label), h("div", { class: "v" }, t.value),
    miniSpark(t.series, { label: t.spark_label, zero: !!t.spark_zero, ref: t.spark_ref ?? null }),
    t.sub ? h("div", { class: "s" }, t.sub) : null,
    t.rate && t.rate.label ? h("div", { class: "s rate" }, t.rate.label) : null);
}
export const STATUS_TEXT = {
  running: "Running", paused: "Off", needs_user: "Needs you", waiting_data: "Waiting for data",
  budget: "Out of budget", escalated: "Escalated to HyperC", limited: "Limit reached", archived: "Archived",
  resources: "Stopped — machine resources",
};

export function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

const FIELD = "input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]):not([type=hidden]), textarea, select";
let downAt = 0;
const pointerDown = () => downAt > 0 && Date.now() - downAt < 4000;
if (typeof document !== "undefined") {
  document.addEventListener("input", e => { if (e.target.matches && e.target.matches(FIELD)) e.target._typed = true; }, true);
  document.addEventListener("change", e => { if (e.target.matches && e.target.matches(FIELD)) e.target._typed = true; }, true);
  document.addEventListener("pointerdown", () => { downAt = Date.now(); }, true);
  for (const t of ["pointerup", "pointercancel", "dragend"]) document.addEventListener(t, () => setTimeout(() => { downAt = 0; }, 0), true);
  document.addEventListener("click", e => {
    const s = e.target && e.target.closest ? e.target.closest("summary") : null;
    const d = s && s.parentElement;
    if (d && d.tagName === "DETAILS" && d.querySelector(":scope > summary") === s) d._toggled = true;
  }, true);
}
export function editing(root) {
  const a = document.activeElement;
  return !!root && !!a && a !== document.body && root.contains(a) && a.matches(FIELD);
}
const fieldKey = f => f.dataset.draft || `${f.tagName}|${f.name || ""}|${f.placeholder || f.getAttribute("aria-label") || ""}`;
function eachField(root, fn) {
  const n = new Map();
  for (const f of root.querySelectorAll(FIELD)) {
    const k = fieldKey(f), i = n.get(k) || 0;
    n.set(k, i + 1);
    fn(f, f.dataset.draft ? k : `${k}#${i}`);
  }
}
export function drafts(root) {
  const out = new Map();
  if (root) eachField(root, (f, k) => { if (f._typed && (f.tagName === "SELECT" || f.value.trim())) out.set(k, f.value); });
  return out;
}
export function restoreDrafts(root, saved) {
  if (!root || !saved || !saved.size) return;
  eachField(root, (f, k) => {
    if (!saved.has(k)) return;
    const v = saved.get(k);
    if (f.tagName === "SELECT" && ![...f.options].some(o => o.value === v)) return;
    f.value = v; f._typed = true;
    const d = f.closest("details");
    if (d) d.open = true;
  });
}
const foldKey = d => {
  const s = d.querySelector(":scope > summary");
  const words = (s ? s.textContent : "").replace(/\d[\d,.]*/g, "#").replace(/\s+/g, " ").trim().slice(0, 80);
  return `${d.className}|${d.dataset.part || ""}|${words}`;
};
function eachFold(root, fn) {
  const n = new Map();
  for (const d of root.querySelectorAll("details")) {
    const k = foldKey(d), i = n.get(k) || 0;
    n.set(k, i + 1);
    fn(d, `${k}#${i}`);
  }
}
export function folds(root) {
  const out = new Map();
  if (root) eachFold(root, (d, k) => { if (d._toggled) out.set(k, d.open); });
  return out;
}
export function restoreFolds(root, saved) {
  if (!root || !saved || !saved.size) return;
  eachFold(root, (d, k) => {
    if (!saved.has(k)) return;
    d._toggled = true;
    if (d.open !== saved.get(k)) d.open = saved.get(k);
  });
}
export function redrawWhenFree(root, draw) {
  let timer = 0;
  const run = async () => {
    clearTimeout(timer);
    const el = typeof root === "function" ? root() : root;
    if (el && el.isConnected && (editing(el) || pointerDown())) { timer = setTimeout(run, 400); return; }
    const saved = drafts(el);
    await draw();
    restoreDrafts(typeof root === "function" ? root() : root, saved);
  };
  return run;
}

export function setTip(el, text) {
  if (!el) return el;
  el.removeAttribute("title");
  return applyTip(el, text);
}

export function compact(v) {
  if (!isNum(v)) return "—";
  const a = Math.abs(v);
  if (a < 10000) return Math.round(v).toLocaleString("en-US");
  if (a < 1e6) return `${(v / 1e3).toFixed(a < 1e5 ? 1 : 0)}k`;
  return `${(v / 1e6).toFixed(1)}M`;
}

export const signedUsd = (v, d = 2) => isNum(v) ? (v > 0 ? "+" : "") + usd(v, d) : "—";

export const pctText = f => isNum(f) ? `${Math.round(Math.max(0, Math.min(1, f)) * 100)}%` : "—";

export function spendOf(spent, cap) {
  if (!(cap > 0)) return llmCost(spent);
  if (billingMode() === "byok") return `${usd(spent)} of ${usd(cap)}`;
  return `${num(spent, 2)} of ${Number.isInteger(cap) ? cap : num(cap, 2)} credits`;
}

export function orbitLayer(size, cls = "") {
  const c = size / 2, ro = c - 0.9, lo = 2 * Math.PI * ro;
  const dash = svg("svg", { viewBox: `0 0 ${size} ${size}`, width: size, height: size });
  svg("circle", { class: "rs", cx: c, cy: c, r: ro, "stroke-width": 1.5, "stroke-dasharray": `${(lo * 0.2).toFixed(2)} ${(lo * 0.8).toFixed(2)}` }, dash);
  return h("i", { class: cls ? `rspin ${cls}` : "rspin", style: { animationDelay: `-${Date.now() % 1500}ms` } }, dash);
}

export function ring(frac, { size = 30, stroke = 3, label = "", icon = null, cls = "", busy = false, orbit = null, attn = null } = {}) {
  const c = size / 2, r = c - stroke - 1.6, len = 2 * Math.PI * r, f = Math.max(0, Math.min(1, frac || 0));
  const spin = busy ? "" : orbit === "data" ? "data" : null;
  const el = svg("svg", { class: `ring ${cls}${busy ? " busy" : ""}`, viewBox: `0 0 ${size} ${size}`, width: size, height: size, "aria-hidden": "true" });
  svg("circle", { class: "rt", cx: c, cy: c, r, "stroke-width": stroke }, el);
  svg("circle", { class: "rv", cx: c, cy: c, r, "stroke-width": stroke, "stroke-dasharray": `${(len * f).toFixed(2)} ${len.toFixed(2)}`,
    transform: `rotate(-90 ${c} ${c})` }, el);
  if (icon === "clock") ringClock(el, c, r - stroke / 2, size);
  else if (icon === "play" || icon === "hourglass") ringGlyph(el, icon, c, r - stroke / 2, size);
  else if (label !== "") { const t = svg("text", { class: "rl", x: c, y: c, "text-anchor": "middle", "dominant-baseline": "central" }, el); t.textContent = label; }
  if (spin === null && (attn === null || attn === false)) return el;
  const w = h("span", { class: "ringw", style: { width: `${size}px`, height: `${size}px` }, "aria-hidden": "true" });
  if (attn !== null && attn !== false) {
    const halo = h("i", { class: "rhalo", style: { inset: `${(stroke / 2 + 1.6).toFixed(1)}px` } });
    halo.style.setProperty("--attn-d", `${attnDelay(attn)}ms`);
    w.appendChild(halo);
  }
  w.appendChild(el);
  if (spin !== null) w.appendChild(orbitLayer(size, spin));
  return w;
}

function ringClock(el, c, inner, size) {
  const cr = inner * 0.74, sw = Math.max(1.25, size * 0.052);
  const g = svg("g", { class: "rck", "stroke-width": sw.toFixed(2) }, el);
  svg("circle", { cx: c, cy: c, r: (cr - sw / 2).toFixed(2) }, g);
  const k = cr - sw / 2;
  svg("path", { d: `M${c} ${(c - k * 0.62).toFixed(2)}V${c}H${(c + k * 0.5).toFixed(2)}` }, g);
}

function ringGlyph(el, kind, c, inner, size) {
  const k = inner * 0.62, sw = Math.max(1.25, size * 0.052), p = n => n.toFixed(2);
  const g = svg("g", { class: `rgl rg-${kind}`, "stroke-width": sw.toFixed(2) }, el);
  svg("path", { d: kind === "play"
    ? `M${p(c - k * 0.5)} ${p(c - k * 0.8)}L${p(c + k * 0.82)} ${p(c)}L${p(c - k * 0.5)} ${p(c + k * 0.8)}Z`
    : `M${p(c - k * 0.62)} ${p(c - k * 0.82)}H${p(c + k * 0.62)}L${p(c - k * 0.62)} ${p(c + k * 0.82)}H${p(c + k * 0.62)}Z` }, g);
}

export function patchChildren(parent, items) {
  const old = new Map();
  for (const c of parent.children) if (c.dataset.k !== undefined) old.set(c.dataset.k, c);
  items.forEach((it, i) => {
    let el = old.get(it.key);
    old.delete(it.key);
    if (!el || el._sig !== it.sig) {
      const fresh = it.make();
      fresh.dataset.k = it.key; fresh._sig = it.sig;
      if (el) {
        const a = document.activeElement, at = el === a ? -1 : el.contains(a) ? focusables(el).indexOf(a) : null;
        el.replaceWith(fresh);
        const to = at === -1 ? fresh : at !== null ? focusables(fresh)[at] || fresh : null;
        if (to && to.focus) to.focus({ preventScroll: true });
      }
      el = fresh;
    }
    if (parent.children[i] !== el) parent.insertBefore(el, parent.children[i] || null);
  });
  while (parent.children.length > items.length) parent.lastElementChild.remove();
}

export function syncPhase(el, periodMs = 2400) {
  el.style.setProperty("--phase", `-${Date.now() % periodMs}ms`);
  return el;
}

export function workBar(pct) {
  const known = isNum(pct);
  const el = bar(known ? pct : 40, true);
  if (!known) el.classList.add("indet");
  return el;
}

export function meterBar({ label, frac = 0, right = "", sub = "", state = "ok", live = false, cls = "" }) {
  const w = Math.round(Math.max(0, Math.min(1, frac || 0)) * 1000) / 10;
  return h("div", { class: `mtr ${state} ${cls}` },
    h("div", { class: "mtr-top" }, h("span", { class: "mtr-l" }, label), right ? h("span", { class: "mtr-r" }, right) : null),
    h("div", { class: "mtr-bar" + (live ? " live" : "") }, h("i", { style: { width: `${w}%` } })),
    sub ? h("div", { class: "mtr-sub" }, sub) : null);
}

export function shareBar(parts, { label = "", cls = "" } = {}) {
  const shown = (parts || []).filter(p => p && p.share > 0);
  return h("div", { class: `mtr share ${cls}`.trim(), role: "img", "aria-label": label },
    h("div", { class: "mtr-bar seg" }, shown.map(p => h("i", { "data-part": p.id, title: `${p.label}: ${p.text || ""}`,
      style: { width: `${Math.round(Math.max(0, Math.min(1, p.share)) * 1000) / 10}%`, background: `var(${p.var})` } }))));
}

let popEl = null, popDone = null;
export function closePopover(why = "close") {
  if (!popEl) return;
  const el = popEl, done = popDone;
  popEl = null; popDone = null;
  el.remove();
  if (typeof done === "function") done(typeof why === "string" ? why : "close");
}
export function popover(anchor, content, { cls = "", onClose = null } = {}) {
  closePopover();
  const el = popEl = h("div", { class: "popover " + cls, role: "dialog" }, content);
  popDone = onClose;
  document.body.appendChild(el);
  const r = anchor.getBoundingClientRect(), w = el.offsetWidth;
  el.style.left = `${Math.min(Math.max(8, r.right - w), window.innerWidth - w - 8)}px`;
  el.style.top = `${Math.min(r.bottom + 8, window.innerHeight - el.offsetHeight - 8)}px`;
  const off = e => {
    if (popEl !== el) return cleanup();
    if (e.type === "keydown" ? e.key === "Escape" : !el.contains(e.target) && !anchor.contains(e.target)) { closePopover(e.type === "keydown" ? "escape" : "outside"); cleanup(); }
  };
  const cleanup = () => { document.removeEventListener("pointerdown", off, true); document.removeEventListener("keydown", off); };
  setTimeout(() => { document.addEventListener("pointerdown", off, true); document.addEventListener("keydown", off); }, 0);
  return () => { if (popEl === el) closePopover(); cleanup(); };
}

export const HELP_PARTS = ["what", "lower", "higher", "auto", "example"];
export function helpDot(key, entry) {
  if (!entry || typeof entry !== "object" || Array.isArray(entry)) return null;
  const text = k => (typeof entry[k] === "string" ? entry[k].trim() : "");
  const title = text("title"), parts = HELP_PARTS.filter(k => text(k));
  if (!title && !parts.length) return null;
  const btn = h("button", { type: "button", class: "helpq", "aria-haspopup": "dialog", "aria-expanded": "false",
    "aria-label": title || "?", "data-tip": title || "?", "data-help": String(key ?? "") }, "?");
  btn.addEventListener("click", e => {
    e.preventDefault(); e.stopPropagation();
    if (btn.getAttribute("aria-expanded") === "true") { closePopover(); return; }
    const panel = h("div", { class: "help-panel", "data-help": String(key ?? "") },
      title ? h("h4", null, title) : null,
      parts.map(k => h("p", { class: "help-" + k }, text(k))));
    popover(btn, panel, { cls: "helppop", onClose: why => {
      btn.setAttribute("aria-expanded", "false");
      if (why === "escape" && btn.isConnected) btn.focus({ preventScroll: true });
    } });
    btn.setAttribute("aria-expanded", "true");
  });
  return btn;
}

export function lineDiff(a, b) {
  const A = String(a || "").split("\n"), B = String(b || "").split("\n"), setA = new Set(A), setB = new Set(B);
  const e = s => s.replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
  const out = [];
  for (const l of A) if (!setB.has(l)) out.push(`<span class="d">${e(l) || " "}</span>`);
  for (const l of B) out.push(setA.has(l) ? e(l) : `<span class="a">${e(l) || " "}</span>`);
  return out.join("\n");
}

export async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch {  }
  const ta = h("textarea", { "aria-hidden": "true", readonly: true, style: { position: "fixed", top: "0", left: "-9999px", opacity: "0" } });
  ta.value = text;
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove();
  return ok;
}

export function copyButton(label, tip, getText, { cls = "btn", icon = null, done = "Copied.", select = null, failed = null } = {}) {
  const lbl = h("span", null, label);
  const btn = h("button", { type: "button", class: cls, tip, onclick: busy(async () => {
    const text = String(await getText() ?? "");
    if (await copyText(text)) {
      lbl.textContent = "Copied ✓"; btn.classList.add("copied");
      clearTimeout(btn._t);
      btn._t = setTimeout(() => { lbl.textContent = label; btn.classList.remove("copied"); }, 1800);
      toast(done, "success", 2500);
      return;
    }
    if (select) {
      const el = typeof select === "function" ? select(text) : select;
      selectAll(el);
      if (failed) toast(failed, "warn", 8000);
      return;
    }
    const ta = h("textarea", { class: "code", readonly: true, rows: 14, "aria-label": "The text to copy" });
    ta.value = text;
    const close = modal(h("div", null, h("h2", null, "Copy it yourself"),
      h("p", { class: "small dim" }, "The browser did not allow copying. The text below is selected — press Ctrl+C (⌘C), or long-press to copy."),
      ta, h("div", { class: "mfoot" }, h("button", { class: "btn", tip: "Close this window", onclick: () => close() }, "Close"))), { wide: true });
    ta.focus(); ta.select();
  }) }, icon, lbl);
  return btn;
}

export function selectAll(el) {
  if (!el) return;
  el.hidden = false;
  if (el.matches("textarea, input")) { el.focus({ preventScroll: false }); el.select(); return; }
  if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "-1");
  el.focus({ preventScroll: false });
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.selectAllChildren(el);
}

export function ageOf(ts) {
  const t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
  return isFinite(t) ? Math.max(0, (Date.now() - t) / 1000) : 0;
}

export function ageWatch(ts, { prefix = "", warn = 600, crit = 3600, watch = true } = {}) {
  const el = liveAgo(ts, { prefix });
  if (watch && ts) { el.classList.add("agewatch"); el._watch = { warn, crit }; paintAge(el); }
  return el;
}
function paintAge(el) {
  const w = el._watch, a = el._ago;
  if (!w || !a) return;
  const s = ageOf(a.ts);
  el.classList.toggle("age-warn", s >= w.warn && s < w.crit);
  el.classList.toggle("age-crit", s >= w.crit);
}
setInterval(() => { for (const el of document.querySelectorAll(".agewatch")) paintAge(el); }, 1000);

Object.assign(COMMON_TIPS, {
  "start robot": "Start this business's robot — nothing runs or spends before you press it",
  "fit now": "Submit the current tables to P34 now, outside the automatic flow",
  "recompute now": "Rebuild the menu and get a fresh P34-scored trade now",
  "review": "Open it and decide",
  "edit": "Edit it",
  "preview": "Show how it will look",
  "apply": "Accept the proposed change",
  "reject": "Throw the proposal away; nothing changes",
  "retry": "Try it again",
  "copy": "Copy it to the clipboard",
  "send": "Send it",
  "install": "Install it on this machine",
  "uninstall": "Remove it from this machine",
  "test": "Run a quick check that it works",
  "sign in": "Sign in to this service in a new window",
  "upgrade": "See the plans with more capacity",
  "resolve": "Choose how to fix this",
  "details": "Show more detail",
  "more": "Show more",
  "show": "Show it",
  "hide": "Hide it",
  "back": "Go back",
  "skip": "Skip this step",
  "clear": "Clear the field",
  "search": "Search",
  "filter": "Filter the list",
  "export": "Download a copy",
  "download": "Download it to this computer",
  "upload": "Upload a file from this computer",
  "remove": "Remove it — asks to confirm when it cannot be undone",
  "rename": "Give it a new name",
  "lines": "Show the lines of this trade",
  "last output": "Show what the last run printed",
  "parse report": "Show how P34 read the tables",
  "p34 feedback": "Show P34's own feedback on this fit",
  "‹": "Scroll left",
  "›": "Scroll right",
});
