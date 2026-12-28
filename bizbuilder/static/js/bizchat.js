import { $, h, api, md, failed, bus, onBus, linkQuestions, safeUrl, copyText, confirmAction, ago, popover } from "./core.js";

const DOCK_MIN = 1200, OPEN_FROM = 1440, W_MIN = 320, W_DEFAULT = 380;
const PIN_PX = 120, POLL_MS = 4000, PAGE_N = 60;
const KEY_OPEN = "hcb.chat.open", KEY_W = "hcb.chat.w", KEY_VIEW = "hcb.chat.view.", KEY_AVAIL = "hcb.chat.avail";
const BACKOFF_S = [1, 2, 5, 10, 30];
const LIVE = ["queued", "running"];
const RETRYABLE = new Set([0, 408, 425, 429, 502, 503, 504]);
const DOCK_MQ = matchMedia(`(min-width: ${DOCK_MIN}px)`);
const COARSE = matchMedia("(pointer: coarse)");

const I = {
  history: '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/><path d="M12 7v5l3 2"/>',
  clock: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2"/><path d="M5 3 2 6"/><path d="m19 3 3 3"/>',
  bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
  play: '<path d="M7 5v14l12-7z"/>',
  compose: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  hide: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/><path d="M8 10l2 2-2 2"/>',
  up: '<path d="M12 19V5"/><path d="M5 12l7-7 7 7"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor" stroke="none"/>',
  down: '<path d="M12 5v14"/><path d="M19 12l-7 7-7-7"/>',
  chev: '<path d="M6 9l6 6 6-6"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  check: '<path d="M5 12l5 5L20 7"/>',
  retry: '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 4v5h-5"/>',
};
const icon = (name, size = 18) => h("span", { class: "bch-i", "aria-hidden": "true",
  html: `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${I[name]}</svg>` });

let W = {};
const S = {
  G: null, refit: () => {}, defaultTab: "",
  app: null, el: null, sw: null, btn: null, dot: null,
  bid: null, seq: 0, entry: 0, boot: null, boots: new Map(), failedBoot: new Set(), availGuess: true, tabs: new Set(),
  cid: null, chat: null, msgs: new Map(), local: new Map(), steps: new Map(), stepIds: new Set(), turns: {},
  waiting: "", now: null, skew: 0, lastStep: 0, hasOlder: false, loadingOlder: false,
  open: null, views: new Map(), w: W_DEFAULT, wWant: W_DEFAULT, unread: false, pinned: true, forceBottom: false,
  openTurns: new Set(), fetchingTurn: new Set(), last: new Map(), drafts: new Map(), draftEffort: null,
  pulling: false, again: false, creating: null, raf: 0, menu: null, whyClose: null, firstPaint: true, wasShown: false,
  choosing: false,
};
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {  } },
};
const fill = (s, vars) => String(s || "").replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
const firstLine = s => String(s || "").split("\n").find(l => l.trim()) || "";
const parse = v => { if (v && typeof v === "object") return v; try { return JSON.parse(v || "{}") || {}; } catch { return {}; } };
const decodeSeg = s => { try { return decodeURIComponent(s); } catch { return null; } };
const bizName = () => (S.boot && (S.boot.business_name || S.boot.name)) ||
  ((S.G && S.G.businesses) || []).filter(b => b.id === S.bid).map(b => b.name)[0] || "";

function uuid() {
  if (globalThis.crypto && crypto.randomUUID) { try { return crypto.randomUUID(); } catch {  } }
  const a = new Uint8Array(16);
  if (globalThis.crypto && crypto.getRandomValues) crypto.getRandomValues(a); else for (let i = 0; i < 16; i++) a[i] = Math.random() * 256;
  return [...a].map(x => x.toString(16).padStart(2, "0")).join("");
}

function btn(cls, label, onclick, ...kids) {
  const named = kids.some(k => typeof k === "string");
  const el = h("button", { type: "button", class: cls, "aria-label": named ? null : label || null, "data-tip": label || " ", onclick }, ...kids);
  el._named = named;
  return el;
}
function relabel(el, label) {
  el.setAttribute("data-tip", label || " ");
  if (!el._named) el.setAttribute("aria-label", label || "");
}

function dur(s) {
  s = Math.max(0, Math.round(Number(s) || 0));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(s / 3600)}h ${String(Math.floor(s % 3600 / 60)).padStart(2, "0")}m`;
}
function clockOf(s) {
  s = Math.max(0, Math.floor(Number(s) || 0));
  const p = n => String(n).padStart(2, "0");
  return s < 3600 ? `${Math.floor(s / 60)}:${p(s % 60)}` : `${Math.floor(s / 3600)}:${p(Math.floor(s % 3600 / 60))}:${p(s % 60)}`;
}
const serverNow = () => Date.now() / 1000 + S.skew;

export function initChat({ G, refit, defaultTab } = {}) {
  S.G = G || null;
  if (refit) S.refit = refit;
  S.defaultTab = defaultTab || "";
  S.app = $("#app"); S.el = $("#bizchat"); S.sw = $("#bizchat-switch"); S.btn = $("#chatbtn");
  if (!S.app || !S.el || !S.sw || !S.btn) return;
  S.dot = S.btn.querySelector(".dot");
  const w = Number(store.get(KEY_W));
  S.wWant = isFinite(w) && w > 0 ? w : W_DEFAULT;
  S.w = clampW(S.wWant);
  const o = store.get(KEY_OPEN);
  S.open = o === "1" ? true : o === "0" ? false : null;
  S.availGuess = store.get(KEY_AVAIL) !== "0";
  build();
  S.btn.addEventListener("click", onChatButton);
  window.addEventListener("hashchange", follow);
  window.addEventListener("resize", () => { S.w = clampW(S.wWant); layout(); });
  if (DOCK_MQ.addEventListener) DOCK_MQ.addEventListener("change", layout);
  if (window.visualViewport) {
    const vv = () => document.documentElement.style.setProperty("--bch-vvh", `${Math.round(window.visualViewport.height)}px`);
    window.visualViewport.addEventListener("resize", vv);
    vv();
  }
  onBus("state", ev => {
    if (!ev) return;
    if (ev.text === "chat_tasks" && ev.data && ev.data.business === S.bid) { setTaskCount(ev.data.open); if (S.menu && S.menu.anchor === S.taskBtn) S.menu.reload(); return; }
    if (!S.cid) return;
    if (ev.synthetic) { pull(); return; }
    if (ev.text === "chat" && ev.data && ev.data.chat === S.cid) pull();
  });
  onBus("bch:open", d => {
    if (d && d.bid && d.bid !== S.bid) return;
    openChat(d && d.text);
    if (d && d.cid && d.cid !== S.cid && S.bid && d.open !== false) { S.last.set(S.bid, d.cid); loadChat(d.cid); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && S.cid) pull(); });
  setInterval(() => { if (!document.hidden && S.cid && wantPoll()) pull(); }, POLL_MS);
  setInterval(tick, 1000);
  follow();
}

const clampW = w => Math.round(Math.max(W_MIN, Math.min(w, Math.max(W_MIN, window.innerWidth * 0.5))));
const openNow = () => (S.open === null ? window.innerWidth >= OPEN_FROM : S.open);
const viewOf = bid => S.views.get(bid) || (store.get(KEY_VIEW + bid) === "chat" ? "chat" : "builder");

function build() {
  S.el.className = "bch";
  S.grip = h("div", { class: "bch-grip", role: "separator", tabindex: "0", "aria-orientation": "vertical", "aria-controls": "bizchat" });
  S.grip.addEventListener("pointerdown", gripDown);
  S.grip.addEventListener("keydown", gripKey);
  S.title = h("div", { class: "bch-title" });
  S.sub = h("div", { class: "bch-sub" });
  S.taskBtn = btn("bch-ib bch-tasks", "", () => toggleTasks(), icon("clock"));
  S.taskBtn.setAttribute("aria-haspopup", "menu"); S.taskBtn.setAttribute("aria-expanded", "false");
  S.taskBadge = h("span", { class: "bch-badge", hidden: true, "aria-hidden": "true" });
  S.taskBtn.appendChild(S.taskBadge);
  S.histBtn = btn("bch-ib", "", e => toggleHistory(e), icon("history"));
  S.histBtn.setAttribute("aria-haspopup", "menu"); S.histBtn.setAttribute("aria-expanded", "false");
  S.newBtn = btn("bch-ib", "", () => newChat(), icon("compose"));
  S.hideBtn = btn("bch-ib bch-hide", "", () => setOpen(false), icon("hide"));
  S.head = h("header", { class: "bch-head" }, h("div", { class: "bch-titles" }, S.title, S.sub),
    h("div", { class: "bch-tools" }, S.histBtn, S.taskBtn, S.newBtn, S.hideBtn));
  S.list = h("div", { class: "bch-list", role: "log", "aria-live": "polite" });
  S.empty = h("div", { class: "bch-empty", hidden: true });
  S.col = h("div", { class: "bch-col" }, S.empty, S.list);
  S.scroll = h("div", { class: "bch-scroll" }, S.col);
  S.scroll.addEventListener("scroll", onScroll, { passive: true });
  S.down = btn("bch-down", "", () => { S.pinned = true; scrollBottom(true); }, icon("down", 16));
  S.down.hidden = true;
  S.stage = h("div", { class: "bch-stage" }, S.scroll, S.down);
  S.note = h("div", { class: "bch-note", hidden: true });
  S.ta = h("textarea", { class: "bch-ta", rows: 1, maxlength: 8000, enterkeyhint: "enter", "data-draft": "bch:composer" });
  S.ta.addEventListener("input", () => { autosize(); paintComposer(); });
  S.ta.addEventListener("keydown", onKey);
  S.effort = btn("bch-effort", "", e => toggleEffort(e));
  S.effort.setAttribute("aria-haspopup", "menu"); S.effort.setAttribute("aria-expanded", "false");
  S.send = btn("bch-send", "", () => onSend(), icon("up"));
  S.send.addEventListener("pointerdown", e => e.preventDefault());
  S.box = h("div", { class: "bch-box" }, S.ta, h("div", { class: "bch-bar" }, S.effort, h("span", { class: "bch-grow" }), S.send));
  S.box.addEventListener("click", e => { if (e.target === S.box && !S.ta.disabled) S.ta.focus(); });
  S.foot = h("div", { class: "bch-foot" });
  S.comp = h("div", { class: "bch-comp" }, S.note, S.box, S.foot);
  S.el.replaceChildren(S.grip, S.head, S.stage, S.comp);
  S.list.addEventListener("click", onListClick);
  S.empty.addEventListener("click", onListClick);
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(() => publish()).observe(S.comp);
    new ResizeObserver(() => { if (S.pinned) scrollBottom(); }).observe(S.list);
  }
  S.segB = btn("", "", () => setView(S.bid, "builder"), "");
  S.segC = btn("", "", () => setView(S.bid, "chat"), "", h("span", { class: "bch-dot", hidden: true }));
  S.sw.className = "bch-swrow";
  S.sw.replaceChildren(h("div", { class: "hx-seg bch-seg", role: "group" }, S.segB, S.segC));
}

function room() {
  if (!S.bid || S.failedBoot.has(S.bid)) return false;
  if (!S.boot) return S.availGuess;
  return !!(S.boot.available || S.boot.chat || (S.boot.chats || []).length);
}
const mode = () => (!room() ? "" : DOCK_MQ.matches ? "dock" : "switch");
const shown = () => { const m = mode(); return (m === "dock" && openNow()) || (m === "switch" && viewOf(S.bid) === "chat"); };

function layout() {
  const m = mode(), dock = m === "dock", sw = m === "switch";
  const chatView = sw && viewOf(S.bid) === "chat";
  S.app.classList.toggle("bch-dock", dock);
  S.app.classList.toggle("bch-closed", dock && !openNow());
  S.app.classList.toggle("bch-switch", sw);
  S.app.classList.toggle("bch-chatview", chatView);
  S.el.hidden = !m;
  S.sw.hidden = !sw;
  const btnWas = S.btn.hidden;
  S.btn.hidden = !S.bid || S.failedBoot.has(S.bid) || sw;
  S.btn.setAttribute("aria-expanded", dock && openNow() ? "true" : "false");
  S.hideBtn.hidden = !dock;
  S.grip.hidden = !dock;
  for (const [b, on] of [[S.segB, !chatView], [S.segC, chatView]]) { b.classList.toggle("on", on); b.setAttribute("aria-pressed", on ? "true" : "false"); }
  const vis = shown();
  if (vis && S.unread) setUnread(false);
  if (vis && !S.wasShown) { S.forceBottom = true; renderSoon(); }
  S.wasShown = vis;
  publish();
  if (btnWas !== S.btn.hidden) S.refit();
}

function publish() {
  const st = document.documentElement.style, m = mode(), open = m === "dock" && openNow();
  const atCorner = open || (m === "switch" && viewOf(S.bid) === "chat");
  st.setProperty("--bch-w", `${S.w}px`);
  st.setProperty("--hcb-dock-right", open ? `${S.w}px` : "0px");
  st.setProperty("--hcb-dock-bottom", atCorner && S.comp && S.comp.offsetHeight ? `${S.comp.offsetHeight + 12}px` : "0px");
  if (S.grip) { S.grip.setAttribute("aria-valuenow", String(S.w)); S.grip.setAttribute("aria-valuemin", String(W_MIN)); S.grip.setAttribute("aria-valuemax", String(clampW(1e6))); }
}

function setOpen(on) {
  S.open = !!on;
  store.set(KEY_OPEN, on ? "1" : "0");
  layout();
  if (on) focusComposer();
  else if (document.activeElement === document.body || S.el.contains(document.activeElement)) S.btn.focus({ preventScroll: true });
}

function setView(bid, v) {
  if (!bid) return;
  S.views.set(bid, v);
  store.set(KEY_VIEW + bid, v);
  if (bid === S.bid) { layout(); if (v === "chat") { renderNow(); if (!COARSE.matches) focusComposer(); } }
}

function onChatButton() {
  if (!S.bid) return;
  if (!room()) { showWhy(); return; }
  if (mode() === "dock") setOpen(!openNow());
  else setView(S.bid, "chat");
}

function openChat(text) {
  if (!S.bid) return;
  if (!room()) { showWhy(); return; }
  if (mode() === "dock") { if (!openNow()) setOpen(true); } else setView(S.bid, "chat");
  if (text) {
    const was = S.ta.value.trim();
    S.ta.value = was && was !== text ? `${S.ta.value.replace(/\s+$/, "")}\n\n${text}` : text;
    autosize(); paintComposer();
  }
  focusComposer();
}

function showWhy() {
  if (!S.boot) return;
  S.whyClose = popover(S.btn, h("div", { class: "bch-why" }, h("h4", null, W.unavailable_title || ""),
    h("p", { class: "small dim" }, S.boot.why || "")), { cls: "bch-whypop" });
}

function focusComposer() {
  if (S.ta && !S.ta.disabled && S.ta.offsetParent !== null) S.ta.focus({ preventScroll: true });
}

function setUnread(on) {
  S.unread = !!on;
  if (S.dot) S.dot.hidden = !on;
  const d = S.segC && S.segC.querySelector(".bch-dot");
  if (d) d.hidden = !on;
}

function gripDown(e) {
  if (mode() !== "dock" || e.button !== 0) return;
  e.preventDefault();
  S.grip.setPointerCapture(e.pointerId);
  const x0 = e.clientX, w0 = S.w;
  S.app.classList.add("bch-drag");
  const move = ev => { S.w = S.wWant = clampW(w0 + (x0 - ev.clientX)); publish(); };
  const up = () => {
    S.grip.removeEventListener("pointermove", move);
    S.grip.removeEventListener("pointerup", up);
    S.grip.removeEventListener("pointercancel", up);
    S.app.classList.remove("bch-drag");
    store.set(KEY_W, String(S.wWant));
  };
  S.grip.addEventListener("pointermove", move);
  S.grip.addEventListener("pointerup", up);
  S.grip.addEventListener("pointercancel", up);
}
function gripKey(e) {
  const step = { ArrowLeft: 16, ArrowRight: -16 }[e.key];
  if (!step) return;
  e.preventDefault();
  S.w = S.wWant = clampW(S.w + step);
  store.set(KEY_W, String(S.wWant));
  publish();
}

function follow() {
  const m = location.hash.match(/^#\/b\/([^/?]+)/);
  const bid = m ? decodeSeg(m[1]) ?? m[1] : null;
  if (bid !== S.bid) enter(bid);
  else layout();
}

function enter(bid) {
  if (S.bid) { S.drafts.set(S.bid, S.ta.value); if (S.cid) S.last.set(S.bid, S.cid); }
  closeMenus();
  if (S.whyClose) { S.whyClose(); S.whyClose = null; }
  S.bid = bid;
  S.seq++;
  S.entry++;
  resetChat(null);
  S.choosing = !!bid;
  S.boot = bid ? S.boots.get(bid) || null : null;
  setUnread(false);
  S.ta.value = bid ? S.drafts.get(bid) || "" : "";
  autosize();
  if (S.boot) setBoot(S.boot); else announce();
  layout();
  paint();
  if (bid) loadBoot(bid, true);
}

async function loadBoot(bid, choose) {
  const tok = S.seq, entry = S.entry;
  let b;
  try { b = await api(`businesses/${encodeURIComponent(bid)}/chat`); }
  catch (e) {
    if (tok !== S.seq || bid !== S.bid) return;
    S.choosing = false;
    if (!S.boot) { S.failedBoot.add(bid); layout(); }
    paint();
    return;
  }
  if (entry !== S.entry || bid !== S.bid) return;
  const chose = tok !== S.seq;
  S.choosing = false;
  if (!b) { paint(); return; }
  S.failedBoot.delete(bid);
  setBoot(b);
  if (choose && !chose && !S.cid) {
    const keep = S.last.get(bid), v = b.chat;
    if (keep && (b.chats || []).some(c => c.id === keep) && !(v && (v.id === keep || (v.chat && v.chat.id === keep)))) loadChat(keep);
    else if (v && v.chat && Array.isArray(v.messages)) { resetChat(v.chat.id); absorb(v, true); }
    else if (v && v.id) loadChat(v.id);
  }
  layout();
  paint();
}

function setBoot(b) {
  S.boot = b;
  S.boots.set(S.bid, b);
  W = b.words || {};
  setTaskCount(b.tasks_open);
  S.availGuess = !!b.available;
  store.set(KEY_AVAIL, b.available ? "1" : "0");
  S.tabs = new Set(b.tabs || []);
  if (!S.draftEffort) S.draftEffort = b.effort_default || null;
  announce();
}

function announce() {
  const c = S.bid && S.boot ? { bid: S.bid, available: !!S.boot.available, words: W } : null;
  if (S.G) S.G.chat = c;
  bus.dispatchEvent(new CustomEvent("bch:state", { detail: c }));
}

function resetChat(cid) {
  S.cid = cid; S.chat = null; S.msgs = new Map(); S.local = new Map(); S.steps = new Map(); S.stepIds = new Set();
  S.turns = {}; S.waiting = ""; S.now = null; S.lastStep = 0; S.hasOlder = false; S.loadingOlder = false;
  S.openTurns = new Set(); S.pinned = true; S.forceBottom = true; S.firstPaint = true;
  if (S.list) S.list.replaceChildren();
}

async function loadChat(cid) {
  resetChat(cid);
  S.choosing = false;
  const tok = ++S.seq;
  paint();
  let r;
  try { r = await api(`chats/${encodeURIComponent(cid)}`); }
  catch (e) { if (tok === S.seq) { resetChat(null); paint(); if (e && e.status !== 404 && e.status !== 409) failed(e); } return; }
  if (tok !== S.seq || S.cid !== cid) return;
  absorb(r, true);
}

async function pull() {
  if (!S.cid) return;
  if (S.pulling) { S.again = true; return; }
  S.pulling = true;
  const tok = S.seq, cid = S.cid;
  try {
    const q = new URLSearchParams({ after_step: String(S.lastStep) });
    if (S.now !== null && S.now !== undefined) q.set("after_update", String(S.now));
    const r = await api(`chats/${encodeURIComponent(cid)}?${q}`);
    if (tok === S.seq && S.cid === cid) absorb(r, false);
  } catch (e) {
    if (tok === S.seq && e && (e.status === 404 || e.status === 410)) { resetChat(null); paint(); }
  } finally {
    S.pulling = false;
    if (S.again) { S.again = false; pull(); }
  }
}

function absorb(r, first) {
  if (!r) return;
  if (r.chat && r.chat.status && r.chat.status !== "active") { forgetChat(r.chat.id); return; }
  const wasLive = liveTurn();
  if (r.chat) S.chat = r.chat;
  let news = false;
  for (const raw of r.messages || []) {
    const m = { ...raw, meta: parse(raw.meta) };
    if (!S.msgs.has(m.id) && m.role !== "user") news = true;
    S.msgs.set(m.id, m);
    if (m.client_id && S.local.has(m.client_id)) { S.local.get(m.client_id).done = true; S.local.delete(m.client_id); }
  }
  const keep = first ? null : new Set([wasLive, liveTurn()].filter(Boolean));
  addSteps((r.steps || []).filter(s => !keep || keep.has(s.turn_id) || S.steps.has(s.turn_id)));
  bumpCursor(r.steps || []);
  if (typeof r.last_step === "number") S.lastStep = Math.max(S.lastStep, r.last_step);
  if (r.turns && typeof r.turns === "object") Object.assign(S.turns, r.turns);
  if ("waiting" in r) S.waiting = r.waiting || "";
  if (typeof r.now === "number") { S.now = r.now; S.skew = (typeof r.server_now === "number" ? r.server_now : r.now) - Date.now() / 1000; }
  else if (S.now === null) S.now = Math.max(0, ...[...S.msgs.values()].map(m => Number(m.updated_at) || 0));
  if (first) { S.hasOlder = typeof r.more === "boolean" ? r.more : (r.messages || []).length >= PAGE_N; S.forceBottom = true; }
  if (!first && news && !shown()) setUnread(true);
  const idx = S.boot && (S.boot.chats || []).find(c => c.id === S.cid);
  if (idx && S.chat) { idx.title = S.chat.title; idx.busy = !!S.chat.busy; }
  paint();
}

function forgetChat(id) {
  if (S.boot) S.boot.chats = (S.boot.chats || []).filter(c => c.id !== id);
  if (S.last.get(S.bid) === id) S.last.delete(S.bid);
  if (id !== S.cid) return;
  S.seq++;
  resetChat(null);
  paint();
}

function addSteps(list) {
  const touched = new Set();
  for (const raw of list) {
    if (!raw || S.stepIds.has(raw.id)) continue;
    const s = { ...raw, data: parse(raw.data) };
    S.stepIds.add(s.id);
    if (!S.steps.has(s.turn_id)) S.steps.set(s.turn_id, []);
    S.steps.get(s.turn_id).push(s);
    touched.add(s.turn_id);
  }
  for (const t of touched) S.steps.get(t).sort((a, b) => a.id - b.id);
}
function bumpCursor(list) {
  for (const s of list) if (s && typeof s.id === "number" && s.id > S.lastStep) S.lastStep = s.id;
}

const liveTurn = () => (S.chat && S.chat.turn && LIVE.includes(S.chat.turn.status) ? S.chat.turn.run_id : null);
const turnLive = () => !!(S.chat && (S.chat.busy || liveTurn()));
const ASKS = new Set(["user", "task"]);
const hasQueued = () => [...S.msgs.values()].some(m => ASKS.has(m.role) && m.status === "queued");
const wantPoll = () => turnLive() || (hasQueued() && !(S.boot && S.boot.available === false));

function paint() { paintHead(); paintComposer(); renderSoon(); }

function paintHead() {
  S.title.textContent = S.chat ? S.chat.title || W.untitled || "" : W.new_chat || "";
  S.sub.textContent = bizName();
  relabel(S.histBtn, W.history); relabel(S.newBtn, W.new_chat); relabel(S.hideBtn, W.collapse); relabel(S.down, W.jump_down);
  setTaskCount(S.tasksOpen);
  S.btn.setAttribute("aria-label", W.open_chat || W.chat || S.btn.getAttribute("aria-label") || "");
  S.btn.setAttribute("data-tip", W.open_chat || W.chat || S.btn.getAttribute("data-tip") || " ");
  S.segB.firstChild.textContent = W.builder || ""; S.segB.setAttribute("data-tip", W.builder || " ");
  S.segC.firstChild.textContent = W.chat || ""; S.segC.setAttribute("data-tip", W.chat || " ");
  S.grip.setAttribute("aria-label", W.chat || "");
  S.newBtn.hidden = !S.chat;
}

const curEffort = () => (S.chat && S.chat.effort) || S.draftEffort || (S.boot && S.boot.effort_default) || "";
const effortOf = id => ((S.boot && S.boot.efforts) || []).find(e => e.id === id) || null;
function asLabel(e) {
  if (!e || !e.runs_as || e.runs_as === e.id) return "";
  return e.runs_as_label || (effortOf(e.runs_as) || {}).label || "";
}
function effortText(id) {
  const e = effortOf(id);
  if (!e) return "";
  const as = asLabel(e);
  return as ? `${e.label} · ${fill(W.runs_as, { level: as })}` : e.label;
}

function paintComposer() {
  const avail = !!(S.boot && S.boot.available), name = bizName();
  S.ta.disabled = !avail;
  S.ta.placeholder = fill(W.placeholder, { name });
  S.ta.setAttribute("aria-label", fill(W.placeholder, { name }) || W.chat || "");
  const has = !!S.ta.value.trim(), live = turnLive();
  const stop = live && !has;
  if (S.send._stop !== stop) { S.send._stop = stop; S.send.classList.toggle("stop", stop); S.send.replaceChildren(icon(stop ? "stop" : "up")); }
  relabel(S.send, stop ? W.stop : W.send);
  S.send.disabled = !avail || S.choosing || (!stop && !has);
  const txt = effortText(curEffort());
  S.effort.hidden = !txt;
  if (S.effort._txt !== txt) { S.effort._txt = txt; S.effort.replaceChildren(h("span", { class: "bch-el" }, txt), icon("chev", 14)); }
  relabel(S.effort, W.effort ? `${W.effort}: ${txt}` : txt);
  S.effort.disabled = !avail;
  const why = !S.boot ? "" : !avail ? [W.unavailable_title, S.boot.why].filter(Boolean).join(" — ") : "";
  S.note.textContent = why;
  S.note.hidden = !why;
  S.note.classList.toggle("off", !!why);
  S.foot.textContent = S.boot && S.boot.sandboxed === true ? W.footer || "" : "";
  S.foot.hidden = !S.foot.textContent;
}

function autosize() {
  S.ta.style.height = "auto";
  S.ta.style.height = `${Math.min(S.ta.scrollHeight, 8 * 22 + 4)}px`;
}

function renderSoon() {
  if (S.raf) return;
  S.raf = requestAnimationFrame(() => { S.raf = 0; renderNow(); });
}

function renderNow() {
  if (S.raf) { cancelAnimationFrame(S.raf); S.raf = 0; }
  const its = items();
  const blank = !its.length && !S.local.size && !S.choosing;
  S.empty.hidden = !blank;
  if (blank) drawEmpty();
  patch(S.list, its, !S.firstPaint);
  if (its.length) S.firstPaint = false;
  for (const el of S.list.children) if (el._update) el._update();
  if (S.forceBottom || S.pinned) scrollBottom(S.forceBottom);
  S.forceBottom = false;
  onScroll();
}

function patch(parent, list, animate) {
  const old = new Map();
  for (const c of parent.children) old.set(c.dataset.k, c);
  list.forEach((it, i) => {
    let el = old.get(it.key);
    old.delete(it.key);
    if (!el || el._sig !== it.sig) {
      const fresh = drawItem(it);
      fresh.dataset.k = it.key; fresh._sig = it.sig;
      if (el) el.replaceWith(fresh); else if (animate) fresh.classList.add("bch-new");
      el = fresh;
    }
    if (parent.children[i] !== el) parent.insertBefore(el, parent.children[i] || null);
  });
  for (const el of old.values()) el.remove();
}
function drawItem(it) {
  try { return it.make(); }
  catch (e) {
    console.warn("bizchat: item", it.key, e);
    return h("div", { class: "bch-msg bch-plain" }, String(it.text || ""));
  }
}

function items() {
  const msgs = [...S.msgs.values()].sort((a, b) => a.id - b.id);
  const ask = new Map();
  for (const m of msgs) if (ASKS.has(m.role) && m.turn_id && m.status === "sent") ask.set(m.turn_id, m.id);
  const replies = msgs.filter(m => !ASKS.has(m.role));
  const pos = m => {
    if (ASKS.has(m.role) || !m.turn_id || !ask.has(m.turn_id)) return m.id;
    const a = ask.get(m.turn_id);
    if (a > m.id || replies.some(r => r.id > a && r.id < m.id && r.turn_id !== m.turn_id)) return m.id;
    return a + 0.5;
  };
  const live = liveTurn();
  const rows = msgs.map(m => ({ p: pos(m), id: m.id, m }));
  if (live) rows.push({ p: ask.has(live) ? ask.get(live) + 0.5 : (msgs.length ? msgs[msgs.length - 1].id : 0) + 0.5, id: -1, live });
  rows.sort((a, b) => a.p - b.p || a.id - b.id);
  const lastReply = replies.length ? replies[replies.length - 1] : null;
  const out = [], traced = new Set();
  for (const r of rows) {
    if (r.live) { out.push(traceItem(r.live, true)); traced.add(r.live); continue; }
    const m = r.m;
    if (!ASKS.has(m.role) && m.turn_id && !traced.has(m.turn_id) && m.turn_id !== live) {
      traced.add(m.turn_id);
      if (hasTrace(m.turn_id)) out.push(traceItem(m.turn_id, false));
    }
    const job = m.role === "task" && m.meta && typeof m.meta.run === "string" ? m.meta.run : null;
    if (job && !traced.has(job) && hasTrace(job)) { traced.add(job); out.push(traceItem(job, false)); }
    out.push(msgItem(m, m === lastReply));
  }
  for (const l of S.local.values()) out.push(localItem(l));
  if (S.waiting && hasQueued()) out.push({ key: "waiting", sig: S.waiting, text: S.waiting, make: () => h("div", { class: "bch-sys wait" },
    h("span", null, fill(W.waiting, { why: S.waiting })), btn("bch-link", W.stop, () => doStop(), icon("stop", 11), W.stop || "")) });
  return out;
}

function hasTrace(turn) {
  const t = S.turns[turn];
  return !!((t && Number(t.steps) > 0) || (S.steps.get(turn) || []).length);
}

function msgItem(m, last) {
  const retry = last && (m.status === "error" || m.status === "stopped") && !turnLive() &&
    !(m.meta && (m.meta.retry === false || m.meta.retried));
  const queued = ASKS.has(m.role) && m.status === "queued";
  const sig = JSON.stringify([m.role, m.status, m.text, retry, queued && turnLive(), S.bid]);
  return { key: `m${m.id}`, sig, text: m.text, make: () => (m.role === "user" ? userEl(m) : m.role === "assistant" ? answerEl(m)
    : m.role === "task" ? taskEl(m) : sysEl(m, retry)) };
}

function taskEl(m) {
  const meta = m.meta || {}, kind = meta.kind || "followup";
  const head = kind === "result" ? fill(W.task_result, { title: meta.title || "" })
    : kind === "followup" ? fill(W.task_followup, { title: meta.title || "" })
    : fill(kind === "failed" ? W.task_failed : W.task_cancelled, { text: m.text || "" });
  const detail = kind === "result" || kind === "followup";
  const body = detail ? h("div", { class: "md bch-tbody", hidden: true }) : null;
  const lbl = h("span", null, W.show_details || "");
  const more = detail ? btn("bch-link bch-tmore", W.show_details, () => {
    const open = body.hidden;
    if (open && !body._drawn) { body.innerHTML = md(m.text || ""); appLinks(body); linkQuestions(body); body._drawn = true; }
    body.hidden = !open;
    lbl.textContent = open ? W.hide_details || "" : W.show_details || "";
    relabel(more, open ? W.hide_details : W.show_details);
    more.setAttribute("aria-expanded", open ? "true" : "false");
  }, lbl) : null;
  if (more) more.setAttribute("aria-expanded", "false");
  const note = m.status === "queued" ? (turnLive() ? W.queued : "") : m.status === "cancelled" ? W.cancelled : "";
  return h("div", { class: `bch-task k-${kind} ${m.status || ""}` },
    h("div", { class: "bch-taskh" }, icon(kind === "result" || kind === "failed" ? "bolt" : "clock", 14), h("span", { class: "bch-taskt" }, head), more),
    note ? h("div", { class: "bch-mnote" }, note) : null, body);
}

function userEl(m) {
  const note = m.status === "queued" ? (turnLive() ? W.queued : "") : m.status === "cancelled" ? W.cancelled : "";
  return h("div", { class: `bch-msg bch-user ${m.status || ""}` }, h("div", { class: "bch-bubble" }, m.text),
    note ? h("div", { class: "bch-mnote" }, note) : null);
}

function localItem(l) {
  return { key: `l${l.client_id}`, sig: JSON.stringify([l.status, l.text]), text: l.text, make: () => h("div", { class: `bch-msg bch-user ${l.status}` },
    h("div", { class: "bch-bubble" }, l.text),
    l.status === "failed" ? h("div", { class: "bch-mnote" }, btn("bch-link", W.retry, () => resend(l.client_id), W.retry || "")) : null) };
}

function answerEl(m) {
  const body = h("div", { class: "md bch-ans" });
  body.innerHTML = md(m.text || "");
  appLinks(body);
  linkQuestions(body);
  const lbl = h("span", null, W.copy || "");
  const copy = btn("bch-act", W.copy, async () => {
    if (await copyText(m.text || "")) {
      lbl.textContent = W.copied || ""; copy.classList.add("done");
      clearTimeout(copy._t);
      copy._t = setTimeout(() => { lbl.textContent = W.copy || ""; copy.classList.remove("done"); }, 1600);
    }
  }, icon("copy", 14), lbl);
  copy.removeAttribute("aria-label");
  return h("div", { class: "bch-msg bch-ai" }, body, h("div", { class: "bch-acts" }, copy));
}

function sysEl(m, retry) {
  return h("div", { class: `bch-sys ${m.status || "info"}` }, h("span", null, m.text),
    retry ? btn("bch-link", W.retry, () => doRetry(), icon("retry", 13), W.retry || "") : null);
}

const MD_LINK = /\[([^\]\n]+)\]\(([^()\s]+)\)/g;
const BIZ_ID = /^biz_[0-9a-f]{6,40}$/;
function appHref(url) {
  const u = safeUrl(url, { hash: true });
  if (!u || !u.startsWith("#/")) return null;
  const m = u.match(/^#\/b\/([^/?#]+)\/([a-z_]+)(\?[^#]*)?$/);
  const id = m ? decodeSeg(m[1]) : null;
  if (m && S.tabs.has(m[2]) && (id === S.bid || (id && BIZ_ID.test(id)))) return u;
  return /^#\/tasks\?q=\d+$/.test(u) ? u : null;
}
function appLinks(el) {
  const nodes = [];
  const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (n.data.includes("](") && !n.parentElement.closest("pre, code, a")) nodes.push(n);
  for (const node of nodes) {
    const parts = [];
    let at = 0;
    MD_LINK.lastIndex = 0;
    for (let m = MD_LINK.exec(node.data); m; m = MD_LINK.exec(node.data)) {
      const href = appHref(m[2]);
      parts.push(node.data.slice(at, m.index), href ? h("a", { href, class: "bch-applink" }, m[1]) : m[1]);
      at = m.index + m[0].length;
    }
    if (!parts.length) continue;
    parts.push(node.data.slice(at));
    node.replaceWith(...parts.filter(x => x !== ""));
  }
}

function onListClick(e) {
  const a = e.target && e.target.closest ? e.target.closest("a[href^='#/']") : null;
  if (!a) return;
  const m = a.getAttribute("href").match(/^#\/b\/([^/?#]+)/);
  const bid = m ? decodeSeg(m[1]) : null;
  if (bid !== null && mode() === "switch") setView(bid, "builder");
}

function stepLabel(s) {
  const d = s.data || {};
  if (typeof d.label === "string" && d.label.trim()) return d.label;
  if (s.kind === "reasoning") return W.thinking || "";
  if (s.kind === "message") return firstLine(s.text);
  return "";
}
function liveLabel(list) {
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].kind === "output") continue;
    const l = stepLabel(list[i]);
    if (l) return l;
  }
  return "";
}
function turnSummary(turn) {
  const t = S.turns[turn] || {}, list = S.steps.get(turn) || [];
  const n = Number(t.steps) || list.length;
  const d = t.duration_s !== undefined && t.duration_s !== null ? t.duration_s : list.length > 1 ? list[list.length - 1].ts - list[0].ts : 0;
  return fill(W.worked, { dur: dur(d), n });
}

function traceItem(turn, live) {
  return { key: `t${turn}`, sig: `${live ? "live" : "done"}|${S.bid}`, make: () => traceEl(turn, live) };
}

function traceEl(turn, live) {
  const steps = h("div", { class: "bch-steps", hidden: true });
  const caret = icon("chev", 14);
  const lab = h("span", { class: "bch-tl" });
  const head = live
    ? [h("span", { class: "bch-pulse", "aria-hidden": "true" }), h("span", { class: "bch-shim" }, W.working || ""), h("span", { class: "bch-clock" }), lab]
    : [lab];
  const sum = h("button", { type: "button", class: "bch-tsum", "data-tip": " ", "aria-expanded": "false", onclick: () => toggleTrace(turn, el) }, ...head, caret);
  sum._named = true;
  const stop = live ? btn("bch-tstop", W.stop, () => doStop(), icon("stop", 12)) : null;
  const el = h("div", { class: `bch-trace${live ? " live" : ""}`, "aria-live": "off" }, h("div", { class: "bch-trow" }, sum, stop), steps);
  el._shown = 0;
  el._update = () => {
    const list = S.steps.get(turn) || [];
    const open = S.openTurns.has(turn);
    if (live) { lab.textContent = liveLabel(list); tickClock(el); }
    else lab.textContent = turnSummary(turn);
    relabel(sum, open ? W.hide_steps : W.show_steps);
    sum.setAttribute("aria-expanded", open ? "true" : "false");
    el.classList.toggle("open", open);
    steps.hidden = !open;
    if (!open) return;
    if (el._shown > list.length) { steps.replaceChildren(); el._shown = 0; }
    for (const s of list.slice(el._shown)) steps.appendChild(stepEl(s));
    el._shown = list.length;
  };
  return el;
}

async function toggleTrace(turn, el) {
  if (S.openTurns.has(turn)) S.openTurns.delete(turn); else S.openTurns.add(turn);
  el._update();
  if (!S.openTurns.has(turn) || turn === liveTurn() || S.fetchingTurn.has(turn)) return;
  const want = Number((S.turns[turn] || {}).steps) || 0, have = (S.steps.get(turn) || []).length;
  if (have && have >= want) return;
  S.fetchingTurn.add(turn);
  const cid = S.cid;
  try {
    const r = await api(`chats/${encodeURIComponent(cid)}/turns/${encodeURIComponent(turn)}/steps`);
    if (cid !== S.cid) return;
    const got = Array.isArray(r) ? r : (r && r.steps) || [];
    addSteps(got);
    bumpCursor(got);
    if (r && r.turns && typeof r.turns === "object") Object.assign(S.turns, r.turns);
    if (el.isConnected) el._update();
  } catch (e) { failed(e); }
  finally { S.fetchingTurn.delete(turn); }
}

function stepEl(s) {
  const lbl = stepLabel(s), text = String(s.text || "");
  const long = text.length > 420 || text.split("\n").length > 6;
  const more = long ? btn("bch-link bch-more", W.more, e => { e.currentTarget.closest(".bch-st").classList.add("full"); e.currentTarget.remove(); }, W.more || "") : null;
  switch (s.kind) {
    case "reasoning": return h("div", { class: "bch-st r" }, h("div", { class: "bch-clip" }, text), more);
    case "command": return h("div", { class: "bch-st c" }, lbl ? h("div", { class: "bch-stl" }, lbl) : null, h("pre", { class: "bch-cmd" }, text));
    case "output": return h("div", { class: "bch-st o" }, h("pre", { class: "bch-out bch-clip" }, text), more);
    case "message": return h("div", { class: "bch-st m" }, h("div", { class: "bch-clip" }, text), more);
    case "error": return h("div", { class: "bch-st e" }, text);
    default: return h("div", { class: `bch-st x ${s.kind || ""}` }, lbl && lbl !== text ? h("div", { class: "bch-stl" }, lbl) : null, h("div", { class: "bch-clip" }, text), more);
  }
}

function tickClock(el) {
  const c = el.querySelector(".bch-clock"), t = S.chat && S.chat.turn;
  if (!c) return;
  const txt = t && t.started_at ? clockOf(serverNow() - Number(t.started_at)) : "";
  if (c.textContent !== txt) c.textContent = txt;
}
function tick() {
  if (document.hidden || !S.list) return;
  const el = S.list.querySelector(".bch-trace.live");
  if (el) tickClock(el);
}

function drawEmpty() {
  const sig = JSON.stringify([S.bid, W.empty_title, W.suggestions, W.empty_line, S.boot && S.boot.available, bizName()]);
  if (S.empty._sig === sig) return;
  S.empty._sig = sig;
  const avail = !!(S.boot && S.boot.available);
  S.empty.replaceChildren(
    h("div", { class: "bch-hello" }, fill(W.empty_title, { name: bizName() })),
    avail ? h("div", { class: "bch-sugs" }, (W.suggestions || []).map(s => btn("bch-sug", s, () => send(s), s))) : null,
    h("p", { class: "bch-eline" }, W.empty_line || ""));
}

function scrollBottom(force) {
  if (!S.scroll) return;
  if (force || S.pinned) S.scroll.scrollTop = S.scroll.scrollHeight;
}
function onScroll() {
  const sc = S.scroll;
  if (!sc || !sc.clientHeight) return;
  const gap = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
  S.pinned = gap < PIN_PX;
  S.down.hidden = S.pinned || !S.msgs.size;
  if (sc.scrollTop < 40 && S.hasOlder && !S.loadingOlder && S.cid) loadOlder();
}
async function loadOlder() {
  const ids = [...S.msgs.keys()];
  if (!ids.length) return;
  S.loadingOlder = true;
  const cid = S.cid, tok = S.seq;
  try {
    const r = await api(`chats/${encodeURIComponent(cid)}/messages?before=${Math.min(...ids)}`);
    if (cid !== S.cid || tok !== S.seq) return;
    const list = Array.isArray(r) ? r : (r && r.messages) || [];
    const keep = S.scroll.scrollHeight - S.scroll.scrollTop;
    for (const raw of list) S.msgs.set(raw.id, { ...raw, meta: parse(raw.meta) });
    if (r && !Array.isArray(r)) { addSteps(r.steps || []); bumpCursor(r.steps || []); if (r.turns) Object.assign(S.turns, r.turns); }
    S.hasOlder = r && typeof r.more === "boolean" ? r.more : list.length >= PAGE_N;
    S.pinned = false;
    renderNow();
    S.scroll.scrollTop = S.scroll.scrollHeight - keep;
  } catch (e) { S.hasOlder = false; }
  finally { S.loadingOlder = false; }
}

function onKey(e) {
  if (e.key === "Escape") { closeMenus(); return; }
  if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
  if (e.shiftKey || e.altKey || COARSE.matches) return;
  e.preventDefault();
  if (S.ta.value.trim()) onSend();
}

function onSend() {
  if (S.send.classList.contains("stop")) { doStop(); return; }
  const text = S.ta.value.trim();
  if (!text || !(S.boot && S.boot.available) || S.choosing) return;
  S.ta.value = "";
  autosize();
  send(text);
}

function pageContext() {
  const m = location.hash.match(/^#\/b\/[^/?]+\/?([a-z_]*)(?:\?(.*))?$/);
  const params = {};
  new URLSearchParams((m && m[2]) || "").forEach((v, k) => { params[k] = v; });
  return { tab: (m && m[1]) || S.defaultTab, params };
}

async function ensureChat() {
  if (S.cid) return S.cid;
  const bid = S.bid, tok = S.seq;
  if (!(S.creating && S.creating.bid === bid && S.creating.tok === tok)) {
    const c = { bid, tok, p: null };
    c.p = api(`businesses/${encodeURIComponent(bid)}/chats`, { body: S.draftEffort ? { effort: S.draftEffort } : {} })
      .then(r => {
        if (tok !== S.seq || bid !== S.bid || !r || !r.chat) return null;
        S.cid = r.chat.id; S.chat = r.chat;
        if (S.boot) S.boot.chats = [{ id: r.chat.id, title: r.chat.title || "", updated_at: r.chat.updated_at || serverNow(), busy: false },
          ...(S.boot.chats || []).filter(c => c.id !== r.chat.id)];
        paintHead();
        return S.cid;
      })
      .finally(() => { if (S.creating === c) S.creating = null; });
    S.creating = c;
  }
  return S.creating.p;
}

async function send(text) {
  text = String(text || "").trim();
  if (!text || !(S.boot && S.boot.available) || S.choosing) return;
  const bid = S.bid;
  const l = { client_id: uuid(), bid, text, status: "sending", context: pageContext(), tries: 0, done: false };
  S.local.set(l.client_id, l);
  S.pinned = true; S.forceBottom = true;
  paint();
  let cid;
  try { cid = await ensureChat(); }
  catch (e) { S.local.delete(l.client_id); giveBack(bid, text); failed(e); paint(); return; }
  if (!cid) { S.local.delete(l.client_id); giveBack(bid, text); paint(); return; }
  post(cid, l);
}

async function post(cid, l) {
  try {
    const r = await api(`chats/${encodeURIComponent(cid)}/messages`, { body: { text: l.text, client_id: l.client_id, context: l.context } });
    l.done = true;
    if (cid !== S.cid) return;
    if (r && r.message) S.msgs.set(r.message.id, { ...r.message, meta: parse(r.message.meta) });
    S.local.delete(l.client_id);
    S.forceBottom = true;
    paint();
    pull();
  } catch (e) {
    const status = e && typeof e.status === "number" ? e.status : 0, here = cid === S.cid;
    if (RETRYABLE.has(status) && l.tries < BACKOFF_S.length) {
      setTimeout(() => { if (!l.done) post(cid, l); }, BACKOFF_S[l.tries++] * 1000);
      return;
    }
    if (RETRYABLE.has(status) && here && S.local.get(l.client_id) === l) { l.status = "failed"; renderSoon(); return; }
    if (here) S.local.delete(l.client_id);
    giveBack(l.bid, l.text);
    failed(e);
    if (here && status === 409) pull();
    if (here) paint();
  }
}
function resend(clientId) {
  const l = S.local.get(clientId);
  if (!l || !S.cid) return;
  l.status = "sending"; l.tries = 0;
  renderSoon();
  post(S.cid, l);
}
function joinText(was, text) {
  was = String(was || "").replace(/\s+$/, "");
  return !was ? text : was === text || was.endsWith(`\n\n${text}`) ? was : `${was}\n\n${text}`;
}
function restore(text) {
  const v = joinText(S.ta.value, text);
  if (v === S.ta.value) return;
  S.ta.value = v;
  autosize(); paintComposer();
}
function giveBack(bid, text) {
  if (!bid || bid === S.bid) restore(text);
  else S.drafts.set(bid, joinText(S.drafts.get(bid), text));
}

async function doStop() {
  if (!S.cid) return;
  try {
    const r = await api(`chats/${encodeURIComponent(S.cid)}/stop`, { body: {} });
    if (r && r.chat) S.chat = r.chat;
    paint();
    pull();
  } catch (e) { failed(e); }
}

async function doRetry() {
  if (!S.cid) return;
  try {
    const r = await api(`chats/${encodeURIComponent(S.cid)}/retry`, { body: {} });
    if (r && r.chat) S.chat = r.chat;
    S.forceBottom = true;
    paint();
    pull();
  } catch (e) { failed(e); }
}

function newChat() {
  closeMenus();
  if (S.cid) S.last.delete(S.bid);
  S.seq++;
  resetChat(null);
  S.choosing = false;
  S.draftEffort = (S.boot && S.boot.effort_default) || S.draftEffort;
  paint();
  focusComposer();
}

function closeMenus(focusBack = false) {
  const m = S.menu;
  if (!m) return;
  S.menu = null;
  m.el.remove();
  m.anchor.setAttribute("aria-expanded", "false");
  document.removeEventListener("pointerdown", m.off, true);
  if (focusBack && m.anchor.isConnected) m.anchor.focus({ preventScroll: true });
}

function openMenu(anchor, el, host) {
  closeMenus();
  const off = e => { if (S.menu && S.menu.el === el && !el.contains(e.target) && !anchor.contains(e.target)) closeMenus(); };
  S.menu = { el, anchor, off };
  host.appendChild(el);
  anchor.setAttribute("aria-expanded", "true");
  el.addEventListener("keydown", e => {
    const its = [...el.querySelectorAll("[role^=menuitem]")];
    const i = its.indexOf(document.activeElement), n = its.length, down = e.key === "ArrowDown";
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeMenus(true); }
    else if ((down || e.key === "ArrowUp") && n) {
      e.preventDefault();
      its[i < 0 ? (down ? 0 : n - 1) : (i + (down ? 1 : n - 1)) % n].focus();
    }
  });
  el.addEventListener("focusout", e => {
    const to = e.relatedTarget;
    if (to && !el.contains(to) && to !== anchor && S.menu && S.menu.el === el) closeMenus();
  });
  document.addEventListener("pointerdown", off, true);
  const first = el.querySelector("[aria-checked=true]") || el.querySelector("[role^=menuitem]");
  if (first) first.focus({ preventScroll: true });
}

function toggleEffort() {
  if (S.menu && S.menu.anchor === S.effort) { closeMenus(true); return; }
  const cur = curEffort();
  const items = ((S.boot && S.boot.efforts) || []).map(e => {
    const as = asLabel(e), same = as ? e.same_as || fill(W.same_as, { level: as }) : "";
    const on = e.id === cur;
    const it = h("button", { type: "button", class: "bch-mi", role: "menuitemradio", "aria-checked": on ? "true" : "false",
      "data-tip": e.label || " ", onclick: () => chooseEffort(e.id) },
      h("span", { class: "bch-mck" }, on ? icon("check", 14) : null),
      h("span", { class: "bch-mt" }, h("b", null, e.label), e.words ? h("span", { class: "bch-mw" }, e.words) : null,
        same ? h("span", { class: "bch-mas" }, same) : null));
    return it;
  });
  openMenu(S.effort, h("div", { class: "bch-menu bch-emenu", role: "menu", "aria-label": W.effort || "" },
    h("div", { class: "bch-mh" }, W.effort || ""), items), S.comp);
}

async function chooseEffort(id) {
  closeMenus(true);
  if (S.boot) S.boot.effort_default = id;
  if (!S.cid || !S.chat) { S.draftEffort = id; paintComposer(); return; }
  const was = S.chat.effort;
  S.chat = { ...S.chat, effort: id };
  paintComposer();
  try {
    const r = await api(`chats/${encodeURIComponent(S.cid)}`, { method: "PATCH", body: { effort: id } });
    if (r && r.chat && r.chat.id === S.cid) S.chat = r.chat;
  } catch (e) { if (S.chat) S.chat = { ...S.chat, effort: was }; failed(e); }
  paintComposer();
}

function toggleHistory() {
  if (S.menu && S.menu.anchor === S.histBtn) { closeMenus(true); return; }
  const el = h("div", { class: "bch-menu bch-hmenu", role: "menu", "aria-label": W.history || "" });
  const draw = () => {
    const chats = (S.boot && S.boot.chats) || [];
    const kids = [h("button", { type: "button", class: "bch-mi bch-hnew", role: "menuitem", "data-tip": W.new_chat || " ", onclick: () => newChat() },
      icon("compose", 15), h("span", null, W.new_chat || ""))];
    if (!chats.length) kids.push(h("div", { class: "bch-mempty" }, W.no_chats || ""));
    for (const c of chats) {
      const row = h("div", { class: "bch-hrow" + (c.id === S.cid ? " on" : ""), "data-cid": c.id },
        h("button", { type: "button", class: "bch-mi", role: "menuitem", "data-tip": c.title || W.untitled || " ",
          onclick: () => { closeMenus(); if (c.id !== S.cid) { S.last.set(S.bid, c.id); loadChat(c.id); } } },
          c.busy ? h("span", { class: "bch-pulse sm", "aria-hidden": "true" }) : null,
          h("span", { class: "bch-ht" }, c.title || W.untitled || ""), h("span", { class: "bch-hw" }, c.updated_at ? ago(c.updated_at) : "")),
        btn("bch-hdel", W.delete_chat, () => deleteChat(c), icon("x", 14)));
      kids.push(row);
    }
    el.replaceChildren(...kids);
  };
  draw();
  openMenu(S.histBtn, el, S.head);
  const bid = S.bid;
  api(`businesses/${encodeURIComponent(bid)}/chat`).then(b => {
    if (bid !== S.bid || !b) return;
    S.boot = { ...S.boot, chats: b.chats || [] };
    S.boots.set(bid, S.boot);
    if (!(S.menu && S.menu.el === el)) return;
    const f = el.contains(document.activeElement) ? document.activeElement : null;
    const row = f && f.closest(".bch-hrow");
    const key = row ? row.dataset.cid : f && f.classList.contains("bch-hnew") ? "" : null;
    const del = !!(f && f.classList.contains("bch-hdel"));
    const top = el.scrollTop;
    draw();
    el.scrollTop = top;
    if (key === null) return;
    const to = key === "" ? el.querySelector(".bch-hnew")
      : el.querySelector(`.bch-hrow[data-cid="${CSS.escape(key)}"] ${del ? ".bch-hdel" : ".bch-mi"}`);
    (to || el.querySelector("[role^=menuitem]")).focus({ preventScroll: true });
  }).catch(() => {  });
}


function setTaskCount(n) {
  const k = Math.max(0, Number(n) || 0);
  S.tasksOpen = k;
  if (!S.taskBadge) return;
  S.taskBadge.textContent = k > 9 ? "9+" : String(k);
  S.taskBadge.hidden = !k;
  S.taskBtn.classList.toggle("has", !!k);
  relabel(S.taskBtn, k ? `${W.tasks || ""} (${k})` : W.tasks);
}

function toggleTasks() {
  if (S.menu && S.menu.anchor === S.taskBtn) { closeMenus(true); return; }
  const bid = S.bid;
  if (!bid) return;
  const el = h("div", { class: "bch-menu bch-hmenu bch-tmenu", role: "menu", "aria-label": W.tasks || "" });
  let data = null, first = true;
  const act = async (t, path) => {
    if (path === "cancel" && !await confirmAction({ title: W.task_cancel || "", text: fill(W.task_cancel_confirm, { title: t.title }), okText: W.task_cancel || "", danger: true, steer: false })) return;
    try { await api(`chats/${encodeURIComponent(t.chat_id)}/tasks/${encodeURIComponent(t.id)}/${path}`, { body: {} }); }
    catch (e) { failed(e); return; }
    load();
  };
  const row = t => h("div", { class: `bch-hrow bch-trow s-${t.status}`, "data-tid": t.id },
    h("button", { type: "button", class: "bch-mi", role: "menuitem", "data-tip": t.brief ? t.brief.slice(0, 300) : " ",
      onclick: () => {
        closeMenus();
        if (t.chat_id !== S.cid && t.chat_open !== false) { S.last.set(S.bid, t.chat_id); loadChat(t.chat_id); }
      } },
      t.status === "running" ? h("span", { class: "bch-pulse sm", "aria-hidden": "true" }) : icon(t.kind === "background" ? "bolt" : "clock", 14),
      h("span", { class: "bch-tcol" }, h("span", { class: "bch-ht" }, t.title),
        h("span", { class: "bch-tw" }, [t.kind_label, t.when, t.repeat].filter(Boolean).join(" · ")),
        t.wait ? h("span", { class: "bch-tw wait" }, t.wait) : null)),
    t.can_run ? btn("bch-hdel bch-hrun", W.task_run, () => act(t, "run"), icon("play", 14)) : null,
    t.open ? btn("bch-hdel", W.task_cancel, () => act(t, "cancel"), icon("x", 14)) : null);
  const draw = () => {
    const list = data ? data.tasks || [] : [];
    const open = list.filter(t => t.open), done = list.filter(t => !t.open).slice(0, 5);
    const kids = [h("div", { class: "bch-mh" }, W.tasks || "")];
    if (data && !open.length) kids.push(h("div", { class: "bch-mempty" }, W.tasks_empty || ""));
    kids.push(...open.map(row));
    if (done.length) kids.push(h("div", { class: "bch-mh sub" }, W.task_earlier || ""), ...done.map(row));
    kids.push(h("a", { class: "bch-mi bch-tlink", role: "menuitem", href: `#/b/${encodeURIComponent(bid)}/schedule`,
      onclick: () => { closeMenus(); if (mode() === "switch") setView(bid, "builder"); } }, icon("history", 14), h("span", null, W.tasks_schedule || "")));
    const f = el.contains(document.activeElement) ? document.activeElement : null;
    const at = f && f.closest(".bch-hrow");
    const key = at ? at.dataset.tid : null;
    const part = !f ? null : f.classList.contains("bch-tlink") ? "link" : f.classList.contains("bch-hrun") ? "run"
      : f.classList.contains("bch-hdel") ? "cancel" : "row";
    el.replaceChildren(...kids);
    const firstAnswer = first && !!data;
    if (firstAnswer) first = false;
    if (!f) return;
    if (firstAnswer) { (el.querySelector(".bch-trow .bch-mi") || el.querySelector("[role^=menuitem]")).focus({ preventScroll: true }); return; }
    const sel = part === "link" ? ".bch-tlink" : key ? `.bch-hrow[data-tid="${CSS.escape(key)}"] ${part === "run" ? ".bch-hrun" : part === "cancel" ? ".bch-hdel:not(.bch-hrun)" : ".bch-mi"}` : null;
    const to = (sel && el.querySelector(sel)) || (key && el.querySelector(`.bch-hrow[data-tid="${CSS.escape(key)}"] .bch-mi`)) || el.querySelector("[role^=menuitem]");
    if (to) to.focus({ preventScroll: true });
  };
  const load = () => api(`businesses/${encodeURIComponent(bid)}/chat/tasks`).then(r => {
    if (bid !== S.bid || !r) return;
    data = r;
    setTaskCount(r.open);
    if (S.menu && S.menu.el === el) draw();
  }).catch(() => {  });
  draw();
  openMenu(S.taskBtn, el, S.head);
  if (S.menu && S.menu.el === el) S.menu.reload = load;
  load();
}

async function deleteChat(c) {
  closeMenus();
  const ok = await confirmAction({ title: W.delete_chat || "", text: W.delete_confirm || "", okText: W.delete_chat || "", danger: true, steer: false });
  if (!ok) return;
  try { await api(`chats/${encodeURIComponent(c.id)}`, { method: "DELETE" }); }
  catch (e) { failed(e); return; }
  if (S.boot) S.boot.chats = (S.boot.chats || []).filter(x => x.id !== c.id);
  if (S.last.get(S.bid) === c.id) S.last.delete(S.bid);
  if (c.id === S.cid) newChat();
  else paint();
}
