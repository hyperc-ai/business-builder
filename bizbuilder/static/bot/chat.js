
import { S, api, h, linkify, emit, on, BACKOFF_S, newClientId, errorWords, when, setWaking } from "./util.js";
import { t, onLang } from "./i18n.js";
import { renderCard } from "./cards.js";

const OUTBOX_KEY = "hcb.bot.outbox";
const TYPING_TTL_MS = 5 * 60 * 1000;

const C = {
  chatId: null,
  pinned: true,
  msgs: new Map(),
  nodes: new Map(),
  pending: new Map(),
  firstId: null, lastId: 0, more: false,
  typing: new Map(),
  gen: 0,
  loaded: false,
  openTries: 0,
};
const E = {};
let typingTimer = 0, readTimer = 0, pumpTimer = 0, pumping = false;
let memBox = null;

function readBox() {
  try {
    const v = JSON.parse(localStorage.getItem(OUTBOX_KEY) || "{}");
    return v && typeof v === "object" && !Array.isArray(v) ? v : {};
  } catch { return memBox || {}; }
}
function writeBox(box) {
  try {
    if (Object.keys(box).length) localStorage.setItem(OUTBOX_KEY, JSON.stringify(box));
    else localStorage.removeItem(OUTBOX_KEY);
  } catch { memBox = box; }
}
function boxPut(it) { const b = readBox(); b[it.client_id] = it; writeBox(b); }
function boxDrop(cid) { const b = readBox(); delete b[cid]; writeBox(b); }
export function outboxItems() { return Object.values(readBox()).filter(x => x && x.client_id && typeof x.text === "string").sort((a, b) => a.seq - b.seq); }
export function clearOutbox() { memBox = null; try { localStorage.removeItem(OUTBOX_KEY); } catch {  } }

let seqN = 0;
export function send(text) {
  const s = String(text || "").replace(/\s+$/, "");
  if (!s.trim()) return null;
  const it = { client_id: newClientId(), chat_id: C.chatId || "", text: s.slice(0, 8000), seq: Date.now() * 1000 + (seqN++ % 1000), tries: 0, next_at: 0 };
  boxPut(it);
  drawPending(it);
  scrollBottom(true);
  pump();
  return it.client_id;
}

export async function pump() {
  if (pumping) return;
  pumping = true;
  clearTimeout(pumpTimer);
  try {
    for (;;) {
      const items = outboxItems();
      if (!items.length) { emit("offline", false); break; }
      const it = items[0];
      if (!it.chat_id) {
        if (!C.chatId) break;
        it.chat_id = C.chatId; boxPut(it);
      }
      const wait = (it.next_at || 0) - Date.now();
      if (wait > 0) { pumpTimer = setTimeout(pump, wait); break; }
      let r;
      try {
        r = await api(`bot/chats/${encodeURIComponent(it.chat_id)}/messages`, { body: { text: it.text, client_id: it.client_id } });
      } catch (e) {
        if (e.retryable) {
          const tries = (it.tries || 0) + 1;
          const s = BACKOFF_S[Math.min(tries - 1, BACKOFF_S.length - 1)];
          boxPut({ ...it, tries, next_at: Date.now() + s * 1000 });
          if (e.status === 0) emit("offline", true);
          markPending(it.client_id, "queued");
          pumpTimer = setTimeout(pump, s * 1000);
          break;
        }
        if (e.status === 401) {
          pumpTimer = setTimeout(pump, 30000);
          break;
        }
        boxDrop(it.client_id);
        const code = (e.body && e.body.code) || (e.detail && e.detail.code);
        if (e.status === 422 && code === "secret") secretRefused(it, e);
        else failedPending(it, e);
        continue;
      }
      boxDrop(it.client_id);
      emit("offline", false);
      acked(it, r && r.message ? r.message : r);
    }
  } finally {
    pumping = false;
  }
}

function drawPending(it) {
  if (it.chat_id && it.chat_id !== C.chatId) return;
  if (C.pending.has(it.client_id)) return;
  const el = userBubble(it.text, "sending");
  el.dataset.cid = it.client_id;
  el.dataset.pending = "1";
  C.pending.set(it.client_id, el);
  E.list.appendChild(el);
  updateEmpty();
}

function markPending(cid, state) {
  const el = C.pending.get(cid);
  if (el) setMark(el, state);
}

function acked(it, m) {
  const el = C.pending.get(it.client_id);
  if (!m || typeof m !== "object" || !m.id) {
    if (el) setMark(el, "queued");
    return;
  }
  C.pending.delete(it.client_id);
  if (m.chat_id && m.chat_id !== C.chatId) { if (el) el.remove(); return; }
  if (C.nodes.has(+m.id)) {
    if (el && C.nodes.get(+m.id) !== el) el.remove();
    upsert(m);
    return;
  }
  if (el) {
    delete el.dataset.pending;
    el.dataset.id = String(m.id);
    el.dataset.move = "1";
    C.nodes.set(+m.id, el);
  }
  upsert(m);
}

function secretRefused(it, e) {
  const el = C.pending.get(it.client_id);
  C.pending.delete(it.client_id);
  if (el) el.remove();
  const b = e.body || {};
  const words = (typeof b.detail === "string" && b.detail) || (typeof b.said === "string" && b.said) || t("secret_refused");
  E.list.appendChild(h("div", { class: "msg local-note", role: "status" }, words));
  if (b.card && typeof b.card === "object" && b.card.id) upsert(b.card);
  scrollBottom(true);
}

function failedPending(it, e) {
  const el = C.pending.get(it.client_id);
  if (!el) return;
  C.pending.delete(it.client_id);
  setMark(el, "failed");
  el.title = errorWords(e) || t("failed");
  el.setAttribute("role", "button");
  el.tabIndex = 0;
  const retry = () => {
    el.removeEventListener("click", retry);
    el.remove();
    send(it.text);
  };
  el.addEventListener("click", retry);
}

const SVGNS = "http://www.w3.org/2000/svg";
function icon(d) {
  const svg = document.createElementNS(SVGNS, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(SVGNS, "path");
  p.setAttribute("d", d);
  p.setAttribute("fill", "none");
  p.setAttribute("stroke", "currentColor");
  p.setAttribute("stroke-width", "1.6");
  p.setAttribute("stroke-linecap", "round");
  p.setAttribute("stroke-linejoin", "round");
  svg.appendChild(p);
  return svg;
}
const CLOCK = "M8 1.8a6.2 6.2 0 1 0 0 12.4A6.2 6.2 0 0 0 8 1.8zM8 4.6V8l2.3 1.5";
const TICK = "M3 8.4l3.1 3.1L13 4.6";

function markEl(state) {
  const label = t(state === "seen" ? "seen" : state === "failed" ? "failed" : state === "sending" ? "sending" : "queued");
  return h("span", { class: "mark", role: "img", "aria-label": label, title: label, dataset: { state } },
    state === "seen" ? icon(TICK) : state === "failed" ? "!" : icon(CLOCK));
}

function setMark(el, state) {
  const old = el.querySelector(".mark");
  const m = markEl(state);
  if (old) old.replaceWith(m); else el.appendChild(m);
  el.dataset.status = state;
  el.classList.toggle("sending", state === "sending");
  el.classList.toggle("failed", state === "failed");
}

function userBubble(text, state) {
  const el = h("div", { class: "msg user" }, h("span", { class: "text" }, linkify(text)));
  setMark(el, state);
  return el;
}

function chatName(id) {
  const c = S.chats.get(id);
  return c ? c.name : "";
}

function render(m) {
  let el;
  const role = m.role;
  if (role === "card" || (m.card && typeof m.card === "object")) {
    el = renderCard(m, CARD_CTX);
  } else if (role === "user") {
    el = userBubble(m.text || "", m.status === "seen" ? "seen" : "queued");
  } else if (role === "peer") {
    el = h("div", { class: "msg peer" },
      h("span", { class: "author" }, t("from_bot", { name: chatName(m.author) || m.author || "" })), linkify(m.text || ""));
  } else {
    el = h("div", { class: "msg bot" }, linkify(m.text || ""));
  }
  el.dataset.id = String(m.id);
  el.dataset.role = role || "bot";
  if (m.created_at && role !== "card") el.title = el.title || when(m.created_at);
  return el;
}

function place(el, id) {
  for (const k of E.list.children) {
    if (k === el) continue;
    if (k.dataset.id && +k.dataset.id > id) { E.list.insertBefore(el, k); return; }
  }
  const firstPending = [...E.list.children].find(k => k !== el && k.dataset.pending);
  E.list.insertBefore(el, firstPending || null);
}

const endsTurn = m => (m.role === "bot" || m.role === "card") && !!m.meta && typeof m.meta === "object" &&
  !!(m.meta.final || (m.role === "bot" && (m.meta.paced || m.meta.error)));

export function upsert(m) {
  if (!m || typeof m !== "object" || !m.id) return;
  if (m.chat_id && C.chatId && m.chat_id !== C.chatId) return;
  const id = +m.id;
  if (m.role === "system") {
    if (C.firstId === null || id < C.firstId) C.firstId = id;
    if (id > C.lastId) C.lastId = id;
    return;
  }
  const prev = C.msgs.get(id);
  if (prev && Number(prev.updated_at) > Number(m.updated_at)) return;
  if (prev && C.nodes.has(id) && C.nodes.get(id).isConnected && sameMessage(prev, m)) return;
  const near = nearBottom();
  const fresh = !prev && id > C.lastId;
  C.msgs.set(id, m);
  let old = C.nodes.get(id);
  if (!old && m.role === "user") old = adoptPending(m);
  const el = render(m);
  if (old && old.isConnected) {
    old.replaceWith(el);
    if (old.dataset.pending || old.dataset.move) place(el, id);
  } else place(el, id);
  C.nodes.set(id, el);
  if (C.firstId === null || id < C.firstId) C.firstId = id;
  if (id > C.lastId) C.lastId = id;
  if (endsTurn(m)) clearTyping(m.chat_id || C.chatId);
  updateEmpty();
  scrollBottom(fresh || near);
}

function sameMessage(a, b) {
  try {
    return a.updated_at === b.updated_at && a.status === b.status && a.text === b.text &&
      JSON.stringify(a.card ?? null) === JSON.stringify(b.card ?? null);
  } catch { return false; }
}

function adoptPending(m) {
  if (m.client_id && C.pending.has(m.client_id)) {
    const el = C.pending.get(m.client_id);
    C.pending.delete(m.client_id);
    return el;
  }
  for (const [cid, el] of C.pending) {
    const txt = el.querySelector(".text");
    if (txt && txt.textContent === (m.text || "")) { C.pending.delete(cid); return el; }
  }
  return null;
}

function updateEmpty() {
  const empty = !E.list.querySelector(".msg, .card");
  let hint = E.list.querySelector(".empty-hint");
  if (empty && !hint) E.list.appendChild(h("div", { class: "empty-hint" }, t("empty")));
  else if (!empty && hint) hint.remove();
}

function nearBottom() {
  const s = E.scroller;
  return !s || s.scrollHeight - s.scrollTop - s.clientHeight < 140;
}
export function scrollBottom(force) {
  if (!E.scroller) return;
  if (!force && !C.pinned && !nearBottom()) return;
  C.pinned = true;
  const go = () => { if (C.pinned) E.scroller.scrollTop = E.scroller.scrollHeight; };
  go();
  requestAnimationFrame(go);
}

let openBrowserFn = null;
export function setBrowserOpener(fn) { openBrowserFn = fn; }
const CARD_CTX = {
  async post(m, body) {
    const r = await api(`bot/messages/${encodeURIComponent(m.id)}/card`, { body });
    if (r && r.message && typeof r.message === "object") {
      const msg = r.message;
      if (r.said && msg.card && typeof msg.card === "object" && !msg.card.said) msg.card = { ...msg.card, said: r.said };
      upsert(msg);
    }
    return r || {};
  },
  openBrowser(opts) { if (openBrowserFn) openBrowserFn(opts); },
  redraw(m) { upsert(m); },
};
export const postCard = (mid, body) => CARD_CTX.post({ id: mid }, body);

export function onTyping(chatId, data) {
  if (!chatId) return;
  const d = data || {};
  if (d.on) C.typing.set(chatId, { on: true, label: String(d.label || ""), at: Date.now() });
  else C.typing.delete(chatId);
  drawTyping();
}
export function noteBusy(chatId) {
  if (!chatId || C.typing.has(chatId)) return;
  C.typing.set(chatId, { on: true, label: "", at: Date.now() });
  drawTyping();
}
function clearTyping(chatId) { if (chatId) C.typing.delete(chatId); drawTyping(); }
function drawTyping() {
  clearTimeout(typingTimer);
  const st = C.typing.get(C.chatId);
  const live = st && st.on && Date.now() - st.at < TYPING_TTL_MS;
  if (!live) { E.thinking.hidden = true; E.thinking.textContent = ""; return; }
  E.thinking.textContent = st.label || t("thinking");
  E.thinking.hidden = false;
  scrollBottom(true);
  typingTimer = setTimeout(drawTyping, Math.max(1000, TYPING_TTL_MS - (Date.now() - st.at) + 50));
}

export async function openChat(id) {
  if (!id) return;
  const gen = ++C.gen;
  C.chatId = id; S.chatId = id;
  C.msgs.clear(); C.nodes.clear(); C.pending.clear();
  C.firstId = null; C.lastId = 0; C.more = false; C.loaded = false;
  C.pinned = true;
  E.list.replaceChildren();
  E.older.hidden = true;
  drawTyping();
  placeholder();
  emit("chat-open", id);
  for (const it of outboxItems()) if (!it.chat_id || it.chat_id === id) drawPending(it);
  try {
    const r = await api(`bot/chats/${encodeURIComponent(id)}/messages?limit=50`);
    if (gen !== C.gen) return;
    for (const m of (r && r.messages) || []) upsert(m);
    C.more = !!(r && r.more);
    E.older.hidden = !C.more;
    C.loaded = true;
    C.openTries = 0;
  } catch (e) {
    if (gen !== C.gen) return;
    if (e.status === 404 || e.status === 410) { emit("chat-gone", id); return; }
    if (!e.retryable) {
      if (!E.list.querySelector(".load-failed")) {
        E.list.appendChild(h("div", { class: "msg local-note load-failed" }, t("load_failed", { detail: errorWords(e) })));
      }
      if (e.status !== 401) return;
    }
    const s = BACKOFF_S[Math.min(C.openTries++, BACKOFF_S.length - 1)];
    setTimeout(() => { if (gen === C.gen && !C.loaded) openChat(id); }, s * 1000);
  }
  updateEmpty();
  scrollBottom(true);
  markRead();
  pump();
}

export async function resync() {
  if (!C.chatId || !C.loaded) return;
  const gen = C.gen, id = C.chatId;
  try {
    for (let i = 0; ; i++) {
      if (i === 3) { openChat(id); return; }
      const r = await api(`bot/chats/${encodeURIComponent(id)}/messages?after=${C.lastId}&limit=100`, { background: true });
      if (gen !== C.gen) return;
      const ms = (r && r.messages) || [];
      for (const m of ms) upsert(m);
      if (!(r && r.more) || !ms.length) break;
    }
    const r2 = await api(`bot/chats/${encodeURIComponent(id)}/messages?limit=30`, { background: true });
    if (gen === C.gen) for (const m of (r2 && r2.messages) || []) upsert(m);
  } catch {  }
}

async function loadOlder() {
  if (!C.chatId || C.firstId === null) return;
  const gen = C.gen;
  E.older.disabled = true;
  try {
    const r = await api(`bot/chats/${encodeURIComponent(C.chatId)}/messages?before=${C.firstId}&limit=50`);
    if (gen !== C.gen) return;
    const s = E.scroller, from = s.scrollHeight - s.scrollTop;
    for (const m of (r && r.messages) || []) upsert(m);
    C.more = !!(r && r.more);
    E.older.hidden = !C.more;
    s.scrollTop = s.scrollHeight - from;
  } catch (e) {
    if (e.status) E.older.textContent = t("load_failed", { detail: errorWords(e) });
  } finally { E.older.disabled = false; }
}

export function markRead() {
  clearTimeout(readTimer);
  if (!C.chatId || document.hidden) return;
  const id = C.chatId;
  readTimer = setTimeout(() => {
    const c = S.chats.get(id);
    if (c) { c.unread = 0; emit("unread"); }
    api(`bot/chats/${encodeURIComponent(id)}/read`, { body: {} }).catch(() => {  });
  }, 400);
}

export function onMessageEvent(m, kind) {
  if (!m || typeof m !== "object") return;
  if (m.chat_id === C.chatId) {
    upsert(m);
    if (kind === "message" && (m.role === "bot" || m.role === "card")) markRead();
  }
}

export function currentChat() { return C.chatId; }
export function chatMessages() { return [...C.msgs.values()]; }

function redrawAll() {
  const ms = [...C.msgs.values()];
  for (const m of ms) {
    const el = C.nodes.get(+m.id);
    if (!el) continue;
    const fresh = render(m);
    el.replaceWith(fresh);
    C.nodes.set(+m.id, fresh);
  }
  for (const el of C.pending.values()) setMark(el, el.dataset.status || "sending");
  const hint = E.list.querySelector(".empty-hint");
  if (hint) hint.textContent = t("empty");
  E.older.textContent = t("load_older");
  drawTyping();
  placeholder();
}

export function placeholder() {
  const name = chatName(C.chatId) || t("app_name");
  E.input.placeholder = t("placeholder", { name });
  E.input.setAttribute("aria-label", t("placeholder", { name }));
}

const coarse = () => { try { return matchMedia("(pointer: coarse)").matches; } catch { return false; } };

function autosize() {
  const el = E.input;
  el.style.height = "auto";
  const max = 22 * 6 + 14;
  el.style.height = Math.min(Math.max(el.scrollHeight, 36), max) + "px";
}

function submit() {
  const v = E.input.value;
  if (!v.trim()) return;
  send(v);
  E.input.value = "";
  autosize();
}

export function initChat() {
  E.list = document.getElementById("messages");
  E.scroller = document.getElementById("scroller");
  E.thinking = document.getElementById("thinking");
  E.older = document.getElementById("older");
  E.input = document.getElementById("input");
  E.form = document.getElementById("composer");
  E.send = document.getElementById("send");
  E.older.textContent = t("load_older");
  E.older.addEventListener("click", loadOlder);
  E.scroller.addEventListener("scroll", () => {
    C.pinned = nearBottom();
    if (E.scroller.scrollTop < 40 && C.more && !E.older.disabled) loadOlder();
  }, { passive: true });
  try {
    const ro = new ResizeObserver(() => { if (C.pinned) E.scroller.scrollTop = E.scroller.scrollHeight; });
    ro.observe(E.list); ro.observe(E.scroller);
  } catch {  }
  E.form.addEventListener("submit", e => { e.preventDefault(); submit(); E.input.focus({ preventScroll: true }); });
  E.send.addEventListener("pointerdown", e => e.preventDefault());
  E.input.addEventListener("input", autosize);
  E.input.addEventListener("keydown", e => {
    if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
    if (e.shiftKey || e.altKey || coarse()) return;
    e.preventDefault();
    submit();
  });
  addEventListener("online", () => { for (const it of outboxItems()) boxPut({ ...it, next_at: 0 }); pump(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { markRead(); drawTyping(); } });
  addEventListener("storage", e => {
    if (e.key !== OUTBOX_KEY) return;
    for (const it of outboxItems()) {
      const known = C.pending.has(it.client_id) || [...C.nodes.values()].some(el => el.dataset.cid === it.client_id);
      if (!known && (!it.chat_id || it.chat_id === C.chatId)) drawPending(it);
    }
  });
  onLang(redrawAll);
  on("waking", w => { if (!w) pump(); });
  placeholder();
  autosize();
  setWaking(false);
}
