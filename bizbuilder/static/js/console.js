import { $, api, h, clock, esc, ago, int, llmCost, credits, modal, toast, setText, applyTip, liveAgo, onBus, debounce, TOUCH, busy, calm,
  linkQuestions } from "./core.js";

const S = {
  runs: new Map(),
  open: [],
  sel: null,
  events: new Map(),
  last: new Map(),
  unread: new Set(),
  min: false,
  follow: true,
  pickedAt: 0,
  openedAt: new Map(),
  closing: new Map(),
  hotAt: new Map(),
  lastHot: null,
  focusTimer: 0,
  seenLive: new Map(),
  loading: new Map(),
  pickedAt0: new Map(),
  added: 0,
};
const RULES = { tabs_autoclose_minutes: 30, tabs_max_open: 12 };
const ACTIVE = new Set(["queued", "running"]);
const HOT_MS = 5000, GRACE_MS = 20000, SWEEP_MS = 1100, EDGE = 26, EVENTS_CAP = 6000;
const RM = { get matches() { return calm(); } };
const LS = "hcb.console";
const tabEls = new Map();
const coolTimers = new Map();
let root, tabsEl, wrapEl, bodyEl, titleEl, countEl, minBtn, leftBtn, rightBtn, leftN, rightN, histBtn, utcEl, utcTimer = 0, ro = null;

const live = r => !!r && ACTIVE.has(r.status) && r.kind !== "scheduler";
const startOf = r => (r && (r.started_at || r.created_at)) || 0;
const endOf = r => (r && (r.ended_at || r.started_at || r.created_at)) || 0;
const isHot = id => Date.now() - (S.hotAt.get(id) || 0) < HOT_MS;
const GLYPH = { done: "✓", failed: "✕", stopped: "■", interrupted: "↻" };
const WORD = { queued: "queued", running: "running", done: "done", failed: "failed", stopped: "stopped", interrupted: "interrupted" };

function statusWord(r) { return r.kind === "scheduler" ? "scripts" : WORD[r.status] || r.status; }
function statusText(r) {
  if (r.kind === "scheduler") return "output of the business's collectors and monitors";
  return { queued: "waiting to start", running: "working", done: "finished", failed: "failed",
    stopped: "stopped", interrupted: "interrupted (the supervisor resumes it)" }[r.status] || r.status;
}
function dur(s) {
  s = Math.max(0, Math.round(s));
  const p = n => String(n).padStart(2, "0");
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${p(s % 60)}s` : `${Math.floor(s / 3600)}h ${p(Math.floor(s % 3600 / 60))}m`;
}
function cost(r, d = 3) {
  if (/^senior_/.test(r.runtime || "")) return credits(r.cost_usd || 0, d);
  if (r.runtime && r.runtime !== "hyperc") return "on your own account";
  return llmCost(r.cost_usd || 0, d);
}
export const fmtBytes = n => !n ? "—" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB`
  : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MB` : `${(n / 1073741824).toFixed(2)} GB`;

function save() {
  try {
    localStorage.setItem(LS, JSON.stringify({ open: S.open, sel: S.sel, min: S.min, h: root.style.getPropertyValue("--h"),
      opened: Object.fromEntries([...S.openedAt].filter(([id]) => S.open.includes(id))) }));
  } catch {  }
}
function load() {
  try { return JSON.parse(localStorage.getItem(LS) || "{}"); } catch { return {}; }
}

export async function initConsole() {
  root = $("#console");
  const st = load();
  S.min = st.min !== undefined ? !!st.min : window.matchMedia("(max-width: 760px)").matches;
  if (st.h) document.documentElement.style.setProperty("--console-h", st.h);
  for (const [id, t] of Object.entries(st.opened || {})) S.openedAt.set(id, +t || 0);
  titleEl = h("span", { class: "ctitle" }, h("i", { class: "cpulse", "aria-hidden": "true" }), "Thinking", countEl = h("span", { class: "cn" }));
  leftN = h("span", { class: "ccount" });
  rightN = h("span", { class: "ccount" });
  leftBtn = h("button", { class: "cscroll l", "aria-label": "Show the tabs hidden on the left", tip: "Scroll the tabs to the left", onclick: () => scrollTabs(-1) }, h("span", { class: "car", "aria-hidden": "true" }, "‹"), leftN);
  rightBtn = h("button", { class: "cscroll r", "aria-label": "Show the tabs hidden on the right", tip: "Scroll the tabs to the right", onclick: () => scrollTabs(1) }, rightN, h("span", { class: "car", "aria-hidden": "true" }, "›"));
  tabsEl = h("div", { class: "ctabs", role: "tablist", "aria-label": "Thinking processes" });
  wrapEl = h("div", { class: "ctabwrap" }, leftBtn, tabsEl, rightBtn);
  minBtn = h("button", { class: "btn ghost sm cmin", tip: "Collapse or expand the thinking console", onclick: toggleMin }, S.min ? "▴" : "▾");
  histBtn = h("button", { class: "btn ghost sm chist", tip: "Every thinking process, including closed ones — search, filter, and clean up old data", onclick: showHistory }, "History");
  utcEl = h("time", { class: "cutc", tip: "The time now in UTC (24-hour) — menu and schedule times are in UTC" });
  const head = h("div", { class: "chead" }, titleEl, wrapEl,
    h("button", { class: "btn ghost sm cfin", tip: "Close every tab whose robot has finished (and the Scheduler tabs) — they stay in History", onclick: closeFinished }, "Close finished"),
    histBtn, h("span", { class: "cend" }, utcEl, minBtn));
  tickUtc();
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tickUtc(); });
  bodyEl = h("div", { class: "cbody", role: "tabpanel" });
  bodyEl.addEventListener("scroll", () => { S.follow = bodyEl.scrollTop + bodyEl.clientHeight >= bodyEl.scrollHeight - 30; });
  root.append(head, bodyEl);
  root.classList.toggle("min", S.min);
  head.addEventListener("mousedown", startResize);
  tabsEl.addEventListener("scroll", scheduleOverflow, { passive: true });
  tabsEl.addEventListener("wheel", onWheel, { passive: false });
  if (typeof ResizeObserver === "function") (ro = new ResizeObserver(scheduleOverflow)).observe(tabsEl);
  else window.addEventListener("resize", scheduleOverflow);
  onBus("state", ev => { if (ev.text === "cleanup") loadRules(); else if (ev.text === "businesses") refreshSoon(); });
  window.addEventListener("hashchange", () => { renderTabs(); if (S.sel) reveal(S.sel); });
  await Promise.all([refreshRuns(), loadRules()]);
  S.seenLive = new Map([...S.runs].map(([id, r]) => [id, live(r)]));
  S.open = (st.open || []).filter(id => { const r = S.runs.get(id); return r && (!r.closed || live(r) || id === st.sel); });
  const fresh = [...S.runs.values()].filter(r => ACTIVE.has(r.status) && !r.closed && !S.open.includes(r.id));
  for (const r of fresh.sort((a, b) => startOf(a) - startOf(b))) S.open.push(r.id);
  S.sel = S.open.includes(st.sel) ? st.sel : newestLive()?.id || S.open[S.open.length - 1] || null;
  tidy();
  renderTabs();
  if (S.sel) await select(S.sel);
  else renderBody();
  setInterval(tidy, 60000);
}

async function loadRules() {
  try { Object.assign(RULES, await api("cleanup/settings")); } catch {  }
  if (tabsEl) tidy();
}

function startResize(e) {
  if (e.target.closest(".ctab, button")) return;
  const y0 = e.clientY, h0 = root.getBoundingClientRect().height;
  const move = ev => {
    const nh = Math.max(36, Math.min(window.innerHeight - 140, h0 + (y0 - ev.clientY)));
    document.documentElement.style.setProperty("--console-h", nh + "px");
    root.classList.remove("min"); S.min = false; setText(minBtn, "▾");
  };
  const up = () => { document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); root.style.setProperty("--h", getComputedStyle(document.documentElement).getPropertyValue("--console-h")); save(); };
  document.addEventListener("mousemove", move); document.addEventListener("mouseup", up);
}

function tickUtc() {
  clearTimeout(utcTimer);
  const d = new Date(), iso = d.toISOString();
  utcEl.textContent = iso.slice(11, 16);
  utcEl.setAttribute("datetime", iso.slice(0, 16) + "Z");
  utcTimer = setTimeout(tickUtc, 60000 - d.getTime() % 60000 + 50);
}

function toggleMin() {
  S.min = !S.min;
  root.classList.toggle("min", S.min);
  setText(minBtn, S.min ? "▴" : "▾");
  save(); scheduleOverflow();
}

export async function refreshRuns() {
  const rows = await api("runs?include_closed=true&limit=300");
  S.runs = new Map(rows.map(r => [r.id, r]));
}

const refreshSoon = debounce(() => refresh().catch(() => {  }), 250);
async function refresh() {
  await refreshRuns();
  const before = S.seenLive;
  S.seenLive = new Map([...S.runs].map(([id, r]) => [id, live(r)]));
  const now = Date.now();
  for (const [id, t] of S.closing) if (now - t > 15000) S.closing.delete(id);
  const selEnded = !!S.sel && before.get(S.sel) === true && !live(S.runs.get(S.sel));
  let started = false;
  for (const r of [...S.runs.values()].sort((a, b) => startOf(a) - startOf(b))) {
    if (!ACTIVE.has(r.status)) continue;
    if (live(r) && !before.get(r.id)) started = true;
    if (!r.closed && !S.open.includes(r.id) && !S.closing.has(r.id)) openTab(r.id);
  }
  S.open = S.open.filter(id => S.runs.has(id));
  if (S.sel && !S.runs.has(S.sel)) S.sel = S.open[S.open.length - 1] || null;
  const orphans = S.open.filter(id => { const r = S.runs.get(id); return id !== S.sel && r.business_id && !r.business_name && r.closed && !live(r); });
  if (orphans.length) closeTabs(orphans);
  tidy();
  renderTabs();
  if (S.sel) refreshHead(); else renderBody();
  if (selEnded || started) autoFocus();
}

function newestLive(except = null) {
  let best = null;
  for (const id of S.open) {
    const r = S.runs.get(id);
    if (id !== except && live(r) && (!best || startOf(r) > startOf(best))) best = r;
  }
  return best;
}

function autoFocus() {
  clearTimeout(S.focusTimer);
  const cur = S.runs.get(S.sel);
  if (live(cur)) return;
  const next = newestLive(); if (!next) return;
  const wait = S.pickedAt + GRACE_MS - Date.now();
  if (wait > 0) { S.focusTimer = setTimeout(autoFocus, wait + 100); return; }
  if (cur && !S.follow) return;
  select(next.id);
}

const pageBusiness = () => (location.hash.match(/^#\/b\/([^/?]+)/) || [])[1] || null;
function label(r, tab = false) {
  const b = r.business_name ? r.business_name.split(/[—-]/)[0].trim().slice(0, 18) : "";
  return (b && !(tab && r.business_id === pageBusiness()) ? b + " · " : "") + r.title;
}

function makeTab(id) {
  const pick = () => select(id, { pick: true });
  return h("span", { class: "ctab", role: "tab", tabindex: "0", onclick: pick,
      onkeydown: e => { if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); pick(); } } },
    h("span", { class: "ceq", "aria-hidden": "true" }, h("i"), h("i"), h("i")),
    h("span", { class: "cst", "aria-hidden": "true" }),
    h("span", { class: "ud", "aria-hidden": "true" }),
    h("span", { class: "tn" }),
    h("button", { class: "x", "aria-label": "Close tab", tip: "Close this tab — it stays in History, and a working robot keeps working",
      onclick: e => { e.stopPropagation(); closeTab(id); } }, "×"));
}

function paintTab(el, r) {
  const id = r.id, lv = live(r), sched = r.kind === "scheduler", hot = isHot(id);
  el.classList.toggle("working", lv);
  el.classList.toggle("active", lv || sched);
  el.classList.toggle("sched", sched);
  el.classList.toggle("sel", S.sel === id);
  el.classList.toggle("unread", S.unread.has(id));
  el.classList.toggle("hot", hot);
  el.classList.toggle("last", hot && S.lastHot === id);
  el.dataset.status = r.status;
  el.setAttribute("aria-selected", S.sel === id ? "true" : "false");
  el.querySelector(".cst").textContent = lv || sched ? "" : GLYPH[r.status] || "";
  const tn = el.querySelector(".tn"), t = label(r, true);
  if (tn.textContent !== t) tn.textContent = t;
  el.title = `${label(r)} — ${statusText(r)}. Click to watch it.`;
}

function renderTabs() {
  const want = S.open.filter(id => S.runs.has(id));
  for (const [id, el] of tabEls) if (!want.includes(id)) { ro?.unobserve(el); el.remove(); tabEls.delete(id); }
  const none = tabsEl.querySelector(".cnone");
  if (want.length && none) none.remove();
  want.forEach((id, i) => {
    let el = tabEls.get(id);
    if (!el) { tabEls.set(id, el = makeTab(id)); ro?.observe(el); }
    paintTab(el, S.runs.get(id));
    if (tabsEl.children[i] !== el) tabsEl.insertBefore(el, tabsEl.children[i] || null);
  });
  if (!want.length && !none) tabsEl.appendChild(h("span", { class: "cnone tiny muted" }, "No open thinking processes — robots appear here when they start."));
  const n = [...S.runs.values()].filter(live).length;
  titleEl.classList.toggle("working", n > 0);
  countEl.textContent = n ? String(n) : "";
  titleEl.title = n ? `${n} robot${n > 1 ? "s" : ""} working — their thinking streams here live`
    : "The thinking console: every robot run streams its reasoning, commands and the supervisor's decisions here";
  scheduleOverflow();
}

function heat(id) {
  S.hotAt.set(id, Date.now());
  if (S.lastHot !== id) { tabEls.get(S.lastHot)?.classList.remove("last"); S.lastHot = id; }
  const el = tabEls.get(id);
  if (el) { el.classList.add("hot", "last"); sweep(el, id); }
  clearTimeout(coolTimers.get(id));
  coolTimers.set(id, setTimeout(() => {
    coolTimers.delete(id);
    if (!isHot(id)) tabEls.get(id)?.classList.remove("hot", "last");
    scheduleOverflow();
  }, HOT_MS + 50));
  scheduleOverflow();
}

function sweep(el, id) {
  if (RM.matches) return;
  if (el._sweeping) { el._again = true; return; }
  el._sweeping = true; el._again = false;
  el.classList.remove("sweep");
  void el.offsetWidth;
  el.classList.add("sweep");
  setTimeout(() => {
    el._sweeping = false;
    el.classList.remove("sweep");
    if (el._again && S.lastHot === id && isHot(id)) sweep(el, id);
    el._again = false;
  }, SWEEP_MS);
}

let ovRaf = 0;
function scheduleOverflow() {
  if (!ovRaf && tabsEl) ovRaf = requestAnimationFrame(() => { ovRaf = 0; overflow(); });
}
function overflow() {
  const s = tabsEl, sl = s.scrollLeft, w = s.clientWidth, max = s.scrollWidth - w;
  const side = { l: { n: 0, live: false, hot: false }, r: { n: 0, live: false, hot: false } };
  if (max > 1) {
    for (const [id, el] of tabEls) {
      const c = el.offsetLeft + el.offsetWidth / 2;
      const k = c < sl + EDGE ? "l" : c > sl + w - EDGE ? "r" : null;
      if (!k) continue;
      side[k].n++;
      if (live(S.runs.get(id))) side[k].live = true;
      if (isHot(id)) side[k].hot = true;
    }
  }
  wrapEl.classList.toggle("ovl", max > 1 && sl > 1);
  wrapEl.classList.toggle("ovr", max > 1 && sl < max - 1);
  paintSide(leftBtn, leftN, side.l, "left");
  paintSide(rightBtn, rightN, side.r, "right");
}
function paintSide(btn, badge, s, where) {
  const t = s.n ? `+${s.n}` : "";
  if (badge.textContent !== t) badge.textContent = t;
  btn.classList.toggle("working", s.live);
  btn.classList.toggle("hot", s.hot);
  const tip = s.n ? `${s.n} more tab${s.n > 1 ? "s" : ""} on the ${where}${s.live ? " — a robot there is working" : ""}. Click to scroll to ${s.n > 1 ? "them" : "it"}.`
    : `Scroll the tabs to the ${where}`;
  if (btn.dataset.tip !== tip) { btn.setAttribute("title", tip); applyTip(btn, tip); }
}
function scrollTabs(dir) {
  tabsEl.scrollBy({ left: dir * Math.max(120, tabsEl.clientWidth * 0.8), behavior: RM.matches ? "auto" : "smooth" });
}
function onWheel(e) {
  const max = tabsEl.scrollWidth - tabsEl.clientWidth;
  const d = (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) * (e.deltaMode === 1 ? 16 : 1);
  if (max <= 1 || !d || (d < 0 && tabsEl.scrollLeft <= 0) || (d > 0 && tabsEl.scrollLeft >= max - 1)) return;
  tabsEl.scrollLeft += d;
  e.preventDefault();
}
function reveal(id) {
  const el = tabEls.get(id); if (!el) return;
  const s = tabsEl, pad = EDGE + 6, a = el.offsetLeft, b = a + el.offsetWidth;
  let to = null;
  if (a < s.scrollLeft + pad) to = a - pad;
  else if (b > s.scrollLeft + s.clientWidth - pad) to = b - s.clientWidth + pad;
  if (to !== null) s.scrollTo({ left: Math.max(0, to), behavior: RM.matches ? "auto" : "smooth" });
}

function openTab(id) {
  if (S.open.includes(id)) return;
  S.open.push(id);
  S.openedAt.set(id, Date.now());
}

function closeTabs(ids) {
  const set = new Set(ids);
  if (!set.size) return;
  const wasSel = set.has(S.sel), idx = S.open.indexOf(S.sel);
  S.open = S.open.filter(id => !set.has(id));
  for (const id of set) {
    S.unread.delete(id); S.openedAt.delete(id); S.closing.set(id, Date.now());
    S.events.delete(id); S.last.delete(id); S.hotAt.delete(id); S.pickedAt0.delete(id);
    const r = S.runs.get(id);
    if (r && !r.closed) { r.closed = 1; api(`runs/${id}/close`, { body: {} }).catch(() => {}); }
  }
  if (wasSel) S.sel = newestLive()?.id || S.open[Math.min(Math.max(idx, 0), S.open.length - 1)] || null;
  renderTabs(); save();
  if (wasSel) { if (S.sel) select(S.sel); else renderBody(); }
}
function closeTab(id) { closeTabs([id]); }

function closeFinished() {
  const ids = S.open.filter(id => !live(S.runs.get(id)));
  if (!ids.length) { toast("No finished tabs — every open tab is a working robot."); return; }
  closeTabs(ids);
  toast(`Closed ${ids.length} finished tab${ids.length > 1 ? "s" : ""} — they stay in History.`, "success");
}

function tidy() {
  const now = Date.now(), mins = +RULES.tabs_autoclose_minutes || 0, max = Math.max(3, +RULES.tabs_max_open || 12);
  const since = id => Math.max(endOf(S.runs.get(id)) * 1000, S.openedAt.get(id) || 0);
  const finished = id => { const r = S.runs.get(id); return !!r && !live(r) && r.kind !== "scheduler"; };
  const spare = id => id !== S.sel && S.runs.has(id) && !live(S.runs.get(id)) && !isHot(id);
  const close = new Set();
  if (mins > 0) for (const id of S.open) if (finished(id) && spare(id) && now - since(id) > mins * 60000) close.add(id);
  const left = S.open.filter(id => !close.has(id));
  if (left.length > max) {
    const order = left.filter(spare).sort((a, b) => (finished(b) - finished(a)) || since(a) - since(b));
    for (const id of order.slice(0, left.length - max)) close.add(id);
  }
  if (close.size) closeTabs([...close]);
}

export async function openRun(id, focus = true) {
  if (!S.runs.has(id)) await refreshRuns();
  if (!S.runs.has(id)) { toast("That thinking process is no longer available.", "error"); return; }
  openTab(id);
  S.closing.delete(id);
  const r = S.runs.get(id);
  if (r.closed) { r.closed = 0; api(`runs/${id}/reopen`, { body: {} }).catch(() => {}); }
  if (focus) { if (S.min) toggleMin(); await select(id, { pick: true }); } else renderTabs();
  tidy();
  save();
}

async function select(id, { pick = false } = {}) {
  if (pick) S.pickedAt = Date.now();
  S.pickedAt0.set(id, Date.now());
  clearTimeout(S.focusTimer);
  S.sel = id; S.unread.delete(id); S.follow = true;
  renderTabs();
  reveal(id);
  if (!S.events.has(id)) {
    if (!S.loading.has(id)) S.loading.set(id, []);
    renderBody("", true);
    let evs;
    try { evs = await api(`runs/${id}/events?after=0`); }
    catch (e) { S.loading.delete(id); if (S.sel === id) renderBody(String(e.message || e)); return; }
    if (!S.events.has(id)) {
      const top = evs.length ? evs[evs.length - 1].id : 0;
      evs.push(...(S.loading.get(id) || []).filter(e => e.id > top));
      S.events.set(id, evs);
      S.last.set(id, evs.length ? evs[evs.length - 1].id : 0);
      trimEvents();
    }
    S.loading.delete(id);
  }
  if (S.sel !== id) return;
  renderBody(); save();
}

function headLine(r) {
  const lv = live(r), t0 = r.started_at || r.created_at;
  return h("div", { class: "chline tiny muted" },
    h("span", { class: `cbadge ${r.kind === "scheduler" ? "sched" : r.status}` }, statusWord(r)),
    h("span", null, `${r.title} · ${r.kind}${r.role ? "/" + r.role : ""}${r.model ? " · " + r.model : ""} · started `,
      t0 ? liveAgo(t0, { fine: lv }) : "—",
      !lv && r.ended_at && t0 ? ` · ran ${dur(r.ended_at - t0)}` : "",
      r.tokens_in ? ` · ${(r.tokens_in / 1000).toFixed(0)}k billed in / ${(r.tokens_out / 1000).toFixed(1)}k out · ${cost(r)}` : "",
      r.context_label ? ` · ${r.context_label}` : ""),
    lv ? h("button", { class: "btn ghost sm", tip: "Stop this robot run. For the business's main robot you are then asked what it should do next",
      onclick: busy(() => api(`runs/${r.id}/stop`, { body: {} })) }, "Stop") : null);
}

function renderBody(error = "", loading = false) {
  bodyEl.innerHTML = "";
  const r = S.runs.get(S.sel);
  if (!r) { bodyEl.appendChild(h("div", { class: "cempty" }, "Select a thinking process. Every robot run, its reasoning, commands and the supervisor's decisions stream here live.")); return; }
  bodyEl.appendChild(headLine(r));
  if (loading) bodyEl.appendChild(h("div", { class: "ev system" }, "Loading…"));
  if (error) bodyEl.appendChild(h("div", { class: "ev error" }, `Could not load this run's events: ${error}`));
  for (const ev of S.events.get(S.sel) || []) bodyEl.appendChild(renderEvent(ev));
  bodyEl.scrollTop = bodyEl.scrollHeight;
}

function refreshHead() {
  const r = S.runs.get(S.sel), first = bodyEl.firstChild;
  if (r && first && first.classList.contains("chline")) bodyEl.replaceChild(headLine(r), first);
}

function renderEvent(ev) {
  const cls = ev.kind === "output" && ev.data && ev.data.exit_code && ev.data.exit_code !== 0 ? "output err" : ev.kind;
  const el = h("div", { class: `ev ${cls}` }, h("span", { class: "ts" }, clock(ev.ts)));
  let text = ev.text || "";
  if (ev.kind === "output" && text.length > 4000) text = "…" + text.slice(-4000);
  el.appendChild(document.createTextNode(text));
  if (ev.kind !== "output") linkQuestions(el);
  if (ev.data && ev.data.screenshot_id) {
    const img = h("img", { class: "thumb", src: `api/screenshots/${ev.data.screenshot_id}`, alt: "browser screenshot", loading: "lazy", title: "Click to enlarge" });
    img.onclick = () => modal(h("img", { src: img.src, style: { width: "100%" } }), { wide: true });
    el.appendChild(img);
  }
  return el;
}

export function onEvent(ev) {
  if (!ev.run_id || ev.kind === "state") return;
  heat(ev.run_id);
  const known = S.runs.get(ev.run_id);
  if (!known || (ev.kind === "system" && /robot (started|finished)|robot stopped|interrupted/.test(ev.text))) refreshSoon();
  if (!known) return;
  const arr = S.events.get(ev.run_id);
  if (!arr) S.loading.get(ev.run_id)?.push(ev);
  if (arr && ev.id > (S.last.get(ev.run_id) || 0)) {
    arr.push(ev); S.last.set(ev.run_id, ev.id);
    if (arr.length > 4000) arr.splice(0, arr.length - 3000);
    if (++S.added % 200 === 0) trimEvents();
    if (S.sel === ev.run_id) {
      bodyEl.appendChild(renderEvent(ev));
      while (bodyEl.childElementCount > 3001) bodyEl.children[1].remove();
      if (S.follow) bodyEl.scrollTop = bodyEl.scrollHeight;
    }
  }
  if (S.sel !== ev.run_id && S.open.includes(ev.run_id) && !S.unread.has(ev.run_id)) {
    S.unread.add(ev.run_id);
    tabEls.get(ev.run_id)?.classList.add("unread");
  }
}

export function onRunsChanged() { refreshSoon(); }

function trimEvents() {
  for (const id of [...S.events.keys()]) if (!S.open.includes(id) && id !== S.sel) { S.events.delete(id); S.last.delete(id); }
  let total = 0;
  for (const a of S.events.values()) total += a.length;
  if (total <= EVENTS_CAP) return;
  const order = [...S.events.keys()].filter(id => id !== S.sel).sort((a, b) => (S.pickedAt0.get(a) || 0) - (S.pickedAt0.get(b) || 0));
  for (const id of order) {
    if (total <= EVENTS_CAP) break;
    total -= S.events.get(id).length;
    S.events.delete(id); S.last.delete(id);
  }
  const mine = S.events.get(S.sel);
  if (mine && total > EVENTS_CAP) mine.splice(0, total - EVENTS_CAP);
}

const HF = { f: "all" };
let hist = null;

function closeHistory() {
  if (!hist) return;
  hist.box.remove();
  document.removeEventListener("pointerdown", hist.off, true);
  document.removeEventListener("keydown", hist.key);
  hist = null;
}

async function showHistory() {
  if (hist) { closeHistory(); return; }
  try { await refreshRuns(); } catch (e) { toast(e.message, "error"); return; }
  const biz = pageBusiness();
  const st = { f: HF.f === "biz" && !biz ? "all" : HF.f, q: "" };
  const FILTERS = [["all", "All", "Every thinking process, newest first"],
    ["active", "Active", "Robots working now or waiting to start"],
    ["done", "Finished", "Runs that ended: done, failed, stopped or interrupted"],
    ...(biz ? [["biz", "This business", "Only the runs of the business you are looking at"]] : [])];
  const match = (r, f) => f === "active" ? live(r) : f === "done" ? !live(r) && r.kind !== "scheduler" : f === "biz" ? r.business_id === biz : true;
  const hay = r => [label(r), r.kind, r.role, r.status, r.model, r.id, r.stage].join(" ").toLowerCase();
  const search = h("input", { type: "search", class: "hsearch", placeholder: "Search by title, business, status…", "aria-label": "Search thinking processes" });
  const chips = h("div", { class: "hchips" }), list = h("div", { class: "hlist" }), sum = h("span", { class: "tiny muted" });
  const draw = () => {
    const all = [...S.runs.values()];
    chips.innerHTML = "";
    for (const [k, l, tip] of FILTERS) {
      const set = () => { st.f = HF.f = k; draw(); };
      chips.appendChild(h("span", { class: "chip" + (st.f === k ? " on" : ""), role: "button", tabindex: "0", tip, onclick: set,
        onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); set(); } } },
        l, h("span", { class: "hn" }, int(all.filter(r => match(r, k)).length))));
    }
    const q = st.q.trim().toLowerCase();
    const rows = all.filter(r => match(r, st.f) && (!q || hay(r).includes(q)));
    list.innerHTML = "";
    for (const r of rows) list.appendChild(histRow(r));
    if (!rows.length) list.appendChild(h("div", { class: "hempty" }, q ? "Nothing matches your search." : "Nothing here yet."));
    const n = all.filter(live).length;
    sum.textContent = `${int(all.length)} run${all.length === 1 ? "" : "s"}${n ? ` · ${n} working` : ""}`;
  };
  search.addEventListener("input", debounce(() => { st.q = search.value; draw(); }, 120));
  const box = h("div", { class: "chistory", role: "dialog", "aria-label": "Thinking history" },
    h("div", { class: "hhead" }, search, chips),
    list,
    h("div", { class: "hfoot" }, sum,
      h("button", { class: "btn sm", tip: "See what the retention rules would clean now — old tabs, stale carts and positions, old logs and files — and run it after you confirm",
        onclick: () => { closeHistory(); cleanupDialog(); } }, "Clean up old data…")));
  const top = root.getBoundingClientRect().top;
  box.style.bottom = `${Math.max(8, window.innerHeight - top + 6)}px`;
  box.style.maxHeight = `${Math.max(240, top - 64)}px`;
  document.body.appendChild(box);
  draw();
  const off = e => { if (!box.contains(e.target) && !histBtn.contains(e.target)) closeHistory(); };
  const key = e => { if (e.key === "Escape") closeHistory(); };
  hist = { box, off, key };
  document.addEventListener("pointerdown", off, true);
  document.addEventListener("keydown", key);
  if (!TOUCH) search.focus();
}

function histRow(r) {
  const open = S.open.includes(r.id), lv = live(r);
  const t0 = r.started_at || r.created_at;
  const go = () => { closeHistory(); openRun(r.id); };
  return h("div", { class: "hi" + (r.closed && !open ? " closed" : "") + (lv ? " working" : ""), role: "button", tabindex: "0",
      title: `${r.title} — ${statusText(r)}${r.closed && !open ? " (tab closed)" : open ? " (open in a tab)" : ""}. Click to open it.`,
      onclick: go, onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } } },
    h("span", { class: `cbadge ${r.kind === "scheduler" ? "sched" : r.status}` }, statusWord(r)),
    h("span", { class: "hl" }, h("span", { class: "hname" }, label(r)),
      h("span", { class: "hmeta" }, `${r.kind}${r.role ? "/" + r.role : ""}${r.model ? " · " + r.model : ""}`
        + (!lv && r.ended_at && t0 ? ` · ran ${dur(r.ended_at - t0)}` : "") + (open ? " · open" : ""))),
    h("span", { class: "hr" }, h("span", null, r.tokens_in || r.cost_usd ? cost(r, r.cost_usd >= 1 ? 2 : 3) : ""), h("span", null, ago(r.created_at))));
}

const RULE_FIELDS = [
  ["cart_ttl_hours", "Cart validity (hours)", "A trade proposal or cart without its own valid-until expires after this", 1, 720],
  ["stale_position_days", "Stale position after (days)", "An open position this long past settlement, with no update, is marked stale", 1, 90],
  ["tabs_autoclose_minutes", "Close finished tabs after (minutes)", "0 = never. The tab you are looking at always stays", 0, 10080],
  ["tabs_max_open", "Most tabs open at once", "Beyond this the oldest finished tabs close", 3, 50],
  ["escalation_answer_days", "HyperC answers stay in context (days)", "The robots carry each answer of the HyperC team to an escalation this long after it arrived; then it is archived", 1, 365],
  ["escalation_answers_max", "HyperC answers in context at once", "Per business: beyond this the oldest answer is archived", 1, 50],
];
const SHORT = { runs_closed: ["tab closed", "tabs closed"], carts_expired: ["cart expired", "carts expired"],
  positions_stale: ["position marked stale", "positions marked stale"], events: ["old console line", "old console lines"],
  notifications: ["old notification", "old notifications"], logs: ["old log", "old logs"], screenshots: ["screenshot", "screenshots"],
  rollouts: ["conversation file", "conversation files"], browser_profiles: ["orphaned browser profile", "orphaned browser profiles"],
  trash: ["trashed folder", "trashed folders"], usage: ["usage record", "usage records"],
  answers_archived: ["HyperC answer archived", "HyperC answers archived"] };
function summary(r) {
  const parts = Object.entries(r.counts || {}).filter(([, n]) => n)
    .map(([k, n]) => `${int(n)} ${(SHORT[k] || [k.replace(/_/g, " "), k.replace(/_/g, " ")])[n === 1 ? 0 : 1]}`);
  return parts.length ? parts.join(", ") + (r.total_bytes ? ` — ${fmtBytes(r.total_bytes)} freed` : "") : "nothing to clean up";
}

async function cleanupDialog() {
  let p, rules;
  try { [p, rules] = await Promise.all([api("cleanup/preview"), api("cleanup/settings")]); }
  catch (e) { toast(e.message, "error"); return; }
  const n = p.items.reduce((a, i) => a + (i.count || 0), 0);
  const inputs = {};
  let running = false, close = () => {};
  const saveRules = async () => {
    const body = {};
    for (const [k] of RULE_FIELDS) body[k] = Number(inputs[k].value);
    try { await api("cleanup/settings", { body }); } catch (e) { toast(e.message, "error"); return; }
    Object.assign(RULES, body);
    toast("Rules saved", "success");
    close(); cleanupDialog();
  };
  const go = h("button", { class: "btn primary", disabled: !n || null,
    tip: n ? "Do it now: close, mark and delete what the table lists" : "Nothing to clean up right now",
    onclick: async () => {
      if (running) return;
      running = true; go.disabled = true; setText(go, "Cleaning up…");
      try {
        const r = await api("cleanup/run", { body: {} });
        close();
        toast(`Cleaned up: ${summary(r)}.`, "success", 8000);
        if (r.stuck_words) toast(r.stuck_words, "warn", 10000);
        refreshSoon();
      } catch (e) { toast(e.message, "error"); running = false; go.disabled = false; setText(go, "Clean up now"); }
    } }, "Clean up now");
  close = modal(h("div", { class: "ccleanup" },
    h("h2", null, "Clean up old data"),
    h("p", { class: "dim small" }, p.note || "Applies the retention rules now instead of waiting for the daily pass."),
    p.maintenance ? h("p", { class: "small" }, p.maintenance.line, " ", h("a", { href: p.maintenance.url, onclick: () => close() }, p.maintenance.label)) : null,
    h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("tr", null, h("th", null, "What"), h("th", { class: "num" }, "How many"), h("th", { class: "num" }, "Space")),
      p.items.map(i => h("tr", { class: i.count ? "" : "zero" }, h("td", null, i.label), h("td", { class: "num" }, int(i.count)),
        h("td", { class: "num" }, i.count && i.bytes ? fmtBytes(i.bytes) : "—"))))),
    h("p", { class: "small", style: { marginTop: ".6rem" } }, n ? `${int(n)} item${n === 1 ? "" : "s"}${p.total_bytes ? ` · ${fmtBytes(p.total_bytes)} of disk space freed` : ""}.`
      : "Nothing to clean up — everything is within the rules."),
    h("details", { class: "crules" },
      h("summary", { tip: "Change how long carts stay valid, when a position counts as stale, and how the console tidies its tabs" }, "Change the rules"),
      h("div", { class: "grid g2" }, RULE_FIELDS.map(([k, l, hint, min, max]) => h("div", { class: "field" }, h("label", null, l),
        inputs[k] = h("input", { type: "number", min, max, step: "1", value: rules[k] }), h("div", { class: "hint" }, hint)))),
      h("button", { class: "btn sm", tip: "Save these rules; the list above is worked out again with them", onclick: saveRules }, "Save rules")),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: "Close this without cleaning anything", onclick: () => close() }, "Cancel"), go)));
}

export function consoleState() { return S; }
export { esc };
