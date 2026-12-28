
import { S, api, rawFetch, sseParser, h, on, sleep, BACKOFF_S, errorWords, safeHref, openExternal, listOf, sheet } from "./util.js";
import { t, setServerLang, choice, onLang, lang } from "./i18n.js";
import * as chat from "./chat.js";
import * as drawer from "./drawer.js";
import { openBrowser, isOpen as browserOpen } from "./browser.js";
import * as push from "./push.js";

const $ = id => document.getElementById(id);
const POLL_MS = 60000;

function applyStatic() {
  document.documentElement.lang = lang();
  document.title = t("app_name");
  for (const el of document.querySelectorAll("[data-i18n-aria]")) {
    const w = t(el.dataset.i18nAria);
    el.setAttribute("aria-label", w);
    el.title = w;
  }
  const bc = $("browser-chip");
  bc.textContent = t("browser_chip");
  bc.title = t("browser_chip_tip");
  chat.placeholder();
  drawBanner();
}

function fixManifest() {
  const l = $("manifest");
  if (l) l.href = new URL("manifest.webmanifest", location.href).href;
}

function drawTop() {
  const c = S.chats.get(S.chatId);
  $("chat-name").textContent = c && c.name ? c.name : t("app_name");
  $("chat-avatar").replaceWith(Object.assign(drawer.avatarFor(c), { id: "chat-avatar" }));
  drawUnread();
}

function drawUnread() {
  let total = 0, others = 0;
  for (const c of S.chats.values()) {
    const n = Number(c.unread || 0);
    if (!(n > 0)) continue;
    total += n;
    if (c.id !== S.chatId) others += n;
  }
  $("menu-dot").hidden = others <= 0;
  push.setBadge(total);
}

const BAN = { gate: "", waking: false, offline: false, down: false, error: "" };
function drawBanner() {
  const b = $("banner");
  if (!b) return;
  b.replaceChildren();
  b.classList.remove("shimmer");
  if (BAN.gate === "signin") b.append(t("sign_in_again"));
  else if (BAN.gate === "no_plan" || BAN.gate === "trial_ended") {
    b.append(t(BAN.gate) + " ");
    const href = safeHref(String((S.boot && S.boot.upgrade_url) || "")) || new URL("/app/bot/plans", location.origin).href;
    const a = h("a", { href, target: "_blank", rel: "noopener noreferrer" }, t("see_plans"));
    a.addEventListener("click", e => { if (window.HyperCBotNative) { e.preventDefault(); openExternal(href); } });
    b.append(a);
  } else if (BAN.waking) { b.append(t("waking")); b.classList.add("shimmer"); }
  else if (BAN.offline) b.append(t("offline"));
  else if (BAN.down) b.append(t("reconnecting"));
  else if (BAN.error) b.append(BAN.error);
  b.hidden = !b.textContent;
}
on("waking", w => { BAN.waking = !!w; if (w) BAN.gate = ""; drawBanner(); });
on("offline", o => { BAN.offline = !!o; drawBanner(); });
on("gate", g => { BAN.gate = g || ""; drawBanner(); });
addEventListener("offline", () => { BAN.offline = true; drawBanner(); });
addEventListener("online", () => { BAN.offline = false; drawBanner(); });

const ST = { es: null, lastId: 0, retryMs: 2000, shared: false, leader: false, release: null, queued: null, bc: null,
  tries: 0, timer: 0, soon: 0, broke: false, opened: false, hiddenAt: 0 };
const CHANNEL = "hcb-bot-stream:" + location.pathname;
const NAMED = ["message", "update", "typing", "chat", "pace", "browser", "task"];

function parse(m, kind) {
  let d;
  try { d = JSON.parse(m.data); } catch { return null; }
  if (!d || typeof d !== "object") return null;
  const lid = Number(m.lastEventId) || 0;
  if (typeof d.kind === "string" && d.data !== undefined) {
    return { id: Number(d.id) || lid, kind: d.kind, chat_id: d.chat_id ?? null, data: d.data && typeof d.data === "object" ? d.data : {} };
  }
  return { id: lid, kind, chat_id: d.chat_id ?? (d.message && d.message.chat_id) ?? null, data: d };
}

function onEvent(ev, relayed) {
  if (!ev || typeof ev !== "object") return;
  if (ev.id) {
    if (ev.id <= ST.lastId) return;
    ST.lastId = ev.id;
  }
  if (ST.leader && !relayed && ST.bc) ST.bc.postMessage({ ev });
  dispatch(ev);
}

function dispatch(ev) {
  const d = ev.data || {};
  switch (ev.kind) {
    case "message":
    case "update": {
      const m = d.message;
      if (!m || typeof m !== "object") return;
      chat.onMessageEvent(m, ev.kind);
      if (ev.kind === "message" && (m.role === "bot" || m.role === "card")) {
        const c = S.chats.get(m.chat_id);
        if (c) {
          c.last_msg_at = m.created_at || c.last_msg_at;
          if (m.chat_id !== S.chatId || document.hidden) c.unread = Number(c.unread || 0) + 1;
          drawer.updateChat(c);
        }
        drawUnread();
        if (m.chat_id === S.chatId && m.role === "bot") push.maybeOfferChip();
      }
      return;
    }
    case "typing": chat.onTyping(ev.chat_id, d); return;
    case "chat": onChat(d.chat); return;
    case "pace": if (S.boot && d.pace) { S.boot.pace = d.pace; drawer.refreshIf("plan"); drawer.refreshIf("root"); } return;
    case "browser": {
      const bid = String(d.bid || "bot");
      if (bid === "bot" && (d.state === "opened" || d.state === "closed")) setBrowserChip(d.state === "opened");
      return;
    }
    case "task": drawer.refreshIf("tasks"); return;
    default: return;
  }
}

function setDown(on) {
  clearTimeout(ST.soon); ST.soon = 0;
  BAN.down = on;
  drawBanner();
  if (ST.leader && ST.bc) ST.bc.postMessage({ down: on });
}

function openStream() {
  clearTimeout(ST.timer);
  if (ST.es) return;
  const conn = ST.es = { ac: new AbortController(), open: false };
  readStream(conn);
}

async function readStream(conn) {
  const hd = { Accept: "text/event-stream" };
  if (ST.lastId) hd["Last-Event-ID"] = String(ST.lastId);
  let r;
  try {
    r = await rawFetch("api/bot/stream" + (ST.lastId ? `?after=${ST.lastId}` : ""),
      { background: true, headers: hd, signal: conn.ac.signal });
  } catch {
    streamEnded(conn, "net");
    return;
  }
  if (ST.es !== conn) { conn.ac.abort(); return; }
  const type = (r.headers.get("Content-Type") || "").toLowerCase();
  if (!r.ok || !r.body || !type.startsWith("text/event-stream")) {
    try { await r.body?.cancel(); } catch {  }
    streamEnded(conn, "http");
    return;
  }
  conn.open = true;
  ST.tries = 0;
  setDown(false);
  if (ST.broke || !ST.opened) { ST.broke = false; resync(); }
  ST.opened = true;
  const feed = sseParser(m => {
    if (ST.es === conn && NAMED.includes(m.type)) onEvent(parse(m, m.type), false);
  }, ms => { ST.retryMs = Math.min(Math.max(ms, 500), 60000); });
  const dec = new TextDecoder();
  try {
    const reader = r.body.getReader();
    for (;;) {
      const { value, done } = await reader.read();
      if (done || ST.es !== conn) break;
      feed(dec.decode(value, { stream: true }));
    }
  } catch {  }
  streamEnded(conn, "end");
}

function streamEnded(conn, why) {
  if (ST.es !== conn) return;
  ST.es = null;
  conn.ac.abort();
  ST.broke = true;
  const again = () => { if (ST.leader || !ST.shared) openStream(); };
  if (why === "end") {
    ST.timer = setTimeout(again, ST.retryMs);
    if (!BAN.down && !ST.soon) ST.soon = setTimeout(() => { ST.soon = 0; if (!(ST.es && ST.es.open)) setDown(true); }, ST.retryMs + 2000);
    return;
  }
  if (why === "http") setDown(true);
  else if (!BAN.down && !ST.soon) ST.soon = setTimeout(() => { ST.soon = 0; if (!(ST.es && ST.es.open)) setDown(true); }, 2000);
  const s = BACKOFF_S[Math.min(ST.tries++, BACKOFF_S.length - 1)];
  ST.timer = setTimeout(again, s * 1000);
}

function closeStream() {
  clearTimeout(ST.timer);
  const conn = ST.es;
  ST.es = null;
  if (conn) conn.ac.abort();
}

function resync() {
  if (ST.leader && ST.bc) ST.bc.postMessage({ resync: true });
  chat.resync();
  refreshChats();
  refreshBrowserChip();
}

let chipSeq = 0;
function setBrowserChip(open) { chipSeq++; $("browser-chip").hidden = !open; }
async function refreshBrowserChip() {
  const at = chipSeq;
  try {
    const s = await api("bot/browser/state", { background: true });
    if (at === chipSeq && s && typeof s === "object" && typeof s.open === "boolean") $("browser-chip").hidden = !s.open;
  } catch {  }
}

function onChat(c) {
  if (!c || !c.id) return;
  drawer.updateChat(c);
  if (c.status === "archived") {
    S.chats.delete(c.id);
    if (c.id === S.chatId) pickChat(mainChatId());
    drawer.render();
  } else if (c.id === S.chatId) { drawTop(); chat.placeholder(); }
  drawUnread();
}

function mainChatId() {
  return (S.boot && S.boot.main_chat_id) || ([...S.chats.values()].find(c => c.kind === "main") || {}).id || "";
}

function elect() {
  if (ST.leader || ST.queued || document.hidden) return;
  const ac = ST.queued = new AbortController();
  navigator.locks.request(CHANNEL, { signal: ac.signal }, () => new Promise(release => {
    ST.queued = null;
    if (document.hidden) { release(); return; }
    ST.leader = true; ST.release = release;
    openStream();
  })).catch(() => { if (ST.queued === ac) ST.queued = null; });
}

function onVisibility() {
  if (document.hidden) {
    ST.hiddenAt = Date.now();
    if (ST.queued) { ST.queued.abort(); ST.queued = null; }
    if (ST.leader) {
      closeStream();
      ST.leader = false;
      const r = ST.release; ST.release = null;
      if (r) r();
    } else if (!ST.shared) closeStream();
    return;
  }
  const away = ST.hiddenAt && Date.now() - ST.hiddenAt > 10000;
  ST.hiddenAt = 0;
  if (ST.shared) elect(); else openStream();
  if (away) resync();
}

function startStream() {
  document.addEventListener("visibilitychange", onVisibility);
  if (document.hidden) ST.hiddenAt = Date.now();
  ST.shared = !!(navigator.locks && typeof BroadcastChannel === "function");
  if (!ST.shared) { if (!document.hidden) openStream(); return; }
  const bc = ST.bc = new BroadcastChannel(CHANNEL);
  bc.onmessage = ({ data: d }) => {
    if (!d || typeof d !== "object") return;
    if (d.ev) onEvent(d.ev, true);
    else if ("down" in d) { if (!ST.leader) { BAN.down = !!d.down; drawBanner(); } }
    else if (d.resync) { if (!ST.leader) { chat.resync(); refreshChats(); refreshBrowserChip(); } }
    else if (d.hello && ST.leader) bc.postMessage({ down: BAN.down });
  };
  elect();
  bc.postMessage({ hello: true });
}

async function refreshChats() {
  try {
    const r = await api("bot/chats", { background: true });
    const list = listOf(r, "chats");
    if (!list.length) return;
    const seen = new Set();
    for (const c of list) {
      if (!c || !c.id) continue;
      seen.add(c.id);
      S.chats.set(c.id, { ...(S.chats.get(c.id) || {}), ...c });
      if (c.busy) chat.noteBusy(c.id);
    }
    for (const id of [...S.chats.keys()]) if (!seen.has(id)) S.chats.delete(id);
    const cur = S.chats.get(S.chatId);
    if (cur) cur.unread = document.hidden ? cur.unread : 0;
    drawer.render();
    drawTop();
  } catch {  }
}

function hashChat() {
  const m = /(?:^#|&)c=([A-Za-z0-9_-]{1,64})/.exec(location.hash || "");
  return m ? m[1] : "";
}

const LAST_CHAT_KEY = "hcb.bot.last_chat";
function lastChat() { try { return localStorage.getItem(LAST_CHAT_KEY) || ""; } catch { return ""; } }

function pickChat(id) {
  if (!id) return;
  if (id !== S.chatId) chat.openChat(id);
  if (hashChat() !== id) history.replaceState(null, "", location.pathname + location.search + "#c=" + id);
}

function newSubBot() {
  const name = h("input", { type: "text", maxlength: "80", autocomplete: "off", "aria-label": t("new_bot_name") });
  const purpose = h("textarea", { rows: "3", maxlength: "2000", "aria-label": t("new_bot_purpose") });
  const err = h("div", { class: "footer error", hidden: true });
  const create = h("button", { class: "chip primary", type: "submit" }, t("create"));
  const form = h("form", { class: "new-bot", autocomplete: "off" },
    h("p", { class: "hint muted small" }, t("new_bot_hint")),
    h("label", { class: "field" }, h("span", { class: "label" }, t("new_bot_name")), name),
    h("label", { class: "field" }, h("span", { class: "label" }, t("new_bot_purpose")), purpose),
    h("div", { class: "chips" }, create), err);
  const s = sheet(t("new_bot"), form);
  let busy = false;
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (busy || !name.value.trim()) { name.focus(); return; }
    busy = true; create.classList.add("busy");
    try {
      const r = await api("bot/chats", { body: { name: name.value.trim(), purpose: purpose.value.trim() } });
      const c = r && r.chat && typeof r.chat === "object" ? r.chat : r;
      if (c && c.id) { S.chats.set(c.id, c); drawer.render(); s.close(); pickChat(c.id); }
    } catch (e2) {
      err.textContent = errorWords(e2) || t("error", { detail: e2.status || "" });
      err.hidden = false;
    } finally { busy = false; create.classList.remove("busy"); }
  });
  name.focus();
}

function closeMore() {
  $("more-menu").hidden = true;
  $("more-btn").setAttribute("aria-expanded", "false");
}
function toggleMore() {
  const m = $("more-menu");
  if (!m.hidden) { closeMore(); return; }
  m.replaceChildren(...drawer.moreItems().map(([label, side, pick, key]) => {
    const b = h("button", { class: "more-item", type: "button", role: "menuitem", dataset: { item: key } },
      h("span", { class: "grow" }, label), side ? h("span", { class: "side" }, side) : null);
    b.addEventListener("click", e => { e.stopPropagation(); closeMore(); pick(); });
    return b;
  }));
  m.hidden = false;
  $("more-btn").setAttribute("aria-expanded", "true");
  const first = m.querySelector("button");
  if (first) first.focus();
}

function wire() {
  fixManifest();
  chat.initChat();
  drawer.initDrawer({ onPickChat: pickChat, onNewBot: newSubBot });
  chat.setBrowserOpener(opts => openBrowser({ ...opts, post: chat.postCard }));
  $("menu-btn").addEventListener("click", () => drawer.toggleDrawer());
  $("more-btn").addEventListener("click", e => { e.stopPropagation(); toggleMore(); });
  document.addEventListener("click", e => { if (!$("more-menu").hidden && !$("more-menu").contains(e.target)) closeMore(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("more-menu").hidden) { closeMore(); $("more-btn").focus(); } });
  $("browser-chip").addEventListener("click", () => { if (!browserOpen()) openBrowser({ bid: "bot" }); });
  on("chat-open", id => {
    try { if (id) localStorage.setItem(LAST_CHAT_KEY, id); } catch {  }
    drawTop(); drawer.render();
  });
  on("chat-changed", onChat);
  on("unread", drawUnread);
  on("chat-gone", id => {
    S.chats.delete(id);
    drawer.render();
    const main = S.boot && S.boot.main_chat_id;
    if (main && main !== id) pickChat(main);
  });
  on("open-url", u => {
    try { const x = new URL(u, location.href); const m = /c=([A-Za-z0-9_-]{1,64})/.exec(x.hash || ""); if (m) pickChat(m[1]); } catch {  }
  });
  addEventListener("hashchange", () => { const id = hashChat(); if (id && id !== S.chatId && S.chats.has(id)) chat.openChat(id); });
  onLang(() => { applyStatic(); drawTop(); });
  applyStatic();
}

function start(b) {
  S.boot = b && typeof b === "object" ? b : {};
  const st = S.boot.settings && typeof S.boot.settings === "object" ? S.boot.settings : {};
  const saved = String(st.lang ?? st["bot.lang"] ?? "");
  setServerLang(saved);
  if (choice() && choice() !== saved) api("bot/settings", { body: { lang: choice() } }).catch(() => null);
  for (const c of listOf(S.boot.chats, "chats")) {
    if (!c || !c.id) continue;
    S.chats.set(c.id, c);
    if (c.busy) chat.noteBusy(c.id);
  }
  BAN.error = ""; BAN.gate = "";
  if (Number.isFinite(Number(S.boot.last_event_id)) && Number(S.boot.last_event_id) > ST.lastId) ST.lastId = Number(S.boot.last_event_id);
  applyStatic();
  const want = hashChat();
  const main = mainChatId() || ([...S.chats.keys()][0] || "");
  const last = lastChat();
  pickChat(want && S.chats.has(want) ? want : last && S.chats.has(last) ? last : main);
  drawer.render();
  refreshBrowserChip();
  startStream();
  push.init();
  setInterval(() => { if (!document.hidden) refreshChats(); }, POLL_MS);
}

async function boot() {
  for (let i = 0; ; i++) {
    let b;
    try {
      b = await api("bot/bootstrap");
    } catch (e) {
      if (e.status === 401) BAN.gate = "signin";
      else if (e.state === "no_plan" || e.state === "trial_ended") BAN.gate = e.state;
      else if (!e.retryable) BAN.error = t("error", { detail: errorWords(e) || e.status });
      drawBanner();
      await sleep(BACKOFF_S[Math.min(i, BACKOFF_S.length - 1)] * 1000);
      continue;
    }
    start(b);
    return;
  }
}

wire();
boot();

window.hcbBot = { state: S };
