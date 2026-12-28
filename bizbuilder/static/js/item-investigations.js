import { h, api, md, safeUrl } from "./core.js";

const STORAGE = "hcb-item-investigations:v1:" + location.pathname;
const WINDOWS = new Map();
const FINISHED = new Set(["done", "failed", "stopped"]);
const STATUS = { queued: "Queued for investigation", running: "Investigating…", done: "Investigation complete",
  failed: "Investigation could not finish", stopped: "Investigation stopped", starting: "Starting investigation…" };
const TRACE_MAX = 80;
let host = null, nextZ = 0, storageError = "";
const text = (v, n = 2000) => typeof v === "string" ? v.slice(0, n) : "";
const finite = (v, fallback) => Number.isFinite(v) ? v : fallback;
const uid = () => typeof crypto.randomUUID === "function" ? crypto.randomUUID() :
  "item-" + Date.now().toString(36) + "-" + Array.from(crypto.getRandomValues(new Uint32Array(3)), x => x.toString(36)).join("");
const endpoint = s => `businesses/${encodeURIComponent(s.business_id)}/item-investigations`;

function constrain(r = {}) {
  if (!r || typeof r !== "object") r = {};
  const vw = Math.max(120, window.innerWidth), vh = Math.max(120, window.innerHeight), gap = 6;
  const w = Math.min(Math.max(Math.min(340, vw - gap * 2), finite(r.w, 560)), vw - gap * 2);
  const ht = Math.min(Math.max(Math.min(240, vh - gap * 2), finite(r.h, 600)), vh - gap * 2);
  return { x: Math.max(gap, Math.min(finite(r.x, 48), vw - w - gap)),
    y: Math.max(gap, Math.min(finite(r.y, 72), vh - ht - gap)), w, h: ht };
}

function place(win) {
  win.s.rect = constrain(win.s.rect);
  const r = win.s.rect;
  Object.assign(win.el.style, { left: `${r.x}px`, top: `${r.y}px`, width: `${r.w}px`, height: `${r.h}px` });
}

function storageNotice() {
  for (const win of WINDOWS.values()) { win.storage.textContent = storageError; win.storage.hidden = !storageError; }
}

function save() {
  const windows = [...WINDOWS.values()].map(w => w.s);
  try {
    localStorage.setItem(STORAGE, JSON.stringify({ version: 1, windows }));
    storageError = "";
  } catch {
    try {
      localStorage.setItem(STORAGE, JSON.stringify({ version: 1, windows: windows.map(s => ({ ...s, trace: [] })) }));
      storageError = "Activity could not be saved in this browser. Your open reports and window positions are saved.";
    } catch {
      storageError = "This browser could not save the investigation windows. Keep this page open to retain their latest content.";
    }
  }
  storageNotice();
}

function restore(v) {
  if (!v || typeof v !== "object" || !text(v.request_id, 120) || !text(v.business_id, 160) ||
      !text(v.menu, 2000) || !text(v.key, 2000)) return null;
  return { request_id: text(v.request_id, 120), business_id: text(v.business_id, 160),
    business_name: text(v.business_name, 200), menu: text(v.menu, 2000), key: text(v.key, 2000),
    id: typeof v.id === "number" || typeof v.id === "string" ? String(v.id).slice(0, 160) : null,
    title: text(v.title, 500), status: Object.hasOwn(STATUS, v.status) ? v.status : "starting",
    report: text(v.report, 300000), error: text(v.error, 2000), last_event_id: Math.max(0, finite(v.last_event_id, 0)),
    has_more_trace: v.has_more_trace === true, previous_report: v.previous_report === true,
    trace: Array.isArray(v.trace) ? v.trace.filter(t => t && typeof t === "object").slice(-TRACE_MAX).map(t => ({ id: finite(t.id, 0),
      kind: text(t.kind, 80), text: text(t.text, 1600) })) : [], rect: constrain(v.rect) };
}

export function initItemInvestigations() {
  if (host) return;
  host = h("div", { id: "item-investigations", "aria-label": "Item investigations" });
  document.body.appendChild(host);
  try {
    const raw = localStorage.getItem(STORAGE);
    if (raw) {
      const data = JSON.parse(raw);
      if (data && data.version === 1 && Array.isArray(data.windows)) {
        for (const item of data.windows) {
          const s = restore(item);
          if (s && !WINDOWS.has(s.request_id)) mount(s);
        }
      }
    }
  } catch {
    storageError = "Saved investigation windows could not be read in this browser.";
  }
  storageNotice();
  window.addEventListener("resize", () => { for (const win of WINDOWS.values()) place(win); save(); });
}

export function openItemInvestigation(b, menu, item) {
  initItemInvestigations();
  const same = [...WINDOWS.values()].find(w => w.s.business_id === b.id && w.s.menu === String(menu) &&
    w.s.key === String(item.key));
  if (same) { raise(same); same.move.focus(); return; }
  const n = WINDOWS.size % 7;
  const s = { request_id: uid(), business_id: b.id, business_name: b.name || "", menu: String(menu),
    key: String(item.key), id: null, title: item.title || String(item.key), status: "starting", report: "",
    trace: [], last_event_id: 0, has_more_trace: false, previous_report: false, error: "",
    rect: constrain({ x: 48 + n * 28, y: 72 + n * 28, w: 560, h: 600 }) };
  const win = mount(s);
  save();
  win.move.focus();
}

function raise(win) {
  if (++nextZ > 10000) { nextZ = 0; for (const w of WINDOWS.values()) w.el.style.zIndex = String(++nextZ); }
  win.el.style.zIndex = String(++nextZ);
}

function mount(s) {
  const status = h("div", { class: "ii-status", role: "status", "aria-live": "polite" });
  const storage = h("p", { class: "ii-warning small", hidden: true });
  const error = h("p", { class: "ii-error small", hidden: true });
  const previous = h("p", { class: "ii-previous small muted", hidden: true },
    "Previous findings are shown until this investigation publishes an update.");
  const report = h("div", { class: "ii-report" });
  const trace = h("div", { class: "ii-trace" });
  const activity = h("details", { class: "ii-activity", open: !s.report }, h("summary", null, "Investigation activity"), trace);
  const title = h("span", { class: "ii-title" }, s.title || s.key);
  const move = h("div", { class: "ii-move", tabindex: "0", role: "button",
    "aria-label": `Move investigation: ${s.title || s.key}. Arrow keys move the window; Shift and arrow keys resize it.`,
    title: "Drag to move. Arrow keys move; Shift + arrow keys resize." },
  h("span", { class: "ii-eyebrow" }, "Item investigation"), title);
  const close = h("button", { type: "button", class: "iconbtn ii-close", "aria-label": "Close investigation",
    title: "Close this window. The investigation task can finish in the background.", onclick: () => dismiss(win) }, "×");
  const resize = h("button", { type: "button", class: "ii-resize", "aria-label": "Resize investigation window",
    title: "Drag to resize. Arrow keys resize the window." }, "◢");
  const retry = h("button", { type: "button", class: "btn sm", hidden: true, onclick: () => {
    win.connection = ""; win.s.error = ""; win.failures = 0; draw(win); schedule(win, 0, true);
  } }, "Reconnect");
  const again = h("button", { type: "button", class: "btn sm ii-again", hidden: true,
    onclick: () => investigateAgain(win) }, "Investigate again");
  const body = h("div", { class: "ii-body" }, h("p", { class: "ii-context small muted" },
    [s.business_name, `Menu ${s.menu}`, s.key].filter(Boolean).join(" · ")), storage, error, previous, report, activity);
  const el = h("section", { class: "ii-window", role: "dialog", "aria-modal": "false",
    "aria-label": `Investigation: ${s.title || s.key}`, "data-request-id": s.request_id },
    h("header", { class: "ii-header" }, move, close),
    h("div", { class: "ii-toolbar" }, status, retry, again), body,
    h("footer", { class: "ii-footer" }, h("span", null, "Saved in this browser until you close it"), resize));
  const win = { s, el, move, title, status, storage, error, previous, report, trace, activity, retry, again, body,
    timer: 0, inflight: false, closed: false, connection: "", failures: 0, renderedReport: null, renderedTrace: null };
  WINDOWS.set(s.request_id, win);
  host.appendChild(el);
  place(win); raise(win); draw(win);
  el.addEventListener("pointerdown", () => raise(win));
  el.addEventListener("focusin", () => raise(win));
  el.addEventListener("keydown", e => {
    if (e.key === "Escape" && !e.defaultPrevented) { e.preventDefault(); e.stopPropagation(); dismiss(win); }
  });
  movement(win, move, false); movement(win, resize, true);
  if (!FINISHED.has(s.status) || s.has_more_trace) schedule(win, 0);
  return win;
}

function dismiss(win) {
  win.closed = true;
  clearTimeout(win.timer);
  if (win.abort) win.abort.abort();
  win.el.remove();
  WINDOWS.delete(win.s.request_id);
  save();
}

function investigateAgain(win) {
  if (win.closed || !["failed", "stopped"].includes(win.s.status)) return;
  clearTimeout(win.timer);
  if (win.abort) win.abort.abort();
  const s = win.s;
  WINDOWS.delete(s.request_id);
  s.request_id = uid();
  s.id = null; s.status = "starting"; s.error = ""; s.trace = []; s.last_event_id = 0;
  s.has_more_trace = false; s.previous_report = !!s.report;
  win.connection = ""; win.failures = 0;
  WINDOWS.set(s.request_id, win);
  win.el.dataset.requestId = s.request_id;
  draw(win); raise(win); save(); win.move.focus({ preventScroll: true });
  schedule(win, 0);
}

function movement(win, handle, sizing) {
  handle.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    e.preventDefault();
    handle.focus({ preventScroll: true });
    const start = { ...win.s.rect }, x = e.clientX, y = e.clientY;
    handle.setPointerCapture(e.pointerId);
    const move = ev => {
      const dx = ev.clientX - x, dy = ev.clientY - y;
      win.s.rect = sizing ? { ...start, w: start.w + dx, h: start.h + dy } : { ...start, x: start.x + dx, y: start.y + dy };
      place(win);
    };
    const end = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", end);
      handle.removeEventListener("pointercancel", end);
      save();
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
  });
  handle.addEventListener("keydown", e => {
    const delta = { ArrowLeft: [-20, 0], ArrowRight: [20, 0], ArrowUp: [0, -20], ArrowDown: [0, 20] }[e.key];
    if (!delta) return;
    e.preventDefault(); e.stopPropagation();
    const r = win.s.rect, size = sizing || e.shiftKey;
    win.s.rect = size ? { ...r, w: r.w + delta[0], h: r.h + delta[1] } : { ...r, x: r.x + delta[0], y: r.y + delta[1] };
    place(win); save();
  });
}

function draw(win) {
  const s = win.s;
  const statusText = win.connection ? "Connection interrupted · reconnecting…" : STATUS[s.status] || "Investigating…";
  if (win.status.textContent !== statusText) win.status.textContent = statusText;
  win.status.dataset.status = s.status;
  win.el.setAttribute("aria-busy", ["starting", "queued", "running"].includes(s.status) ? "true" : "false");
  win.title.textContent = s.title || s.key;
  win.el.setAttribute("aria-label", `Investigation: ${s.title || s.key}`);
  win.error.textContent = win.connection || s.error;
  win.error.hidden = !(win.connection || s.error);
  win.retry.hidden = !win.connection;
  win.again.hidden = !["failed", "stopped"].includes(s.status);
  win.previous.hidden = !s.previous_report;
  if (win.renderedReport !== s.report) {
    const scroll = win.body.scrollTop;
    win.report.innerHTML = s.report ? md(s.report) : "";
    for (const a of win.report.querySelectorAll("a")) {
      const href = safeUrl(a.getAttribute("href"));
      if (!href) a.replaceWith(document.createTextNode(a.textContent));
      else { a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; }
    }
    win.renderedReport = s.report;
    win.body.scrollTop = scroll;
  }
  win.report.hidden = !s.report;
  if (win.renderedTrace !== s.trace || win.traceStatus !== s.status) {
    win.trace.replaceChildren(...s.trace.map(t => h("p", { class: "ii-event" }, t.text)));
    if (!s.trace.length) win.trace.appendChild(h("p", { class: "muted small" },
      s.status === "queued" ? "Waiting for an available robot slot. The report will appear here." :
        FINISHED.has(s.status) ? "No activity was recorded." : "The robot is gathering sources and market data. Activity and the report will appear here."));
    win.renderedTrace = s.trace;
    win.traceStatus = s.status;
  }
  storageNotice();
}

function schedule(win, ms, force = false) {
  clearTimeout(win.timer);
  if (!win.closed && (force || !FINISHED.has(win.s.status) || win.s.has_more_trace)) win.timer = setTimeout(() => poll(win), ms);
}

async function poll(win) {
  if (win.closed || win.inflight) return;
  win.inflight = true;
  const s = win.s, requestId = s.request_id;
  const ac = win.abort = new AbortController();
  try {
    const r = s.id ? await api(`${endpoint(s)}/${encodeURIComponent(s.id)}?after=${s.last_event_id}`, { signal: ac.signal }) :
      await api(endpoint(s), { method: "POST", body: { menu: s.menu, key: s.key, request_id: s.request_id }, signal: ac.signal });
    if (win.closed || requestId !== s.request_id) return;
    if (r.id !== undefined && r.id !== null) s.id = String(r.id);
    s.title = text(r.title, 500) || s.title;
    if (Object.hasOwn(STATUS, r.status)) s.status = r.status;
    if (typeof r.report === "string" && (r.report || !s.previous_report)) {
      s.report = r.report;
      if (r.report) s.previous_report = false;
    }
    s.error = text(r.error, 2000);
    if (Array.isArray(r.trace) && r.trace.length) {
      const seen = new Set(s.trace.map(t => t.id));
      s.trace = [...s.trace, ...r.trace.filter(t => !seen.has(t.id)).map(t => ({ id: finite(t.id, 0),
        kind: text(t.kind, 80), text: text(t.text, 1600) }))].slice(-TRACE_MAX);
    }
    s.last_event_id = Math.max(s.last_event_id, finite(r.last_event_id, 0));
    s.has_more_trace = r.has_more === true;
    win.connection = ""; win.failures = 0;
  } catch (e) {
    if (win.closed || requestId !== s.request_id) return;
    win.failures++;
    if (e.status && e.status >= 400 && e.status < 500 && e.status !== 429) {
      s.status = "failed"; s.has_more_trace = false; s.error = String(e.message || "Investigation unavailable"); win.connection = "";
    } else win.connection = String(e.message || "The server could not be reached") + " Your saved report remains available; reconnecting automatically.";
  } finally {
    win.inflight = false;
    if (!win.closed) {
      if (requestId !== s.request_id) { schedule(win, 0); return; }
      draw(win); save();
      schedule(win, win.failures ? Math.min(30000, 3000 * win.failures) : s.has_more_trace ? 100 : document.hidden ? 15000 : 2500);
    }
  }
}
