
import { parseMoney, parseCompact, parseCount } from "./chains.js";

const q = (s, r = document) => r.querySelector(s);
const qa = (s, r = document) => r.querySelectorAll(s);
const esc = s => (window.CSS && CSS.escape ? CSS.escape(String(s)) : String(s).replace(/["\\]/g, "\\$&"));
const ownText = el => {
  let t = "";
  for (const n of el.childNodes) if (!(n.nodeType === 1 && n.classList.contains("tipq"))) t += n.textContent;
  return t.replace(/\s+/g, " ").trim();
};

export function routeBiz() {
  const m = location.hash.match(/^#\/b\/([^/?]+)/);
  return m ? decodeURIComponent(m[1]) : null;
}
const route = () => location.hash.split("?")[0] || "#/";

const READY = /^\d+ (ready|held)\b/;
const readyOf = t => (t.match(/\d+(?= (?:ready|held)\b)/g) || []).reduce((n, x) => n + parseInt(x, 10), 0);
const questions = c => (!c ? 0 : c.dataset.q !== undefined ? parseInt(c.dataset.q, 10) || 0 : parseCount(ownText(c)));
const ids = c => (c && c.dataset.pfIds ? c.dataset.pfIds.split(",").filter(Boolean) : []);
const navTasks = () => q('#mainnav[data-listed] a[data-nav="tasks"]');
export function readyPortfolios() {
  const nt = navTasks();
  return nt ? ids(q(".count", nt)) : null;
}

export function ideas() {
  const box = q("#sidebar .sbideas");
  if (!box) return null;
  return [...qa("a.sbidea[data-idea]", box)].map(a => ({ id: a.dataset.idea, fresh: a.getAttribute("data-fresh") === "1", el: a }));
}

export function read() {
  const W = { route: route(), sb: {}, nav: {}, tabs: {}, cards: {}, tiles: {}, tasks: {}, flags: {}, datatot: null, robots: undefined };
  for (const a of qa('#sidebar a.sbitem[data-k^="b:"]')) {
    const id = a.dataset.k.slice(2);
    const qn = q(".badge.qn", a);
    let pnl = null, fit = "", rows = null, ready = 0;
    for (const c of qa(".sbm .mc", a)) {
      const t = ownText(c);
      if (t.startsWith("P&L")) pnl = parseMoney(t.slice(3));
      else if (t.startsWith("fit ")) fit = t.slice(4).trim();
      else if (/ rows$/.test(t)) rows = parseCompact(t);
      else if (READY.test(t)) ready = readyOf(t);
    }
    const rl = q(".ring .rl", a);
    W.sb[id] = {
      qn: !qn ? 0 : qn.dataset.q !== undefined ? parseInt(qn.dataset.q, 10) || 0 : !qn.classList.contains("bang") ? parseCount(ownText(qn)) : 0,
      pf: ids(qn), pnl, fit, rows, ready,
      work: !!q(".ring.busy, .rspin:not(.data)", a), data: !!q(".rspin.data", a),
      stage: rl ? parseInt(rl.textContent, 10) || null : null,
    };
  }
  const nt = navTasks();
  if (nt) { const c = q(".count", nt); W.nav.tasks = questions(c); W.nav.pf = ids(c); }
  for (const a of qa(".bizmenu a.wf-tab[href]")) {
    W.tabs[a.getAttribute("href")] = questions(q(".count", a));
  }
  for (const card of qa(".bizcard[data-k]")) {
    const c = { pnl: null, fit: "", rows: null };
    for (const cell of qa(".mstrip > div", card)) {
      const l = q(".l", cell), v = q(".v", cell);
      if (!l || !v) continue;
      const lt = ownText(l), vt = ownText(v);
      if (lt === "P&L") c.pnl = vt === "—" ? null : parseMoney(vt);
      else if (lt === "Last fit") c.fit = vt === "—" ? "" : vt;
      else if (lt === "Data") c.rows = vt === "—" ? null : parseCompact(vt);
    }
    W.cards[card.dataset.k] = c;
  }
  for (const t of qa(".dsh-tile[data-tile]")) {
    const v = q(".v", t);
    if (v) W.tiles["dsh:" + t.dataset.tile] = { v: parseMoney(ownText(v)), name: t.dataset.tile };
  }
  for (const t of qa(".ps-tile[data-tile]")) {
    const v = q(".ps-tv", t);
    if (v) W.tiles[`ps:${W.route}:${t.dataset.tile}`] = { v: parseMoney(ownText(v)), name: t.dataset.tile };
  }
  for (const d of qa("details.task[data-tid]")) {
    W.tasks[`${W.route}|${d.dataset.tid}`] = { done: d.classList.contains("done"), list: d.dataset.list || "" };
  }
  const bid = routeBiz();
  if (bid) for (const f of qa(".flagbox .flag")) {
    const which = f.classList.contains("data") ? "data" : f.classList.contains("run") ? "run" : null;
    if (which) W.flags[`${bid}/${which}`] = f.classList.contains("on");
  }
  const dt = q("#datatot:not([hidden]) .dt-v");
  if (dt) W.datatot = parseCompact(ownText(dt));
  if (q("#meters .meter.robots")) W.robots = !!q("#meters .meter.robots .mtr-bar.live");
  return W;
}

export function locate(t) {
  let el = null;
  switch (t.scope) {
    case "sb": {
      const item = t.bid && q(`#sidebar a.sbitem[data-k="b:${esc(t.bid)}"]`);
      if (!item) break;
      const k = t.kind || "";
      el = k.startsWith("question") || k === "portfolio.ready" ? q(".badge.qn", item) || item
        : k.startsWith("money") ? q(".sbm .mc.pos, .sbm .mc.neg", item) || item
        : k.startsWith("portfolio") ? [...qa(".sbm .mc.gold, .sbm .mc.pf", item)].find(c => READY.test(ownText(c))) || item
        : /^(robot|data\.(on|off)|fit|stage)/.test(k) ? q(".ringw, svg.ring, .pausemark", item) || item
        : item;
      break;
    }
    case "nav": { const a = q('#mainnav a[data-nav="tasks"]'); el = a && (q(".count", a) || a); break; }
    case "tab": {
      const a = t.key ? q(`.bizmenu a.wf-tab[href="${esc(t.key)}"]`) : q(`.bizmenu a.wf-tab[href$="/${esc(t.tab || "tasks")}"]`);
      el = a && (q(".count", a) || a);
      break;
    }
    case "card": {
      const card = t.bid && q(`.bizcard[data-k="${esc(t.bid)}"]`);
      if (!card) break;
      el = card;
      if (t.cell) for (const cell of qa(".mstrip > div", card)) { const l = q(".l", cell); if (l && ownText(l) === t.cell) { el = cell; break; } }
      break;
    }
    case "tile": {
      const k = t.key || "";
      el = k.startsWith("dsh:") ? q(`.dsh-tile[data-tile="${esc(k.slice(4))}"]`) : q(`.ps-tile[data-tile="${esc(k.split(":").pop())}"]`);
      break;
    }
    case "task": { const tid = String(t.key || t.tid || "").split("|").pop(); el = tid && q(`details.task[data-tid="${esc(tid)}"]`); break; }
    case "flag": {
      const which = t.key ? t.key.split("/").pop() : t.which;
      el = which ? q(`.flagbox .flag.${which}`) : q(".flagbox");
      break;
    }
    case "datatot": el = q("#datatot:not([hidden])"); break;
    case "meter": el = q("#meters .meter.robots"); break;
    case "bell": el = q("#bell"); break;
    case "console": el = q("#console .ctitle") || null; break;
    default: el = null;
  }
  return visible(el) ? el : null;
}

export function markOf(bid) {
  if (!bid) return null;
  const item = q(`#sidebar a.sbitem[data-k="b:${esc(bid)}"]`);
  const el = item ? q(".ringw, svg.ring, .pausemark", item) || item : q(`.bizcard[data-k="${esc(bid)}"] .bizhead > *`);
  if (visible(el)) return el;
  return routeBiz() === bid ? (visible(q(".bizhead .sd")) ? q(".bizhead .sd") : null) : null;
}

export function visible(el) {
  if (!el || !el.isConnected) return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.top < window.innerHeight && r.left < window.innerWidth;
}

export function center(el) {
  const r = el.getBoundingClientRect();
  return { x: r.left + r.width / 2, y: r.top + r.height / 2, r };
}

export function sig(el) {
  if (!el || !el.isConnected) return "∅";
  return `${el.textContent}|${el.getAttribute("class") || ""}|${el.childElementCount}|${el.querySelectorAll(".rspin, .busy, .on").length}`;
}

const ACTIONABLE = 'button, a, summary, [role="button"], [role="tab"], [role="menuitem"], input, textarea, select, label';
export function describe(target) {
  const t = target && target.closest ? target.closest(ACTIONABLE) : null;
  if (!t) return null;
  if (t.closest("#hcb-fx-ui")) return { fx: true };
  const tag = t.tagName.toLowerCase();
  if (tag === "label") {
    const c = t.control || q("input", t);
    if (c && (c.type === "checkbox" || c.type === "radio")) return null;
  }
  const task = t.closest("details.task[data-tid]");
  return {
    el: t, tag, cls: t.getAttribute("class") || "", role: t.getAttribute("role") || "", type: (t.type || "").toLowerCase(),
    checked: !!t.checked, text: ownText(t).slice(0, 60), disabled: !!t.disabled || t.getAttribute("aria-disabled") === "true",
    task: task ? { tid: task.dataset.tid, list: task.dataset.list || "", done: task.classList.contains("done") } : null,
    inBody: !!task && !t.closest("summary"),
    inModal: !!t.closest("#overlay .modal"), inFoot: !!t.closest(".mfoot"),
    nav: t.closest("#mainnav") ? t.getAttribute("data-nav") || "link" : null,
    flag: tag === "input" ? (t.closest(".flag.data") ? "data" : t.closest(".flag.run") ? "run" : null) : null,
    inSwitch: !!t.closest("label.switch, label.flipsw"),
  };
}

export function bizOf(el) {
  if (!el || !el.closest) return routeBiz();
  const sb = el.closest('[data-k^="b:"]');
  if (sb) return sb.dataset.k.slice(2);
  const card = el.closest(".bizcard[data-k]");
  if (card) return card.dataset.k;
  const task = el.closest("details.task");
  const a = task && q('a[href^="#/b/"]', task);
  if (a) { const m = a.getAttribute("href").match(/^#\/b\/([^/?]+)/); if (m) return decodeURIComponent(m[1]); }
  if (task && !routeBiz()) {
    const said = (q("summary", task) || task).textContent;
    let best = null, len = 0;
    for (const it of qa('#sidebar a.sbitem[data-k^="b:"]')) {
      const nm = (q(".nm", it) || it).textContent.trim();
      if (nm.length > len && said.includes(nm)) { best = it.dataset.k.slice(2); len = nm.length; }
    }
    if (best) return best;
  }
  const href = el.getAttribute && el.getAttribute("href");
  if (href) { const m = href.match(/^#\/b\/([^/?]+)/); if (m) return decodeURIComponent(m[1]); }
  return routeBiz();
}

export function tapStream(onEvent) {
  let bc = null, off = null, dead = false;
  const shared = !!(navigator.locks && typeof BroadcastChannel === "function");
  if (shared) {
    bc = new BroadcastChannel("hcb-stream:" + location.pathname);
    bc.onmessage = ({ data }) => { if (data && data.ev) onEvent(data.ev); };
  } else {
    import(new URL("../js/core.js", import.meta.url).href)
      .then(m => { if (!dead && m.onBus) off = m.onBus("state", ev => { if (ev && !ev.synthetic) onEvent(ev); }); })
      .catch(() => {});
  }
  return () => { dead = true; if (bc) bc.close(); if (off) off(); };
}

const QUIET = ["liveago", "liveuntil", "tipq", "tippop"];
export function watch({ onDirty, onToast, onModal }) {
  const app = q("#app"), toasts = q("#toasts"), overlay = q("#overlay");
  let modalOpen = !!(overlay && overlay.firstElementChild);
  const mo = new MutationObserver(muts => {
    let dirty = false;
    for (const m of muts) {
      const t = m.target;
      if (t === toasts) { for (const n of m.addedNodes) if (n.nodeType === 1) onToast(n, (["success", "error", "warn", "info"].find(c => n.classList.contains(c))) || "info"); continue; }
      if (t === overlay) {
        const open = !!overlay.querySelector(".modal");
        if (open !== modalOpen) { modalOpen = open; onModal(open, overlay.querySelector(".modal")); }
        continue;
      }
      if (dirty) continue;
      if (t.nodeType !== 1) { dirty = true; continue; }
      if (QUIET.some(c => t.classList.contains(c))) continue;
      let quiet = true;
      for (const n of m.addedNodes) if (!(n.nodeType === 1 && QUIET.some(c => n.classList.contains(c))) && n.nodeType !== 3) { quiet = false; break; }
      if (quiet && m.addedNodes.length && !m.removedNodes.length) continue;
      if (t.closest("#console, #bizchat, #bizchat-switch")) continue;
      dirty = true;
    }
    if (dirty) onDirty();
  });
  if (app) mo.observe(app, { childList: true, subtree: true });
  if (toasts) mo.observe(toasts, { childList: true });
  if (overlay) mo.observe(overlay, { childList: true, subtree: true });
  return () => mo.disconnect();
}
