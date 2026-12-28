import { h, svg, api, busy, safeUrl, stale, isNum, popover, closePopover, setText, debounce, sw, when } from "./core.js";
import { sheet } from "./sheet.js";
const CSS_V = "1";
import { plot, fmtNum, csvText, saveFile } from "./plot.js";
import { profitabilityCharts } from "./profit_charts.js";
import { xBands, binBand, chip as unsettledChip, hatchClass } from "./unsettled.js";
import { lineItemsTable } from "./lineitems.js";
import * as PL from "./plot.js";

export function stylesheet() {
  if (typeof document === "undefined") return;
  if (!document.querySelector('link[href$="css/analyst-views.css"]')) {
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/analyst-views.css" }));
  }
  sheet("analyst-views", CSS_V);
}

const enc = encodeURIComponent;
const put = (el, ...kids) => { el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false && k !== "")); return el; };
const base = ctx => `businesses/${enc(ctx.bid)}/analyst`;
const dead = ctx => stale(ctx.nav) || !ctx.life.alive() || (typeof ctx.alive === "function" && !ctx.alive());
const truthy = v => v === true || v === 1 || v === "1" || v === "true";
const listOf = v => Array.isArray(v) ? v.filter(x => x !== null && x !== undefined && x !== "").map(String)
  : typeof v === "string" && v.trim() ? v.split(",").map(s => s.trim()).filter(Boolean) : [];
const query = pairs => pairs.filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) => `${enc(k)}=${enc(v)}`).join("&");
const withQ = (path, ...parts) => {
  const s = String(path), at = s.indexOf("?"), q = new URLSearchParams(at < 0 ? "" : s.slice(at + 1));
  for (const part of parts) if (part) for (const [k, v] of new URLSearchParams(part)) { if (k === "f") q.append(k, v); else q.set(k, v); }
  const qs = q.toString();
  return qs ? `${at < 0 ? s : s.slice(0, at)}?${qs}` : (at < 0 ? s : s.slice(0, at));
};
const fq = filters => filters.map(f => `f=${enc(f.map(x => x ?? "").join(":"))}`).join("&");
const fill = (s, o) => String(s ?? "").replace(/\{(\w+)\}/g, (m, k) => (o[k] !== undefined && o[k] !== null ? String(o[k]) : m));
const BLANK = "blank";
const PICK = "Click to see these rows";
const ROWS_TIP = "Open the matching rows in the Rows view";

const fmtId = PL.fmtId || (v => v === null || v === undefined || v === "" ? "—" : typeof v === "number" && !isFinite(v) ? (v !== v ? "—" : v > 0 ? "∞" : "−∞") : String(v));
const fmtCount = PL.fmtCount || (v => isNum(v) ? (Number.isInteger(v) && Math.abs(v) < 1e15 ? v.toLocaleString("en-US") : fmtNum(v, true)) : "—");
const nf = v => isNum(v) ? fmtNum(v, true) : "—";
const cnt = v => isNum(v) ? fmtCount(v) : "—";
const int = cnt;
const pct = v => !isNum(v) ? "—" : v !== 0 && Math.abs(v) < 0.1 ? `${(v * 100).toFixed(1)}%` : `${Math.round(v * 100)}%`;
const rr = v => { if (!isNum(v)) return "—"; if (Math.abs(v) >= 1000) return fmtNum(v, true);
  const s = v.toFixed(Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : 2); return /^-0(\.0+)?$/.test(s) ? s.slice(1) : s; };
const INF = /^([+-]?)inf(inity)?$/i;
const raw = (v, num = false) => v === null || v === undefined || v === "" ? null
  : typeof v === "number" ? (Number.isInteger(v) ? fmtId(v) : fmtNum(v, true))
  : num && typeof v === "string" && INF.test(v.trim()) ? (INF.exec(v.trim())[1] === "-" ? "−∞" : "∞") : String(v);
const signCls = v => isNum(v) ? (v < 0 ? "neg" : v > 0 ? "pos" : null) : null;
const fval = (v, time) => time ? new Date(v * 1000).toISOString() : String(v);

const classMap = (ctx, w) => new Map((typeof ctx.classes === "function" ? ctx.classes(w || {}) : []).map(c => [c.id, c]));
const SER = { price: "--gold", cost: "--blue", profit: "--green", neg: "--red", count: "--ink2", deals: "--ink2", rows: "--ink2",
  chosen: "--violet", taken: "--violet", labelled: "--cyan", mean: "--gold", median: "--ink", band: "--blue", fit: "--ink", ...(PL.SERIES || {}) };
const MEDIAN_DASH = [4, 3], COUNT_BARS = 0.35;
const colColor = name => PL.seriesColor ? PL.seriesColor(name)
  : /(^|_)price$/i.test(name || "") ? SER.price : /(^|_)cost$/i.test(name || "") ? SER.cost : /(^|_)profit$/i.test(name || "") ? SER.profit : null;
const POS = SER.pos || "--blue";
const CHOSEN_DASH = [4, 3];
const QUAL_HERE = ["#F0A0C0", "#C8D46A", "#C9A27A", "#E7E9EE", "#4FA39A", "#E2D27A", "#D58BC8"];
const QUAL = Array.isArray(PL.QUAL) && PL.QUAL.length && !PL.QUAL.some(c => /^#(8FB6EA|77D2D8)$/i.test(String(c))) ? PL.QUAL : QUAL_HERE;
const qualAt = k => QUAL[k % QUAL.length];
const colorOf = (label, k, cm = null) => (label !== null && label !== undefined && cm && cm.has(label) && cm.get(label).var)
  || (label === null ? "--lb-none" : qualAt(k));
const CLASS_COLS = new Set(["class", "label_source"]);
const paint = c => !c ? "var(--ink3)" : String(c).startsWith("--") ? `var(${c})` : String(c);
const CLASS_SPLIT = { hist: "by", scatter: "color" };
const CLASS_OPT = "Outcome class";
const clsLabel = (cm, id) => { const c = cm.get(id) || { label: id ?? BLANK, var: id === null ? "--lb-none" : "--ink3" };
  return h("span", { class: "anv-cls", title: c.tip || null }, h("i", { style: { background: `var(${c.var || "--ink3"})` } }), c.label); };

const errText = e => String((e && (e.message || e.detail)) || e || "Something went wrong");
const errBanner = e => h("div", { class: "banner error anv-err", role: "alert" }, errText(e));

function working(d) {
  return h("div", { class: "anv-work small muted", role: "status", "data-t0": String(Date.now()) },
    h("span", { class: "anv-msg" }, (d && d.message) || "Working…"), " ", h("span", { class: "anv-secs", "aria-hidden": "true" }));
}
function showWork(slot, d) {
  const cur = slot.querySelector(":scope > .anv-work");
  if (slot.querySelector(":scope > .an-waitline")) { if (cur) cur.remove(); return; }
  if (cur) { const m = cur.querySelector(".anv-msg"), t = (d && d.message) || "Working…"; if (m.textContent !== t) m.textContent = t; return; }
  put(slot, working(d));
}
function prep(box, ctx) {
  stylesheet();
  box.classList.add("anv-view");
  ticker(box, ctx);
}
const TICKING = new WeakSet();
let SEQ = 0;
function ticker(box, ctx) {
  if (TICKING.has(box)) return;
  TICKING.add(box);
  ctx.life.every(1000, () => {
    for (const el of box.querySelectorAll(".anv-work[data-t0]")) {
      const s = Math.max(0, Math.round((Date.now() - +el.dataset.t0) / 1000));
      const t = el.querySelector(".anv-secs");
      const x = s >= 1 ? `${s} s` : "";
      if (t && t.textContent !== x) t.textContent = x;
    }
  });
}

function job(ctx, slot, path, onReady, { onState = null, onError = null, line = null } = {}) {
  const where = line || slot;
  return ctx.poll(path, {
    line: where || undefined,
    onState: d => { if (dead(ctx)) return; if (onState) onState(d); if (where) showWork(where, d); },
    onReady: d => { if (!dead(ctx)) onReady(d); },
    onError: e => { if (dead(ctx)) return; if (onError) onError(e); else if (slot) put(slot, errBanner(e)); },
  });
}

function plotSet(ctx) {
  const all = new Set();
  const S = {
    add(root, cfg) { const p = plot(root, cfg); all.add(p); return p; },
    clear() { for (const p of all) p.destroy(); all.clear(); },
  };
  ctx.life.on(() => S.clear());
  return S;
}

function refiner(ctx) {
  let cur = null, seq = 0;
  const stop = () => { if (cur) cur.stop(); cur = null; };
  ctx.life.on(stop);
  return (path, apply) => {
    stop();
    const my = ++seq;
    if (!path) { apply(null); return; }
    cur = ctx.poll(path, { onReady: d => { if (my === seq && !dead(ctx)) apply(d); }, onError: () => {} });
  };
}

const scopeF = ctx => (Array.isArray(ctx.state.f) ? ctx.state.f : []).filter(f => Array.isArray(f) && f.length >= 2);
const drill = (ctx, filters, table) => {
  const scope = ctx.state.table || "menus", t = table || scope;
  ctx.openRows([...(t === scope ? scopeF(ctx) : []), ...filters], t);
};

const cssq = s => (typeof CSS !== "undefined" && CSS.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, "\\$&"));
function focusKey(ctx, root) {
  if (ctx && typeof ctx.focusKey === "function") return ctx.focusKey(root);
  const a = typeof document !== "undefined" ? document.activeElement : null;
  const k = a && root && root.contains(a) ? a.closest("[data-fk]") : null;
  return k && root.contains(k) ? k.dataset.fk : null;
}
function restoreFocus(ctx, root, fk, fallback = null) {
  if (ctx && typeof ctx.restoreFocus === "function") return !!ctx.restoreFocus(root, fk, fallback);
  const ok = el => el && el.isConnected && !el.disabled && el.getAttribute("aria-disabled") !== "true" ? el : null;
  let el = fk ? ok(root.querySelector(`[data-fk="${cssq(fk)}"]`)) : null;
  if (!el && fallback) {
    if (fallback instanceof Element) el = ok(fallback);
    else if (typeof fallback === "string") el = ok(root.querySelector(fallback));
    else if (Array.isArray(fallback)) for (const k of fallback) { el = ok(root.querySelector(`[data-fk="${cssq(k)}"]`)); if (el) break; }
  }
  if (!el) return false;
  el.focus({ preventScroll: true });
  return true;
}
function keepFocus(ctx, root, redraw, fallback = null) {
  const fk = focusKey(ctx, root), r = redraw();
  if (fk) restoreFocus(ctx, root, fk, fallback);
  return r;
}
const lost = el => { const a = typeof document !== "undefined" ? document.activeElement : null; return !a || a === document.body || !a.isConnected || (el && (a === el || el.contains(a))); };
const focusable = el => { el.setAttribute("tabindex", "-1"); return el; };

function chip(label, on, tip, onclick, fk = null) {
  return h("span", { class: "chip" + (on ? " on" : ""), role: "button", tabindex: "0", "aria-pressed": on ? "true" : "false", tip, onclick,
    "data-fk": fk, onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onclick(); } } }, label);
}
function seg(items, value, onChange, label, fkp = "seg") {
  const el = h("div", { class: "hx-seg anv-seg", role: "group", "aria-label": label || null });
  for (const [v, l, tip] of items) {
    const on = String(v) === String(value);
    el.appendChild(h("button", { type: "button", class: on ? "on" : null, "aria-pressed": on ? "true" : "false", tip, "data-fk": `${fkp}-${v}`,
      onclick: () => { if (!on) onChange(v); } }, l));
  }
  return el;
}

function tbl(cols, rows, { sort = null, cls = "", rowCls = null } = {}) {
  const head = h("tr", null, cols.map(c => {
    if (!sort || !c.sort) return h("th", { class: c.num ? "num" : null, title: c.tip || null }, c.label);
    const active = sort.key === c.sort;
    return h("th", { class: c.num ? "num" : null, "aria-sort": active ? (sort.desc ? "descending" : "ascending") : "none" },
      h("button", { type: "button", class: "anv-sort" + (active ? " on" : ""), tip: c.tip ? `${c.tip} — sort by it` : `Sort by ${c.label}`,
        "data-fk": `${sort.fk || "sort"}-${c.sort}`, onclick: () => sort.set(c.sort) }, c.label, active ? (sort.desc ? " ↓" : " ↑") : ""));
  }));
  const body = rows.map((r, i) => h("tr", { class: (rowCls && rowCls(r)) || null }, cols.map(c => {
    const v = c.get(r, i);
    return h("td", { class: [c.num ? "num" : "", c.cls || ""].join(" ").trim() || null },
      v === null || v === undefined || v === "" ? h("span", { class: "muted" }, "—") : v);
  })));
  return h("div", { class: `tablewrap ${cls}`.trim() }, h("table", { class: "t" }, h("thead", null, head), h("tbody", null, body)));
}
function rowsTbl(part, cls = "") {
  const cols = part.columns || [], kinds = part.kinds || [];
  return tbl(cols.map((c, j) => ({ label: c, num: kinds[j] === "num" || kinds[j] === "bool", get: r => cellNode(r[j], kinds[j] === "num") })), part.rows || [], { cls });
}
function cellNode(v, num = false) {
  const t = raw(v, num);
  if (t === null) return null;
  const u = typeof v === "string" ? safeUrl(v) : null;
  return u ? h("a", { href: u, target: "_blank", rel: "noopener noreferrer", class: "anv-link", tip: "Open this address in a new tab", "data-fk": `link-${u}` }, t) : t;
}
function cellBar(v, scale = 1, { text = null, warn = null, cls = "" } = {}) {
  if (!isNum(v)) return null;
  const w = Math.max(0, Math.min(1, Math.abs(v) / (scale || 1)));
  return h("span", { class: "anv-cbar" }, h("span", { class: `anv-bar ${cls} ${warn !== null && Math.abs(v) >= warn ? "warn" : ""} ${v < 0 ? "neg" : ""}`.trim() },
    h("i", { style: { width: `${(w * 100).toFixed(1)}%` } })), h("span", { class: "anv-bv" }, text ?? nf(v)));
}
function pager(off, lim, n, go) {
  if (n <= lim) return null;
  return h("div", { class: "row anv-pager" },
    h("button", { type: "button", class: "btn sm", disabled: off <= 0, tip: "The previous page", "data-fk": "prev", onclick: () => go(Math.max(0, off - lim)) }, "‹ Prev"),
    h("span", { class: "small muted" }, `${int(off + 1)}–${int(Math.min(off + lim, n))} of ${int(n)}`),
    h("button", { type: "button", class: "btn sm", disabled: off + lim >= n, tip: "The next page", "data-fk": "next", onclick: () => go(off + lim) }, "Next ›"));
}
const copyApiBtn = (ctx, d, w = (d && d.words) || {}) => d && d.curl ? h("button", { type: "button", class: "btn sm", "data-fk": "copyapi",
  tip: w.copy_api_tip || "Copy the call that reproduces this answer",
  onclick: busy(async e => {
    const b = e && e.currentTarget;
    await ctx.copyApi(d, b);
    if (b) setTimeout(() => { if (b.isConnected && !b.disabled && lost()) b.focus({ preventScroll: true }); }, 0);
  }) }, w.copy_api || "Copy API call") : null;
const csvBtn = (name, rows, label = "Download result (CSV)", tip = "This result as a CSV file", fk = "csv") => h("button", { type: "button", class: "btn sm", tip,
  "data-fk": fk, onclick: () => saveFile(name, csvText(rows())) }, label);
const refocus = ctx => { if (ctx && typeof ctx.refocus === "function") ctx.refocus(); };
const stem = (...parts) => parts.filter(Boolean).join("-").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80) || "analyst";
const scopeLine = w => h("div", { class: "small dim anv-scope" }, (w.filters && w.filters.length ? w.filters : [w.filters_none || ""]).join(" · "));
const filterWords = (ctx, w) => {
  if (w.filters && w.filters.length) return w.filters.join(" · ");
  const ops = ((((ctx.overview || {}).words || {}).filter_bar) || {}).ops || {};
  return scopeF(ctx).map(([c, op, v]) => `${c} ${ops[op] || op} ${v ?? ""}`.trim()).join(" · ");
};
const sumLine = pairs => h("div", { class: "anv-sum" }, pairs.filter(p => p && p[1] !== null && p[1] !== undefined && p[1] !== "—")
  .map(([l, v, tip]) => h("span", { title: tip || null }, h("span", { class: "muted" }, l), " ", h("b", null, v))));
const loading = () => working(null);
function emptyEl(ctx, title, text, cls = "") {
  if (typeof ctx.empty === "function") {
    const el = ctx.empty(title || null, text || null);
    if (el) { if (cls) el.classList.add(...cls.split(" ")); return el; }
  }
  return h("div", { class: `card ${cls}`.trim() }, title ? h("h3", null, title) : null, text ? h("p", { class: "muted anv-empty" }, text) : null);
}
function missingCard(ctx, name) {
  const o = ctx.overview || {}, t = (o.tables || []).find(x => x.name === name);
  if (!t || t.present) return null;
  const e = !(o.tables || []).some(x => x.present) && o.empty ? o.empty : null;
  return emptyEl(ctx, e ? e.title : t.label, e ? e.text : t.text || t.tip || "", "anv-missing");
}
function noTables(ctx) {
  const o = ctx.overview || {};
  return o.empty && Array.isArray(o.tables) && o.tables.length && !o.tables.some(x => x.present) ? emptyEl(ctx, o.empty.title, o.empty.text, "anv-missing") : null;
}
const staleNote = d => d && d.stale && d.stale_words ? h("div", { class: "small gold anv-stale" }, d.stale_words) : null;
const bias = (ctx, text, cls = "tiny muted anv-bias") => text ? h("p", { class: cls }, typeof ctx.code === "function" ? ctx.code(text) : text) : null;
function biasNote(ctx, text, n = null, of = null, unit = "deals") {
  if (!text && !(isNum(n) && isNum(of))) return null;
  if (typeof ctx.biasNote === "function") {
    const el = ctx.biasNote({ text, n: isNum(n) ? n : null, of: isNum(of) ? of : null, unit });
    if (el) { el.classList.add("anv-bias"); return el; }
  }
  const head = isNum(n) && isNum(of) ? `${cnt(n)} of ${cnt(of)} ${unit} carry an outcome` : null;
  return h("p", { class: "tiny muted anv-bias" }, head, head && text ? " — " : null, text ? (typeof ctx.code === "function" ? ctx.code(text) : text) : null);
}
function outcomeNote(ctx, d, w, own = null) {
  const text = w.bias || w.biased || null, L = d && d.labelled;
  if (L && isNum(L.n) && isNum(L.of)) {
    if (w.labelled_text) return biasNote(ctx, text ? `${w.labelled_text} — ${text}` : w.labelled_text);
    return biasNote(ctx, text, L.n, L.of, (own && own[2]) || "rows");
  }
  return text || own ? biasNote(ctx, text, ...(own || [])) : null;
}
const total = (list, f) => { let t = 0, any = false; for (const x of list || []) { const v = f(x); if (isNum(v)) { t += v; any = true; } } return any ? t : null; };
const profDeals = m => !!(m && m.deals && typeof m.deals === "object");
const dealSum = d => Object.values(d || {}).reduce((t, v) => t + (isNum(v) ? v : 0), 0);
function lagOf(ctx, list = null) {
  const k = (((ctx.overview || {}).kpis) || []).find(x => x && x.id === "lag");
  if (k && isNum(k.n)) return k.n;
  if (k && k.value !== undefined && k.value !== null) { const v = +String(k.value).replace(/[^\d.]/g, ""); if (String(k.value).match(/\d/) && isFinite(v)) return v; }
  if (!Array.isArray(list) || !list.length || !list.every(m => isNum(m.labelled))) return null;
  let n = 0;
  for (const m of [...list].sort((a, b) => b.T - a.T)) { if (m.labelled > 0) break; n++; }
  return n;
}
function lagNote(ctx, w, list = null) {
  if ("lag_menus" in w || w.lag === null) return w.lag ? bias(ctx, w.lag) : null;
  const text = w.lag, n = lagOf(ctx, list);
  if (!text || !isNum(n) || n <= 0) return null;
  const t = String(text).replace(/^The newest menus have\b/, n === 1 ? "The newest menu has" : `The newest ${cnt(n)} menus have`);
  return bias(ctx, t === text ? `${cnt(n)} · ${text}` : t);
}
function bandsOf(block, list) {
  const B = xBands(block);
  if (!B.length || !Array.isArray(list)) return B;
  let settled = -Infinity, late = Infinity;
  for (const m of list) {
    if (!m || !isNum(m.T)) continue;
    if (m.unsettled) late = Math.min(late, m.T);
    else if (m.T < 0) settled = Math.max(settled, m.T);
  }
  if (!isFinite(late)) return [];
  return isFinite(settled) && settled < late ? [{ ...B[0], x0: Math.max(B[0].x0, (settled + late) / 2) }] : B;
}
function seriesBandsOf(d, ser) {
  const M = (Array.isArray(d.outcome_series_unsettled) ? d.outcome_series_unsettled : []).filter(m => m && isNum(m.i));
  const T = (ser && Array.isArray(ser.t)) ? ser.t : [];
  if (!M.length || !T.length) return [];
  const late = new Set(M.map(m => m.i));
  if (ser.exact) return bandsOf(d.unsettled, T.map((t, i) => ({ T: t, unsettled: late.has(i) })));
  const B = xBands(d.unsettled);
  if (!B.length) return [];
  const w = T.length > 1 ? T[1] - T[0] : 1, first = M.reduce((a, m) => (m.i < a.i ? m : a), M[0]);
  const last = Math.max(...M.map(m => m.i));
  if (!isNum(T[first.i]) || !isNum(T[last]) || !(w > 0)) return [];
  return [{ ...B[0], x0: first.partial ? T[first.i] : T[first.i] - w / 2, x1: Math.max(B[0].x1, T[last] + w / 2) }];
}
function chartCard(plots, title, tip, cfg, ...under) {
  const root = h("div", { class: "anv-plot" });
  const card = h("div", { class: "card anv-chart" }, h("h4", { title: tip || null }, title), root, ...under);
  return { card, p: plots.add(root, cfg) };
}
const fwLabel = (ctx, key, fb) => { const c = (((ctx.features || {}).words || {}).columns || {})[key]; return Array.isArray(c) ? c[0] : c && c.label ? c.label : fb; };
const tAxis = ctx => { const u = ((ctx.overview || {}).business || {}).t_unit; return u ? `T (${u})` : "T"; };
const PER = { deal: "per deal", row: "per row" };
const perOf = (ctx, w) => typeof ctx.per === "function" ? ctx.per(w || {}) : { ...PER, tip: (w || {}).per_tip || null };
const perWord = (ctx, w, id) => perOf(ctx, w)[id] || PER[id] || id;
const perUsed = (d, w) => d.per || (typeof w.per === "string" ? (w.per === PER.row ? "row" : "deal") : null);
const classTitle = (w, fb) => w.classes_title || (typeof w.classes === "string" ? w.classes : fb);
const viewLabel = (ctx, id, fb) => { const v = ((((ctx.overview || {}).words || {}).views) || []).find(x => x.id === id); return v ? v.label : fb; };

const KINDS = { num: ["num", "bool"], text: ["text", "bool", "other"], time: ["time"], any: ["num", "bool", "time", "text", "other"],
  numtime: ["num", "bool", "time"] };
const NUMTIME = { hist: ["x"], scatter: ["x", "y"], series: ["x"] };
const ofFor = (tool, p) => p.of === "num" && (NUMTIME[tool] || []).includes(p.name) ? "numtime" : p.of || "any";
async function featuresOf(ctx, table) {
  const f = ctx.features;
  if (f && f.table === table && Array.isArray(f.columns)) return f;
  if (typeof ctx.loadFeatures === "function") {
    const d = await ctx.loadFeatures(table);
    if (d && d.table === table && Array.isArray(d.columns)) return d;
  }
  return await api(`${base(ctx)}/features?table=${enc(table)}&wait=0`);
}
async function toolsOf(ctx) {
  const o = ctx.overview || {};
  if (Array.isArray(o.tools) && o.tools.length) return { tools: o.tools, words: { title: viewLabel(ctx, "tools", "Tools") } };
  return await api(`${base(ctx)}/tools`);
}
const colsOf = (F, of) => (F.columns || []).filter(c => (KINDS[of] || KINDS.any).includes(c.kind));
function colOptions(cols) {
  const groups = new Map();
  for (const c of cols) {
    const k = c.role_label || c.role || "";
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(h("option", { value: c.name }, c.name));
  }
  if (groups.size <= 1) return [...groups.values()].flat();
  return [...groups].map(([k, opts]) => h("optgroup", { label: k }, opts));
}

function colsPicker(id, cols, chosen, most, onChange, tip, none = null) {
  let sel = [...chosen];
  const label = () => sel.length ? sel.join(", ") : none || "Default columns";
  const text = h("span", { class: "anv-colbtn-t" }, label());
  const btn = h("button", { type: "button", id, class: "btn sm anv-colbtn", tip, "aria-haspopup": "dialog", "data-fk": `cols-${id}`, onclick: () => open() },
    text, h("span", { class: "anv-caret", "aria-hidden": "true" }, "▾"));
  const relabel = () => { setText(text, label()); btn.classList.toggle("dflt", !sel.length); };
  btn.classList.toggle("dflt", !sel.length);
  function open() {
    let q = "";
    const list = h("div", { class: "anv-poplist" });
    const draw = () => put(list, cols.filter(c => !q || c.name.toLowerCase().includes(q)).map(c => {
      const on = sel.includes(c.name), full = most > 0 && sel.length >= most && !on;
      return h("label", { class: "anv-check" + (full ? " off" : "") }, h("input", { type: "checkbox", checked: on, disabled: full,
        onchange: e => { sel = e.target.checked ? [...sel, c.name] : sel.filter(x => x !== c.name); relabel(); onChange([...sel]); keepFocus(null, list, draw); } }),
      h("span", { class: "mono" }, c.name), c.role_label ? h("span", { class: "tiny muted" }, c.role_label) : null);
    }));
    const search = h("input", { type: "search", placeholder: "Search a column…", "aria-label": "Search a column", tip: "Show only the columns whose name holds it",
      oninput: e => { q = e.target.value.trim().toLowerCase(); draw(); } });
    const clear = h("button", { type: "button", class: "btn sm ghost", tip: "Choose none (the tool's default)", onclick: () => { sel = []; relabel(); onChange([]); draw(); } }, "Clear");
    const done = h("button", { type: "button", class: "btn sm", tip: "Close this list", onclick: () => { closePopover(); if (btn.isConnected) btn.focus({ preventScroll: true }); } }, "Done");
    const trap = e => {
      if (e.key === "Escape") { e.preventDefault(); closePopover("escape"); return; }
      if (e.key !== "Tab") return;
      const f = [...e.currentTarget.querySelectorAll("input:not([disabled]), button:not([disabled])")];
      if (!f.length) return;
      const i = f.indexOf(document.activeElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
    };
    popover(btn, h("div", { class: "anv-pop", onkeydown: trap }, search, list, h("div", { class: "row spread anv-popfoot" },
      most > 0 ? h("span", { class: "tiny muted" }, `${most} at most`) : h("span"), h("span", { class: "row" }, clear, done))),
    { cls: "anv-popover", onClose: why => { if (why !== "outside" && btn.isConnected) btn.focus({ preventScroll: true }); } });
    draw();
    search.focus();
  }
  return btn;
}

function normParams(t, rawP, names, table) {
  const p = {};
  for (const d of t.params || []) {
    let v = rawP ? rawP[d.name] : undefined;
    if (v === undefined || v === null || v === "") v = d.default;
    if (v === undefined || v === null || v === "") continue;
    if (d.kind === "bool") v = truthy(v);
    else if (d.kind === "number") { v = +v; if (!isFinite(v)) continue; }
    else if (d.kind === "columns") { v = listOf(v).filter(c => names.has(c)); if (!v.length) continue; }
    else {
      v = String(v);
      if (d.kind === "column" && !names.has(v) && !(v === "class" && CLASS_SPLIT[t.id] === d.name && table === "menus")) continue;
    }
    p[d.name] = v;
  }
  return p;
}
const missing = (t, p) => (t.params || []).filter(d => d.required && (p[d.name] === undefined || (Array.isArray(p[d.name]) && !p[d.name].length)));
function toolPath(ctx, t, p, ...extra) {
  const pairs = [];
  for (const d of t.params || []) {
    const v = p[d.name];
    if (v === undefined || v === null || v === "" || (Array.isArray(v) && !v.length)) continue;
    pairs.push([d.name, d.kind === "bool" ? (v ? "1" : "0") : Array.isArray(v) ? v.join(",") : String(v)]);
  }
  return withQ(`${base(ctx)}/tool/${enc(t.id)}`, query(pairs), ctx.filterQuery(), ...extra);
}

export async function renderTools(box, ctx) {
  prep(box, ctx);
  let focusFirst = RESULT_FOCUS;
  RESULT_FOCUS = false;
  const plots = plotSet(ctx), refine = refiner(ctx);
  const table = ctx.state.table || "menus";
  const gone = missingCard(ctx, table);
  if (gone) { put(box, gone); return; }
  put(box, loading());
  let cat, F;
  try { [cat, F] = await Promise.all([toolsOf(ctx), featuresOf(ctx, table)]); }
  catch (e) { if (!dead(ctx)) put(box, errBanner(e)); return; }
  if (dead(ctx)) return;
  const tools = (cat.tools || []).filter(t => t.id !== "checks");
  const tw = cat.words || {};
  const names = new Set((F.columns || []).map(c => c.name));
  let cur = tools.find(t => t.id === ctx.state.tool) || null;
  let params = cur ? normParams(cur, ctx.state.params || {}, names, table) : {};
  let handle = null, release = null;
  const stopJob = () => { if (handle) handle.stop(); handle = null; if (release) { const r = release; release = null; r(); } };
  ctx.life.on(stopJob);

  const grid = h("div", { class: "anv-toolgrid", role: "group", "aria-label": tw.title || "Tools" });
  const form = h("div"), out = h("div", { class: "anv-out" });
  put(box, h("div", { class: "card anv-tools" }, h("h3", null, tw.title || viewLabel(ctx, "tools", "Tools")), grid), form, out);

  const save = () => {
    const keep = {};
    for (const d of cur ? cur.params || [] : []) {
      const v = params[d.name], s = Array.isArray(v) ? v.join(",") : v;
      keep[d.name] = s === undefined || s === null || s === "" || String(s) === String(d.default ?? "") ? null : s;
    }
    ctx.setState({ tool: cur ? cur.id : null, params: keep });
  };
  function drawGrid() {
    keepFocus(ctx, grid, () => put(grid, tools.map(t => {
      const on = !!cur && cur.id === t.id;
      return h("button", { type: "button", class: "anv-tool" + (on ? " on" : ""), "aria-pressed": on ? "true" : "false", "data-tool": t.id, tip: t.tip,
        "data-fk": `tool-${t.id}`, onclick: () => choose(t.id) }, h("b", null, t.label), h("span", { class: "anv-tool-text" }, t.text));
    })));
  }
  function choose(id) {
    if (cur && cur.id === id) return;
    const prev = params;
    cur = tools.find(t => t.id === id) || null;
    params = cur ? normParams(cur, {}, names, table) : {};
    const x = prev.x || ctx.state.col;
    const px = cur && (cur.params || []).find(d => d.name === "x" && d.kind === "column");
    if (px && x && colsOf(F, ofFor(cur.id, px)).some(c => c.name === x)) params.x = x;
    stopJob();
    plots.clear();
    put(out);
    save();
    drawGrid();
    drawForm();
    if (cur && !missing(cur, params).length) busyRun();
  }
  let runBtn = null;
  const busyRun = () => { if (runBtn) runBtn.click(); };
  function drawForm() {
    if (!cur) { put(form, h("p", { class: "small muted anv-pickone" }, "Choose a tool above.")); return; }
    runBtn = h("button", { type: "button", class: "btn primary anv-run", "data-run": cur.id, "data-fk": "run",
      tip: "Run it on the rows the scope and filters select — it only reads", onclick: busy(run) }, "Run");
    put(form, h("div", { class: "card anv-form" }, h("h3", null, cur.label), h("p", { class: "small dim" }, cur.text),
      (cur.params || []).length ? h("div", { class: "anv-fields" }, cur.params.map(field)) : null,
      h("div", { class: "row anv-runrow" }, runBtn)));
  }
  function field(d) {
    const id = `anv-${cur.id}-${d.name}`, v = params[d.name];
    const set = val => {
      if (val === undefined || val === null || val === "" || (Array.isArray(val) && !val.length) || (typeof val === "number" && !isFinite(val))) delete params[d.name];
      else params[d.name] = val;
      save();
    };
    const fk = `field-${d.name}`;
    if (d.kind === "bool") {
      const s = sw(d.label, !!v, set, d.tip), box = s.querySelector("input");
      if (box) box.dataset.fk = fk;
      return h("div", { class: "anv-field anv-bool" }, s);
    }
    let ctl;
    if (d.kind === "column") {
      const extra = CLASS_SPLIT[cur.id] === d.name && table === "menus" ? h("option", { value: "class" }, CLASS_OPT) : null;
      ctl = h("select", { id, tip: d.tip, "data-fk": fk, onchange: e => set(e.target.value) }, h("option", { value: "" }, "—"), extra, colOptions(colsOf(F, ofFor(cur.id, d))));
      ctl.value = v || "";
    } else if (d.kind === "columns") {
      ctl = colsPicker(id, colsOf(F, d.of || "any"), listOf(v), cur.id === "groupby" && d.name === "by" ? 2 : cur.id === "corr" ? 40 : 0, set, d.tip,
        d.empty_label || null);
    } else if (d.kind === "number") {
      ctl = h("input", { id, type: "number", inputmode: "numeric", step: "1", min: isNum(d.min) ? String(d.min) : null, max: isNum(d.max) ? String(d.max) : null,
        tip: d.tip, "data-fk": fk, onchange: e => set(e.target.value === "" ? null : +e.target.value) });
      ctl.value = isNum(v) ? String(v) : "";
    } else {
      ctl = h("select", { id, tip: d.tip, "data-fk": fk, onchange: e => set(e.target.value) }, (d.choices || []).map(c => h("option", { value: c.id }, c.label)));
      ctl.value = v ?? d.default ?? "";
    }
    return h("div", { class: "anv-field" }, h("label", { for: id }, d.label, d.required ? h("span", { class: "gold" }, " *") : null), ctl);
  }
  async function run(e) {
    if (!cur) return;
    stopJob();
    plots.clear();
    const t = cur, p = { ...params }, mine = !!(e && e.isTrusted), btn = runBtn;
    const slot = h("div", { class: "card anv-result", "data-result": t.id });
    put(out, slot);
    showWork(slot, null);
    const asked = focusFirst && !mine;
    focusFirst = false;
    const land = (el, said) => {
      if (!(mine || asked) || !lost(btn) || dead(ctx)) return;
      if (el) el.focus({ preventScroll: true });
      if (said && typeof ctx.announce === "function") ctx.announce(said);
    };
    await new Promise(res => {
      release = res;
      handle = job(ctx, slot, toolPath(ctx, t, p), d => { release = null; res(); const hd = showResult(t, p, d, slot); land(hd, hd && hd.textContent); },
        { onError: e2 => { release = null; res(); const b = focusable(errBanner(e2)); put(slot, b); land(b, null); } });
    });
  }
  function showResult(t, p, d, slot) {
    plots.clear();
    const env = { ctx, plots, refine, t, p, F, path: (...extra) => toolPath(ctx, t, p, ...extra) };
    const R = RESULTS[t.id];
    let v;
    try { v = R ? R(d, env) : { body: [h("pre", { class: "mono small" }, JSON.stringify(d, null, 1).slice(0, 4000))] }; }
    catch (e) { console.warn("analyst result", e); v = { body: [errBanner(e)] }; }
    const w = d.words || {};
    const hd = focusable(h("h3", { "data-fk": "result-h" }, w.title || t.label));
    const bn = t.id !== "skew" ? outcomeNote(ctx, d, w, v.labelled || null) : null;
    keepFocus(ctx, slot, () => put(slot,
      h("div", { class: "row spread anv-rhead" }, hd,
        h("div", { class: "row anv-acts" }, v.csv ? csvBtn(`${stem(t.id, p.x, p.y)}.csv`, v.csv) : null, copyApiBtn(ctx, d))),
      scopeLine(w), staleNote(d), v.summary || null, v.body, w.note ? h("p", { class: "tiny muted anv-note" }, w.note) : null, bn));
    refocus(ctx);
    return hd;
  }

  drawGrid();
  drawForm();
  if (cur && !missing(cur, params).length) busyRun();
}

let RESULT_FOCUS = false;
function toScatter(ctx, a, b) {
  RESULT_FOCUS = true;
  ctx.go("tools", { tool: "scatter", params: { x: a, y: b } });
}

function corrGrid(ctx, C, M, name) {
  const n = C.length;
  const at = (i, j) => (M[i] || [])[j];
  const ok = (i, j) => isNum(at(i, j));
  const live = (i, j) => ok(i, j) && i !== j;
  const fig = r => Math.abs(r) < 0.005 ? "0" : (r < 0 ? "−" : "") + Math.abs(r).toFixed(2).replace(/^0/, "");
  const said = (a, b, i, j) => `${a} × ${b}: ${ok(i, j) ? `r = ${rr(at(i, j))}` : "fewer than 30 pairs"}`;
  const go = (i, j) => toScatter(ctx, C[i], C[j]);
  let ai = 0, aj = 0;
  find: for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) if (live(i, j)) { ai = i; aj = j; break find; }
  const cells = C.map(() => []);
  const head = h("tr", null, h("th", { class: "anv-hc", scope: "col" }, h("span", { class: "anv-sr" }, "Column")),
    C.map(c => h("th", { class: "anv-hh", scope: "col", title: c }, h("span", null, c))));
  const body = C.map((a, i) => h("tr", null, h("th", { class: "anv-rh", scope: "row", title: a }, h("span", null, a)), C.map((b, j) => {
    const r = at(i, j), self = i === j, open = live(i, j);
    const share = ok(i, j) ? Math.round(Math.min(1, Math.abs(r)) * 82 + (Math.abs(r) > 0.02 ? 6 : 0)) : 0;
    const bg = ok(i, j) && !self ? `color-mix(in srgb, var(${r >= 0 ? "--anv-pos" : "--anv-neg"}) ${share}%, var(--panel2))` : null;
    const text = said(a, b, i, j);
    const td = h("td", { class: "anv-cell" + (ok(i, j) ? "" : " none") + (self ? " self" : "") + (open ? " go" : ""), role: "gridcell",
      style: bg ? { background: bg } : null, "data-i": String(i), "data-j": String(j), tabindex: i === ai && j === aj ? "0" : "-1",
      "aria-label": open ? `${text} — Enter opens their scatter` : text, title: open ? `${text} — click for their scatter` : text,
      onclick: open ? () => go(i, j) : null }, ok(i, j) && !self ? fig(r) : "");
    cells[i][j] = td;
    return td;
  })));
  const grid = h("table", { class: "anv-heat", role: "grid", "aria-label": name }, h("thead", null, head), h("tbody", null, body));
  grid.style.setProperty("--anv-cell", n <= 12 ? "2.5rem" : n <= 18 ? "2.1rem" : "1.85rem");
  grid.style.setProperty("--anv-row", n <= 18 ? "1.75rem" : "1.55rem");
  const pad = () => {
    const wrap = grid.parentElement, hd = grid.tHead && grid.tHead.rows[0];
    if (wrap && hd) { wrap.style.scrollPaddingTop = `${hd.offsetHeight}px`; wrap.style.scrollPaddingLeft = `${hd.cells[0].offsetWidth}px`; }
  };
  const move = (i, j) => {
    i = Math.max(0, Math.min(n - 1, i)); j = Math.max(0, Math.min(n - 1, j));
    if (cells[ai] && cells[ai][aj]) cells[ai][aj].tabIndex = -1;
    ai = i; aj = j;
    cells[i][j].tabIndex = 0;
    pad();
    cells[i][j].focus();
  };
  grid.addEventListener("keydown", e => {
    const td = e.target && e.target.closest ? e.target.closest("td.anv-cell") : null;
    if (!td || !n) return;
    const i = +td.dataset.i, j = +td.dataset.j, k = e.key;
    if (k === "Enter" || k === " ") { e.preventDefault(); if (live(i, j)) go(i, j); return; }
    const to = k === "ArrowRight" ? [i, j + 1] : k === "ArrowLeft" ? [i, j - 1] : k === "ArrowDown" ? [i + 1, j] : k === "ArrowUp" ? [i - 1, j]
      : k === "Home" ? (e.ctrlKey || e.metaKey ? [0, 0] : [i, 0]) : k === "End" ? (e.ctrlKey || e.metaKey ? [n - 1, n - 1] : [i, n - 1])
      : k === "PageDown" ? [i + 5, j] : k === "PageUp" ? [i - 5, j] : null;
    if (!to) return;
    e.preventDefault();
    move(to[0], to[1]);
  });
  grid.addEventListener("focusin", e => {
    const td = e.target && e.target.closest ? e.target.closest("td.anv-cell") : null;
    if (!td) return;
    const i = +td.dataset.i, j = +td.dataset.j;
    if (i !== ai || j !== aj) { if (cells[ai] && cells[ai][aj]) cells[ai][aj].tabIndex = -1; ai = i; aj = j; td.tabIndex = 0; }
    pad();
  });
  return grid;
}

const RESULTS = {
  hist(d, { ctx, plots, refine, path }) {
    const w = d.words || {}, ax = w.axis || {}, E0 = d.edges || [];
    const time = d.x_kind === "time", lo = E0[0], hi = E0[E0.length - 1];
    const cm = CLASS_COLS.has(d.by) ? classMap(ctx, w) : null, byCls = d.by === "class";
    const labOf = s => byCls && cm ? ((cm.get(s.label) || {}).label || s.label) : s.label ?? BLANK;
    const partsOf = a => {
      const E = a.edges || [];
      return (a.series || []).map((s, k) => ({ id: String(s.id ?? k), label: labOf(s), color: colorOf(s.label, k, cm),
        tip: byCls && cm ? (cm.get(s.label) || {}).tip || null : null, data: (s.counts || []).map((c, i) => [E[i], E[i + 1], c]) }))
        .filter(pt => !byCls || pt.data.some(q => q[2] > 0));
    };
    const cfgOf = a => {
      const parts = partsOf(a);
      const c = { label: `${w.title || "Histogram"} — ${d.x}`, height: 280, pickHint: PICK,
        x: { type: time ? "time" : "num", label: ax.x, log: !!d.log, min: lo, max: hi }, y: { label: ax.y, allowLog: true },
        onPick: c2 => {
          if (!isNum(c2.x0) || !isNum(c2.x1)) return;
          const last = c2.x1 >= hi - Math.abs(hi - lo) * 1e-9;
          drill(ctx, [[d.x, "ge", fval(c2.x0, time)], [d.x, last ? "le" : "lt", fval(c2.x1, time)]], d.table);
        },
        onView: v => refine(v.zoomed ? path(query([["lo", v.x0], ["hi", v.x1]])) : null, a2 => { p.update(cfgOf(a2 || d), { keepView: true }); put(sum, sumFor(a2 || d)); }) };
      if (parts.length > 1) c.stack = { parts, allowShare: true };
      else c.series = [{ id: "rows", label: ax.y || "Rows", kind: "bars", color: colColor(d.x) || SER.rows,
        data: parts.length ? parts[0].data : [] }];
      return c;
    };
    const root = h("div", { class: "anv-plot" });
    const p = plots.add(root, cfgOf(d));
    const S = d.series || [], multi = S.length > 1, st = d.stats || {};
    const rows = (E0.length > 1 ? E0.slice(0, -1) : []).map((e, i) => [e, E0[i + 1], ...S.map(s => (s.counts || [])[i])]);
    const heads = [ax.x ? `${ax.x} from` : "From", "to", ...(multi ? S.map(labOf) : [ax.y || "Rows"])];
    const edge = v => time && isNum(v) ? new Date(v * 1000).toISOString().replace("T", " ").slice(0, 19) : nf(v);
    const sumFor = a => { const s2 = a.stats || st; return sumLine([[fwLabel(ctx, "count", "Rows"), cnt(a.n)], [fwLabel(ctx, "nulls", "Blank"), cnt(a.nulls)],
      isNum(a.infinite) && a.infinite > 0 ? ["±∞", cnt(a.infinite), "Infinite values: in no bin and no statistic"] : null,
      a.below ? ["Below", cnt(a.below)] : null, a.above ? ["Above", cnt(a.above)] : null, a.excluded ? ["Excluded", cnt(a.excluded)] : null,
      [fwLabel(ctx, "mean", "Mean"), time ? null : nf(s2.mean)], [fwLabel(ctx, "p50", "Median"), time ? null : nf(s2.p50)],
      [fwLabel(ctx, "std", "Std"), time ? null : nf(s2.std)]]); };
    const sum = h("div", { class: "anv-sumslot" }, sumFor(d));
    const lab = byCls ? [total(S.filter(s => s.label !== "none"), s => total(s.counts || [], c => c)), d.n, "rows"]
      : colColor(d.x) === SER.profit && isNum(d.n) ? [d.n, d.n + (d.nulls || 0), "rows"] : null;
    return {
      summary: sum,
      labelled: lab,
      body: [root, h("details", { class: "anv-more" }, h("summary", { tip: "The bins as a table", "data-fk": "more" }, "Bins"),
        tbl(heads.map((l, j) => ({ label: l, num: true, get: r => j < 2 ? edge(r[j]) : cnt(r[j]) })), rows, { cls: "anv-short" }))],
      csv: () => [heads, ...rows],
    };
  },

  scatter(d, { ctx, plots, refine, path }) {
    const w = d.words || {}, ax = w.axis || {}, G = d.groups || [];
    const time = d.x_kind === "time", cm = CLASS_COLS.has(d.color) ? classMap(ctx, w) : null, byCls = d.color === "class";
    const gLab = l => byCls && cm && cm.has(l) ? cm.get(l).label : l;
    const seriesOf = a => {
      const by = new Map();
      for (const pt of a.points || []) { const k = pt[2] ?? -1; if (!by.has(k)) by.set(k, []); by.get(k).push(pt); }
      const groups = a.groups || G;
      const under = k => { const l = groups[k]; return l === "none" || l === null || l === undefined ? 0 : 1; };
      const out = [...by].sort((x, y) => (groups.length ? under(x[0]) - under(y[0]) : 0) || x[0] - y[0]).map(([k, data]) => {
        const lab = groups.length ? (k >= 0 ? gLab(groups[k]) ?? BLANK : BLANK) : (ax.y || d.y);
        return { id: `g${k}`, label: lab, kind: "points", color: groups.length ? colorOf(groups[k] ?? null, Math.max(0, k), cm) : colColor(d.y) || SER.band,
          data, r: 2, opacity: 0.75 };
      });
      const f = a.fit;
      const xs = (a.points || []).map(q => q[0]).filter(isNum);
      if (f && isNum(f.a) && isNum(f.b) && xs.length > 1) {
        let x0 = Infinity, x1 = -Infinity;
        for (const x of xs) { if (x < x0) x0 = x; if (x > x1) x1 = x; }
        out.push({ id: "fit", label: `fit · r² ${rr(f.r2)}`, kind: "line", color: SER.fit, dash: [5, 4], width: 1.5, data: [[x0, f.a + f.b * x0], [x1, f.a + f.b * x1]] });
      }
      return out;
    };
    let X0 = Infinity, X1 = -Infinity;
    for (const pt of d.points || []) if (isNum(pt[0])) { if (pt[0] < X0) X0 = pt[0]; if (pt[0] > X1) X1 = pt[0]; }
    const pad = isFinite(X0) && X1 > X0 ? (X1 - X0) * 0.03 : 0;
    const home = isFinite(X0) ? { min: X0 - pad, max: X1 + pad } : {};
    const cfgOf = a => ({ label: `${w.title || "Scatter"} — ${d.x} × ${d.y}`, height: 340, zoom: "xy", pickHint: PICK,
      x: { type: time ? "time" : "num", label: ax.x, ...home }, y: { label: ax.y }, series: seriesOf(a),
      onPick: c => {
        const it = (c.items || [])[0];
        if (!it || !it.point || it.series.id === "fit") return;
        drill(ctx, [[d.x, "eq", fval(it.point[0], time)], [d.y, "eq", String(it.point[1])]], d.table);
      },
      onView: v => refine(v.zoomed ? path(fq([[d.x, "ge", fval(v.x0, time)], [d.x, "le", fval(v.x1, time)], [d.y, "ge", v.y0], [d.y, "le", v.y1]])) : null,
        a2 => p.update(cfgOf(a2 || d), { keepView: true })) });
    const root = h("div", { class: "anv-plot" });
    const p = plots.add(root, cfgOf(d));
    const f = d.fit || {};
    return {
      summary: sumLine([["Pairs", `${cnt(d.n_shown)} of ${cnt(d.n_total)}`], ["Pearson r", rr(d.pearson)], ["Spearman", rr(d.spearman)],
        isNum(f.b) ? ["Fit", `y = ${nf(f.a)} + ${nf(f.b)} · x`] : null, isNum(f.r2) ? ["r²", rr(f.r2)] : null]),
      body: [root],
      csv: () => [[d.x, d.y, ...(G.length ? [d.color || "group"] : [])], ...(d.points || []).map(q => [q[0], q[1], ...(G.length ? [q[2] >= 0 ? G[q[2]] ?? "" : ""] : [])])],
    };
  },

  corr(d, { ctx }) {
    const w = d.words || {}, C = d.columns || [], M = d.matrix || [];
    const n = C.length, name = w.title || "Correlations";
    const heat = corrGrid(ctx, C, M, name);
    const pairs = d.pairs || [], wp = d.with_profit || [], lv = d.labelled_vs_none || [];
    const maxSmd = Math.max(0.25, ...lv.map(x => Math.abs(x.smd || 0)).filter(isFinite));
    const scat = (a, b) => h("button", { type: "button", class: "btn sm ghost", tip: `The scatter of ${a} against ${b}`, "data-fk": `scat-${a}-${b}`,
      onclick: () => toScatter(ctx, a, b) }, "Scatter ›");
    const both = lv.filter(x => isNum(x.labelled_n) && isNum(x.none_n)).sort((x, y) => (y.labelled_n + y.none_n) - (x.labelled_n + x.none_n))[0];
    const unit = perUsed(d, w) === "row" ? "rows" : "deals";
    return {
      summary: sumLine([["Rows", cnt(d.n)], perUsed(d, w) ? ["Count", perWord(ctx, w, perUsed(d, w)), perOf(ctx, w).tip] : null, ["Method", d.method],
        n ? ["Columns", cnt(n)] : null]),
      labelled: both ? [both.labelled_n, both.labelled_n + both.none_n, unit] : null,
      body: [
        h("div", { class: "anv-heatwrap" }, heat),
        h("div", { class: "anv-legend tiny muted" }, h("i", { class: "anv-sw neg" }), " −1", h("i", { class: "anv-sw zero" }), " 0", h("i", { class: "anv-sw pos" }), " +1",
          h("span", { class: "anv-legkeys" }, "Arrow keys move between the cells · Enter opens a pair's scatter")),
        h("div", { class: "grid g2 anv-lists" },
          h("div", null, h("h4", null, "Strongest pairs"),
            tbl([{ label: "Column", get: x => h("span", { class: "mono" }, x.a) }, { label: "Against", get: x => h("span", { class: "mono" }, x.b) },
              { label: "r", num: true, get: x => cellBar(x.r, 1, { text: rr(x.r) }) }, { label: "", get: x => scat(x.a, x.b) }], pairs, { cls: "anv-short" })),
          wp.length ? h("div", null, h("h4", { title: w.note || null }, `With ${d.y || "profit"} — among deals with an outcome (a biased subset)`),
            tbl([{ label: "Column", get: x => h("span", { class: "mono" }, x.column) }, { label: "r", num: true, get: x => cellBar(x.r, 1, { text: rr(x.r) }) },
              { label: "Deals", num: true, get: x => cnt(x.n) }], wp, { cls: "anv-short" })) : null),
        lv.length ? h("div", { class: "anv-sub" }, h("h4", null, "Deals with an outcome against the others"),
          tbl([{ label: "Column", get: x => h("span", { class: "mono" }, x.column) },
            { label: "With an outcome", num: true, get: x => nf(x.labelled_mean) }, { label: "Without", num: true, get: x => nf(x.none_mean) },
            { label: "SMD", num: true, get: x => cellBar(x.smd, maxSmd, { text: rr(x.smd), warn: 0.25 }) },
            { label: "Deals", num: true, get: x => `${cnt(x.labelled_n)} / ${cnt(x.none_n)}` }], lv, { cls: "anv-short" })) : null,
      ],
      csv: () => [["", ...C], ...C.map((a, i) => [a, ...C.map((_, j) => (M[i] || [])[j] ?? "")])],
    };
  },

  groupby(d, { ctx, plots, F }) {
    const w = d.words || {}, ax = w.axis || {}, G = d.groups || [], by = d.by || [];
    const kinds = new Map((F.columns || []).map(c => [c.name, c.kind]));
    const lab = g => (g.key || []).map(k => k ?? BLANK).join(" · ");
    const showV = d.agg !== "count", y = d.y || null;
    const vcol = (y && colColor(y)) || (!showV || d.agg === "nunique" ? SER.count : d.agg === "mean" ? SER.mean : d.agg === "median" ? SER.median : SER.band);
    const ny = showV && G.some(g => isNum(g.n_y));
    const root = h("div", { class: "anv-plot" });
    plots.add(root, { label: `${w.title || "Group by"} — ${by.join(" × ")}`, height: 280, pickHint: PICK,
      x: { type: "cat", cats: G.map(lab), label: ax.x }, y: { label: ax.y },
      series: [{ id: "v", label: ax.y || "Rows", kind: "bars", color: vcol, neg: SER.neg, data: G.map((g, i) => [i, g.value]) }],
      onPick: c => { const it = (c.items || [])[0]; if (it && G[it.i]) drill(ctx, filtersOf(G[it.i]), d.table); } });
    function filtersOf(g) {
      return by.map((col, j) => {
        const k = (g.key || [])[j];
        if (k === null || k === undefined) return [[col, "null", ""]];
        const m = typeof k === "string" && ["num", "bool"].includes(kinds.get(col)) ? /^(-?[\d.]+(?:e[-+]?\d+)?)–(-?[\d.]+(?:e[-+]?\d+)?)$/i.exec(k) : null;
        return m ? [[col, "ge", m[1]], [col, "le", m[2]]] : [[col, "eq", String(k)]];
      }).flat();
    }
    const cols = [...by.map((b, j) => ({ label: b, get: g => raw((g.key || [])[j]) ?? h("span", { class: "muted" }, BLANK) })),
      { label: fwLabel(ctx, "count", "Rows"), num: true, get: g => cnt(g.n) },
      ...(ny ? [{ label: "With a value", num: true, tip: `The rows of the group whose ${y} is not blank: the ${d.agg} covers only them`, get: g => cnt(g.n_y) }] : []),
      ...(showV ? [{ label: ax.y || d.agg, num: true, get: g => h("span", { class: signCls(g.value) }, nf(g.value)) }] : []),
      { label: "", get: (g, i) => h("button", { type: "button", class: "btn sm ghost", tip: ROWS_TIP, "data-fk": `rows-${i}`, onclick: () => drill(ctx, filtersOf(g), d.table) }, "Rows ›") }];
    const onProfit = colColor(y) === SER.profit || by.some(b => colColor(b) === SER.profit);
    return {
      summary: sumLine([["Groups", `${cnt(G.length)} of ${cnt(d.total_groups)}`], ny ? ["With a value", `${cnt(total(G, g => g.n_y))} of ${cnt(total(G, g => g.n))} rows`] : null]),
      labelled: onProfit && ny ? [total(G, g => g.n_y), total(G, g => g.n), "rows"] : null,
      body: [root, tbl(cols, G, { cls: "anv-short" })],
      csv: () => [[...by, "rows", ...(ny ? ["with_a_value"] : []), ...(showV ? [ax.y || d.agg] : [])],
        ...G.map(g => [...(g.key || []), g.n, ...(ny ? [g.n_y] : []), ...(showV ? [g.value] : [])])],
    };
  },

  series(d, { ctx, plots, refine, path }) {
    const w = d.words || {}, ax = w.axis || {}, band = d.agg === "band", time = d.x_kind === "time";
    const S0 = d.series || [], cm = CLASS_COLS.has(d.by) ? classMap(ctx, w) : null;
    const xs0 = S0.flatMap(s => (s.points || []).map(q => q[0])).filter(isNum);
    const home = xs0.length ? { min: Math.min(...xs0), max: Math.max(...xs0) } : {};
    const one = (d.y && colColor(d.y)) || (!d.y || d.agg === "count" ? SER.count : d.agg === "median" ? SER.median : d.agg === "mean" ? SER.mean : SER.band);
    const seriesOf = a => (a.series || []).flatMap((s, k) => {
      const split = S0.length > 1, lab = split ? s.label ?? BLANK : d.y || ax.y || "rows", col = split ? colorOf(s.label, k, cm) : one;
      const P = s.points || [];
      if (!band) return [{ id: `s${k}`, label: lab, kind: "line", color: col, data: P }];
      return [{ id: `b${k}`, label: `${lab} · 10–90%`, kind: "band", color: split ? col : SER.band, opacity: 0.22, data: P.map(q => [q[0], q[1], q[3]]) },
        { id: `m${k}`, label: `${lab} · median`, kind: "line", color: split ? col : SER.median, dash: split ? null : MEDIAN_DASH, data: P.map(q => [q[0], q[2]]) }];
    });
    const cfgOf = a => ({ label: `${w.title || "Over time"} — ${d.y || "rows"} over ${d.x}`, height: 280, pickHint: d.exact ? PICK : null,
      x: { type: time ? "time" : "num", label: ax.x, ...home }, y: { label: ax.y, allowLog: true }, series: seriesOf(a),
      onPick: d.exact ? c => { if (isNum(c.x)) drill(ctx, [[d.x, "eq", fval(c.x, time)]], d.table); } : null,
      onView: d.exact ? null : v => refine(v.zoomed ? path(query([["lo", v.x0], ["hi", v.x1]])) : null, a2 => p.update(cfgOf(a2 || d), { keepView: true })) });
    const root = h("div", { class: "anv-plot" });
    const p = plots.add(root, cfgOf(d));
    const lab0 = s => S0.length > 1 ? s.label ?? BLANK : d.y || ax.y || "rows";
    const heads = [ax.x || d.x, ...S0.flatMap(s => band ? ["p10", "p50", "p90"].map(q => `${lab0(s)} ${q}`) : [lab0(s)])];
    const xsAll = [...new Set(xs0)].sort((a, b) => a - b);
    const at = S0.map(s => new Map((s.points || []).map(q => [q[0], q])));
    const rows = xsAll.map(x => [x, ...at.flatMap(m => { const q = m.get(x); return band ? [q ? q[1] : null, q ? q[2] : null, q ? q[3] : null] : [q ? q[1] : null]; })]);
    const ny = d.y && isNum(d.n_y);
    return {
      summary: sumLine([[fwLabel(ctx, "count", "Rows"), cnt(d.n)], ny ? ["With a value", cnt(d.n_y), `The rows whose ${d.y} is not blank`] : null,
        ["Steps", cnt(d.buckets_used)]]),
      labelled: ny && colColor(d.y) === SER.profit ? [d.n_y, d.n, "rows"] : null,
      body: [root, h("details", { class: "anv-more" }, h("summary", { tip: "The steps as a table", "data-fk": "more" }, "Steps"),
        tbl(heads.map((l, j) => ({ label: l, num: true, get: r => j === 0 && time ? new Date(r[0] * 1000).toISOString().slice(0, 19).replace("T", " ") : nf(r[j]) })), rows, { cls: "anv-short" }))],
      csv: () => [heads, ...rows],
    };
  },

  values(d, { ctx, plots }) {
    const w = d.words || {}, ax = w.axis || {}, V = d.values || [];
    const numeric = V.some(v => typeof v.value === "number"), val = v => raw(v.value, numeric);
    const root = h("div", { class: "anv-plot" });
    plots.add(root, { label: `${w.title || "Value counts"} — ${d.x}`, height: 260, pickHint: PICK,
      x: { type: "cat", cats: V.map(v => val(v) ?? BLANK), label: ax.x }, y: { label: ax.y },
      series: [{ id: "n", label: ax.y || "Rows", kind: "bars", color: SER.count, data: V.map((v, i) => [i, v.n]) }],
      onPick: c => { const it = (c.items || [])[0]; const v = it && V[it.i]; if (v) drill(ctx, [[d.x, v.value === null ? "null" : "eq", v.value === null ? "" : String(v.value)]], d.table); } });
    return {
      summary: sumLine([[fwLabel(ctx, "distinct", "Distinct"), `${cnt(d.distinct)}${d.distinct_capped ? "+" : ""}`], [fwLabel(ctx, "nulls", "Blank"), cnt(d.nulls)],
        [fwLabel(ctx, "count", "Rows"), cnt(d.n)]]),
      body: [root, tbl([{ label: d.x, get: v => val(v) ?? h("span", { class: "muted" }, BLANK) }, { label: ax.y || "Rows", num: true, get: v => cnt(v.n) },
        { label: "Share of rows", num: true, tip: "Of every row in scope, the blank ones included", get: v => cellBar(v.share, 1, { text: pct(v.share) }) },
        { label: "", get: (v, i) => h("button", { type: "button", class: "btn sm ghost", tip: ROWS_TIP, "data-fk": `rows-${i}`,
          onclick: () => drill(ctx, [[d.x, v.value === null ? "null" : "eq", v.value === null ? "" : String(v.value)]], d.table) }, "Rows ›") }], V, { cls: "anv-short" })],
      csv: () => [[d.x, "rows", "share"], ...V.map(v => [v.value, v.n, v.share])],
    };
  },

  skew(d, { ctx, t, F }) {
    const C = d.columns || [];
    const refP = (t.params || []).find(x => x.name === "ref");
    const refL = refP && (refP.choices || []).find(c => c.id === d.ref);
    let by = "smd";
    const holder = h("div");
    const fw = (ctx.features || {}).words || {};
    const meta = new Map((F.columns || []).map(c => [c.name, c]));
    const contractRole = ((F.words || {}).roles || fw.roles || []).find(r => r && r.id === "contract") || {};
    const flag = x => x.missing_on_task ? 0 : x.missing_on_history ? 1 : x.const_shift ? 2 : 3;
    const timeLike = x => (meta.get(x.name) || {}).kind === "time" || /(^|_)at$/i.test(x.name);
    const MISS_T = "Not on today's rows", MISS_H = "Not in the history", SHIFT = "Constant in history, different today";
    const marks = x => [
      x.missing_on_task ? h("span", { class: "badge HARD", title: fw.missing_on_task || "A feature on the history but not on the task rows — P34 refuses it" }, MISS_T)
        : x.missing_on_history ? h("span", { class: "badge s-gold", title: "A column of today's rows that the history does not have" }, MISS_H) : null,
      x.const_shift ? h("span", { class: "badge s-gold", title: "One value over the whole history, another mean today: P34 never saw it vary" }, SHIFT) : null,
      x.role === "contract" || (!x.role && (meta.get(x.name) || {}).role === "contract")
        ? h("span", { class: "badge plain anv-contract", title: contractRole.tip || "A column of the P34 contract: P34 reads it by its name" },
          (meta.get(x.name) || {}).role_label || contractRole.label || "Contract") : null,
      timeLike(x) ? h("span", { class: "tiny muted anv-role", title: "A time: today is later than every menu of the history, so it drifts by construction" }, "time — drifts by construction") : null];
    const missT = C.filter(x => x.missing_on_task).map(x => x.name), missH = C.filter(x => x.missing_on_history).map(x => x.name);
    const warn = missT.length || missH.length ? h("div", { class: "banner warn anv-skewwarn" }, h("div", { class: "grow" },
      missT.length ? h("div", null, h("b", null, `${MISS_T}: `), h("span", { class: "mono" }, missT.join(", ")),
        fw.missing_on_task ? h("span", { class: "small dim" }, ` — ${fw.missing_on_task}`) : null) : null,
      missH.length ? h("div", null, h("b", null, `${MISS_H}: `), h("span", { class: "mono" }, missH.join(", "))) : null)) : null;
    const draw = () => keepFocus(ctx, holder, () => {
      const rows = [...C].sort((a, b) => flag(a) - flag(b) || (isNum(b[by]) ? b[by] : -1) - (isNum(a[by]) ? a[by] : -1));
      put(holder, warn, h("div", { class: "row anv-sortrow" }, h("span", { class: "hx-lab" }, "Order"),
        seg([["smd", "SMD", "Largest standardized mean difference first"], ["psi", "PSI", "Largest population stability index first"]], by, v => { by = v; draw(); }, "Order", "order")),
      tbl([{ label: "Column", get: x => h("span", { class: "anv-skcol" }, h("span", { class: "mono" }, x.name), marks(x)) },
        { label: "SMD", num: true, get: x => cellBar(x.smd, 1, { text: rr(x.smd), warn: 0.25 }) },
        { label: "PSI", num: true, get: x => cellBar(x.psi, 1, { text: rr(x.psi), warn: 0.25 }) },
        { label: "Mean (history)", num: true, get: x => nf(x.hist_mean) }, { label: "Mean (today)", num: true, get: x => nf(x.task_mean) },
        { label: "Median (history)", num: true, get: x => nf(x.hist_p50) }, { label: "Median (today)", num: true, get: x => nf(x.task_p50) },
        { label: "Blank (history)", num: true, get: x => pct(x.hist_null_share) }, { label: "Blank (today)", num: true, get: x => pct(x.task_null_share) }],
      rows, { cls: "anv-short anv-skew" }));
    });
    draw();
    return {
      summary: sumLine([["Today", `${d.task_source || "—"} · ${cnt(d.task_rows)} rows`], ["History", `${cnt(d.history_rows)} rows${refL ? ` · ${refL.label}` : ""}`]]),
      body: [holder],
      csv: () => [["column", "smd", "psi", "hist_mean", "task_mean", "hist_p50", "task_p50", "hist_null_share", "task_null_share", "missing_on_task", "missing_on_history",
        "const_shift"],
        ...C.map(x => [x.name, x.smd, x.psi, x.hist_mean, x.task_mean, x.hist_p50, x.task_p50, x.hist_null_share, x.task_null_share, !!x.missing_on_task,
          !!x.missing_on_history, !!x.const_shift])],
    };
  },

  outcome(d, env) { return outcomeView(d, env); },
};

function outcomeView(d, { ctx, plots }) {
  const w = d.words || {}, o = d.outcome, cm = classMap(ctx, w);
  if (!o || !(o.bins || []).length) {
    const why = (w.outcome_reasons || {})[d.outcome_none] || w.outcome_none || null;
    return { body: [emptyEl(ctx, null, why || "No deal of these rows has an outcome yet."), bias(ctx, w.blank)] };
  }
  const B = o.bins, bc0 = (PL.binCats || binCatsHere)(B), cats = bc0.cats, ub = Array.isArray(w.unsettled_bins) ? w.unsettled_bins : [];
  const tips = bc0.tips.map((t, i) => (ub[i] ? `${t} · ${ub[i]}` : t));
  const share = { label: "Share", fmt: v => `${Math.round(v * 100)}%`, min: 0, max: 1 };
  const POSW = `Share with ${d.y || "profit"} > 0`;
  const pickBin = c => {
    const it = (c.items || [])[0], b = it && B[it.i];
    if (b) drill(ctx, [[d.x, "ge", String(b.lo)], [d.x, it.i === B.length - 1 ? "le" : "lt", String(b.hi)]], "menus");
  };
  const xax = { type: "cat", cats, tips, label: (w.axis || {}).x || d.x };
  const bands = binBand(d.unsettled, d.outcome_unsettled);
  const sel = chartCard(plots, w.selection || "Which deals have an outcome, per bin", w.selection_tip, {
    label: `${w.selection || "Selection"} — ${d.x}`, height: 250, pickHint: PICK, x: xax,
    y: { label: "Deals" }, y2: share, onPick: pickBin, xBands: bands,
    series: [{ id: "deals", label: "Deals", kind: "bars", color: SER.deals, opacity: COUNT_BARS, data: B.map((b, i) => [i, b.deals]) },
      { id: "lab", label: "With an outcome", kind: "line", axis: 2, color: SER.labelled, data: B.map((b, i) => [i, b.labelled_share]) },
      ...(o.chosen_recorded !== false ? [{ id: "ch", label: "Chosen", kind: "line", axis: 2, color: SER.chosen, dash: CHOSEN_DASH, data: B.map((b, i) => [i, b.chosen_share]) }] : [])] });
  const out = chartCard(plots, w.outcome || "Among deals with an outcome (a biased subset)", w.outcome_tip, {
    label: `${w.outcome || "Outcome"} — ${d.x}`, height: 250, pickHint: PICK, x: xax,
    y: { label: `Mean ${d.y || "profit"}` }, y2: { ...share, label: POSW }, onPick: pickBin, xBands: bands,
    series: [{ id: "mean", label: `Mean ${d.y || "profit"}`, kind: "bars", color: SER.profit, neg: SER.neg, data: B.map((b, i) => [i, b.mean]) },
      { id: "p50", label: `Median ${d.y || "profit"}`, kind: "line", color: SER.median, dash: MEDIAN_DASH, data: B.map((b, i) => [i, b.p50]) },
      { id: "pos", label: POSW, kind: "line", axis: 2, color: POS, data: B.map((b, i) => [i, b.pos_share]) }] });
  const lv = d.labelled_vs_none || {}, bc = d.by_class || [];
  const unit = perUsed(d, w) === "row" ? "rows" : "deals";
  return {
    summary: sumLine([["Deals", cnt(o.deals)], ["With an outcome", cnt(o.n)], ["Pearson r", rr(o.pearson)], ["Spearman", rr(o.spearman)],
      perUsed(d, w) ? ["Count", perWord(ctx, w, perUsed(d, w)), perOf(ctx, w).tip] : null]),
    labelled: isNum(o.n) && isNum(o.deals) ? [o.n, o.deals, unit] : null,
    body: [h("div", { class: "grid g2 anv-pair" }, sel.card, out.card),
      w.unsettled_note ? h("p", { class: "tiny muted anv-unsettled-note", "data-unsettled": "1" }, w.unsettled_note) : null,
      h("div", { class: "grid g2 anv-lists" },
        bc.length ? h("div", null, h("h4", { title: w.by_class_tip || null }, w.by_class || "By outcome class"),
          tbl([{ label: "Class", get: x => clsLabel(cm, x.cls) },
            { label: "Deals", num: true, get: x => cnt(x.n) }, { label: `Mean ${d.x}`, num: true, get: x => nf(x.mean) },
            { label: `Median ${d.x}`, num: true, get: x => nf(x.p50) }], bc, { cls: "anv-short" })) : null,
        isNum(lv.smd) ? h("div", null, h("h4", { title: w.labelled_vs_none_tip || null }, w.labelled_vs_none || "Deals with an outcome against the others"),
          sumLine([["SMD", rr(lv.smd)], ["With an outcome", `${nf(lv.labelled_mean)} (${cnt(lv.labelled_n)})`], ["Without", `${nf(lv.none_mean)} (${cnt(lv.none_n)})`]])) : null)],
    csv: () => { const late = B.some(b => b && b.unsettled);
      return [["lo", "hi", "deals", "labelled", "labelled_share", "chosen", "chosen_share", "n", "mean", "p50", "pos_share",
        ...(late ? ["unsettled_deals", "unsettled_labelled", "unsettled_chosen", "unsettled_n"] : [])],
      ...B.map(b => [b.lo, b.hi, b.deals, b.labelled, b.labelled_share, b.chosen, b.chosen_share, b.n, b.mean, b.p50, b.pos_share,
        ...(late ? ["deals", "labelled", "chosen", "n"].map(k => (b.unsettled || {})[k]) : [])])]; },
  };
}
function binCatsHere(bins) {
  const tips = bins.map(b => `${fmtNum(b.lo, true)} – ${fmtNum(b.hi, true)}`);
  for (let p = 3; p <= 15; p++) {
    const f = v => !isNum(v) ? "—" : Math.abs(v) >= 1000 ? fmtNum(v, false, p) : String(+v.toPrecision(Math.max(p, 4)));
    const cats = bins.map(b => `${f(b.lo)}–${f(b.hi)}`);
    if (new Set(cats).size === cats.length && bins.every(b => b.lo === b.hi || f(b.lo) !== f(b.hi))) return { cats, tips };
  }
  return { cats: bins.map(b => `${fmtNum(b.lo, true)}–${fmtNum(b.hi, true)}`), tips };
}

const MSORT = new Map();
const MENU_PAGE = 50;

export async function renderMenus(box, ctx) {
  prep(box, ctx);
  const gone = missingCard(ctx, "menus");
  if (gone) { put(box, gone); return; }
  const plots = plotSet(ctx), refine = refiner(ctx);
  const head = h("div", { class: "card anv-mhead" }), top = h("div", { class: "grid g2 anv-plots" }), low = h("div", { class: "grid g2 anv-plots" });
  const tableSlot = h("div"), cycSlot = h("div");
  const waitEl = h("div", { class: "anv-waitslot" }, loading());
  put(box, head, top, low, tableSlot, cycSlot);
  put(head, h("h3", null, viewLabel(ctx, "menus", "Menus")), waitEl);
  const onMenus = (ctx.state.table || "menus") === "menus";
  const filtered = onMenus && scopeF(ctx).length > 0;
  const path = withQ(`${base(ctx)}/menus`, onMenus ? fq(scopeF(ctx)) : "");
  let topFrom = null, topP = [], lowP = null;
  job(ctx, null, path, d => { put(waitEl); drawHead(d); drawTop(d); drawLow(d); drawTable(d); drawCycles(d); refocus(ctx); },
    { line: waitEl, onState: d => { drawHead(d); if (!filtered) drawTop(d); }, onError: e => put(waitEl, errBanner(e)) });

  function drawHead(d) {
    const w = d.words || {}, st = d.stats || {}, M = st.menus || [];
    const from = filtered ? w.filtered || (!d.profile && w.profile_label) || "Every chart and the table follow the filters — computed over the rows they match."
      : d.profile ? w.profile_label : w.profile_none;
    const fw = filtered ? filterWords(ctx, w) : "";
    const said = !!from && scopeF(ctx).every(([c]) => String(from).includes(c));
    const P = !filtered && d.profile ? d.profile.points || [] : [];
    const perRow = st.per === "row";
    const own = M.length ? [total(M, m => m.labelled), total(M, m => perRow ? m.rows : m.keys), perRow ? "rows" : "deals"]
      : P.length && P.every(profDeals) ? [total(P, m => dealSum(m.deals) - (m.deals.none || 0)), total(P, m => dealSum(m.deals)), "deals"]
      : P.length ? [total(P, m => (m.observed || 0) + (m.calculated || 0) + (m.speculated || 0) + (m.ours || 0) + (m.unstated || 0)), total(P, m => m.rows), "rows"] : null;
    keepFocus(ctx, head, () => put(head, h("div", { class: "row spread anv-rhead" }, h("h3", null, w.title || viewLabel(ctx, "menus", "Menus")), copyApiBtn(ctx, d)),
      h("p", { class: "small dim" }, w.intro),
      fw && !said ? h("div", { class: "small dim anv-scope anv-fw" }, fw) : null,
      from ? h("div", { class: "small muted anv-from" }, from) : null,
      st.truncated ? h("div", { class: "small gold" }, fill(w.truncated, { n: int((st.menus || []).length), total: int(st.total_menus) })) : null,
      staleNote(d), outcomeNote(ctx, d, w, own), waitEl));
  }
  const pointsOf = d => {
    const P = !filtered && d.profile && d.profile.points ? [...d.profile.points] : null;
    if (P) return P.sort((a, b) => a.T - b.T);
    const S = (d.stats || {}).menus;
    return S && S.length ? S.map(m => ({ ...m, ...(m.classes || {}) })).sort((a, b) => a.T - b.T) : null;
  };
  const pickMenu = list => c => {
    const it = (c.items || [])[0], m = it && list[it.i];
    if (m && m.menu !== undefined && m.menu !== null) drill(ctx, [["menu", "eq", fmtId(m.menu)]], "menus");
  };
  function drawTop(d) {
    const w = d.words || {}, P = pointsOf(d);
    if (!P) { if (filtered) { for (const q of topP) q.destroy(); topP = []; topFrom = null; put(top); } return; }
    const prof = !filtered && !!(d.profile && d.profile.points);
    if (prof ? topFrom === "profile" : topFrom === d) return;
    for (const q of topP) q.destroy();
    topFrom = prof ? "profile" : d;
    const cols = w.columns || {}, xl = tAxis(ctx);
    const hasRows = P.some(m => isNum(m.rows) || isNum(m.keys)), hasCls = prof || P.some(m => m.classes && typeof m.classes === "object");
    const byDeal = prof && P.every(profDeals);
    const per = prof ? (byDeal ? "deal" : "row") : (d.stats || {}).per || "deal";
    const unitW = per === "deal" ? cols.keys || "Deals" : cols.rows || "Rows";
    const bands = bandsOf(d.unsettled, P);
    const rows = hasRows ? chartCard(plots, w.rows, null, { label: w.rows, height: 220, link: "menus", pickHint: PICK, x: { type: "num", label: xl }, y: { label: cols.rows, zero: true }, xBands: bands,
      series: [{ id: "rows", label: cols.rows || "Rows", kind: "line", color: SER.rows, dash: MEDIAN_DASH, data: P.map(m => [m.T, m.rows]) },
        { id: "keys", label: cols.keys || "Deals", kind: "line", color: SER.deals, data: P.map(m => [m.T, m.keys]) }], onPick: pickMenu(P) }) : null;
    const merged = prof && Array.isArray(w.parts) && w.parts.length;
    const parts = (merged ? w.parts : [...classMap(ctx, w).values()]).map(pt => ({ id: pt.id, label: pt.label, color: pt.var, tip: pt.tip,
      data: P.map(m => { const c = byDeal ? m.deals : m;
        return [m.T, merged && pt.id === "observed" ? (c.observed || 0) + (c.calculated || 0) : c[pt.id] || 0]; }) }))
      .filter(pt => pt.data.some(q => q[1] > 0));
    const title = classTitle(w, "Outcomes by class per menu") + (prof ? "" : ` (${perWord(ctx, w, per)})`);
    const cls = hasCls ? chartCard(plots, title, null, { label: title, height: 220, link: "menus", pickHint: PICK, x: { type: "num", label: xl },
      y: { label: unitW }, stack: { parts, allowShare: true }, onPick: pickMenu(P), xBands: bands },
    lagNote(ctx, w, (d.stats || {}).menus)) : null;
    topP = [rows, cls].filter(Boolean).map(x => x.p);
    put(top, rows && rows.card, cls && cls.card);
  }
  function drawLow(d) {
    const w = d.words || {}, st = d.stats;
    if (!st || !(st.menus || []).length) { put(low); return; }
    const S = [...st.menus].sort((a, b) => a.T - b.T), cols = w.columns || {}, xl = tAxis(ctx);
    const per = st.per ? ` (${perWord(ctx, w, st.per)})` : "";
    const home = { min: S[0].T, max: S[S.length - 1].T };
    const bands = bandsOf(d.unsettled, S);
    const cfgs = a => {
      const L = [...a.menus].sort((x, y) => x.T - y.T), pk = pickMenu(L);
      return {
        prices: { label: w.prices, height: 220, link: "menus", pickHint: PICK, x: { type: "num", label: xl, ...home }, y: { label: cols.price }, xBands: bands,
          series: [{ id: "price", label: cols.price || "Price", kind: "line", color: SER.price, data: L.map(m => [m.T, m.price_p50]) },
            { id: "cost", label: cols.cost || "Cost", kind: "line", color: SER.cost, data: L.map(m => [m.T, m.cost_p50]) }], onPick: pk, onView },
        taken: { label: w.taken, height: 220, link: "menus", pickHint: PICK, x: { type: "num", label: xl, ...home }, y: { label: cols.keys, zero: true }, xBands: bands,
          series: [...(a.chosen_recorded !== false ? [{ id: "taken", label: cols.taken || "Taken", kind: "line", color: SER.taken, dash: CHOSEN_DASH, data: L.map(m => [m.T, m.taken]) }] : []),
            { id: "lab", label: cols.labelled || "With an outcome", kind: "line", color: SER.labelled, data: L.map(m => [m.T, m.labelled]) }], onPick: pk, onView },
        profit: { label: w.profit, height: 220, link: "menus", pickHint: PICK, x: { type: "num", label: xl, ...home }, y: { label: cols.profit }, xBands: bands,
          series: [{ id: "profit", label: cols.profit || "Profit", kind: "bars", color: SER.profit, neg: SER.neg, data: L.map(m => [m.T, m.profit_sum]) }], onPick: pk, onView },
      };
    };
    function onView(v) {
      if (!st.truncated) return;
      refine(v.zoomed ? withQ(path, query([["lo", v.x0], ["hi", v.x1]])) : null, a2 => {
        const s2 = a2 ? a2.stats : st;
        if (!s2 || !(s2.menus || []).length || !lowP) return;
        const c = cfgs(s2);
        lowP.prices.update(c.prices, { keepView: true }); lowP.taken.update(c.taken, { keepView: true }); lowP.profit.update(c.profit, { keepView: true });
      });
    }
    const c = cfgs(st);
    if (lowP) for (const q of Object.values(lowP)) q.destroy();
    const a = chartCard(plots, w.prices, null, c.prices), b = chartCard(plots, `${w.taken}${per}`, null, c.taken,
      st.chosen_recorded === false ? h("p", { class: "tiny muted", title: w.not_recorded_tip || null }, `${cols.taken || "Taken"}: ${w.not_recorded}`) : null);
    const p = chartCard(plots, `${w.profit}${per}`, null, c.profit);
    lowP = { prices: a.p, taken: b.p, profit: p.p };
    put(low, a.card, b.card, p.card);
  }
  function drawTable(d) {
    const w = d.words || {}, cols = w.columns || {}, st = d.stats;
    const L = st && st.menus ? st.menus : pointsOf(d);
    if (!L || !L.length) {
      put(tableSlot, d.profile || st ? null : emptyEl(ctx, w.title || viewLabel(ctx, "menus", "Menus"), w.profile_none));
      return;
    }
    const S = MSORT.get(ctx.bid) || { key: "T", desc: true, off: 0 };
    const val = (m, k) => k === "menu" ? (isFinite(+m.menu) ? +m.menu : String(m.menu)) : m[k];
    const sorted = [...L].sort((a, b) => {
      const x = val(a, S.key), y = val(b, S.key);
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      const r = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return S.desc ? -r : r;
    });
    const off = Math.min(S.off, Math.max(0, Math.floor((sorted.length - 1) / MENU_PAGE) * MENU_PAGE));
    const page = sorted.slice(off, off + MENU_PAGE);
    const set = (patch) => { MSORT.set(ctx.bid, { ...S, ...patch }); drawTable(d); };
    const sort = { key: S.key, desc: S.desc, fk: "msort", set: k => set({ key: k, desc: k === S.key ? !S.desc : true, off: 0 }) };
    const notRec = st && st.chosen_recorded === false;
    const open = m => { const u = safeUrl(`${d.explore || ""}${enc(fmtId(m.menu))}`, { hash: true });
      return u ? h("a", { class: "btn sm", href: u, tip: w.open_tip || null, "data-fk": `open-${fmtId(m.menu)}` }, w.open || "Open") : null; };
    const tcols = [
      { label: cols.menu || "Menu", sort: "menu", get: m => h("span", { class: "mono" }, fmtId(m.menu)) },
      { label: cols.T || "T", num: true, sort: "T", get: m => m.unsettled ? [fmtId(m.T), unsettledChip(m, d.unsettled, { small: true })] : fmtId(m.T) },
      { label: cols.rows || "Rows", num: true, sort: "rows", get: m => cnt(m.rows) },
      { label: cols.keys || "Deals", num: true, sort: "keys", get: m => cnt(m.keys) },
      ...(st ? [
        { label: cols.taken || "Taken", num: true, sort: "taken", tip: notRec ? w.not_recorded_tip : null, get: m => notRec ? h("span", { class: "muted" }, w.not_recorded) : cnt(m.taken) },
        { label: cols.labelled || "With an outcome", num: true, sort: "labelled", get: m => cnt(m.labelled) },
        { label: cols.price || "Price", num: true, sort: "price_p50", get: m => nf(m.price_p50) },
        { label: cols.cost || "Cost", num: true, sort: "cost_p50", get: m => nf(m.cost_p50) },
        { label: cols.margin || "Margin", num: true, sort: "margin_p50", get: m => pct(m.margin_p50) },
        { label: cols.profit || "Profit", num: true, sort: "profit_sum", get: m => isNum(m.profit_sum) ? h("span", { class: signCls(m.profit_sum) }, nf(m.profit_sum)) : null },
      ] : []),
      { label: "", get: open },
    ];
    const late = !!(d.unsettled && d.unsettled.horizon);
    const csv = () => [[...tcols.filter(c => c.sort).map(c => c.label), ...(late ? [w.unsettled_column || "unsettled"] : [])],
      ...sorted.map(m => [...tcols.filter(c => c.sort).map(c => m[c.sort === "menu" ? "menu" : c.sort]), ...(late ? [m.unsettled ? 1 : 0] : [])])];
    keepFocus(ctx, tableSlot, () => put(tableSlot, h("div", { class: "card anv-mtable" },
      h("div", { class: "row spread anv-rhead" }, focusable(h("h3", { "data-fk": "mtable-h" }, w.title || "Menus")),
        csvBtn(`${stem("menus", ctx.bid)}.csv`, csv, "Download as CSV", "This table, every menu, as a CSV file")),
      tbl(tcols, page, { sort, rowCls: m => hatchClass(m) && "anv-unsettled" }), pager(off, MENU_PAGE, sorted.length, o => set({ off: o })))), ["next", "prev", "mtable-h"]);
  }
  function drawCycles(d) {
    const w = d.words || {}, C = d.cycles || [], cc = w.cycle_columns || {};
    if (!C.length) { put(cycSlot); return; }
    const link = c => { const u = safeUrl(`#/b/${ctx.bid}/menus?menu=${enc(String(c.id))}`, { hash: true });
      return u ? h("a", { href: u, title: w.cycles_tip || null, "data-fk": `cycle-${c.id}` }, `#${fmtId(c.seq)}`) : `#${fmtId(c.seq)}`; };
    put(cycSlot, h("div", { class: "card anv-cycles" }, h("h3", { title: w.cycles_tip || null }, w.cycles),
      tbl([{ label: cc.seq || "Menu", get: link }, { label: cc.status || "Status", get: c => c.label || c.status },
        { label: cc.created_at || "Opened", get: c => isNum(c.created_at) ? when(c.created_at) : raw(c.created_at) },
        { label: cc.closed_at || "Closed", get: c => isNum(c.closed_at) ? when(c.closed_at) : raw(c.closed_at) },
        { label: cc.rows || "Rows", num: true, get: c => cnt(c.rows) }, { label: cc.keys || "Offers", num: true, get: c => cnt(c.keys) },
        { label: cc.fit || "Fit", get: c => raw(c.fit_id) }, { label: cc.trade || "Portfolio", get: c => raw(c.trade_id) }], [...C].reverse())));
  }
}

export async function renderSales(box, ctx) {
  prep(box, ctx);
  const none = noTables(ctx);
  if (none) { put(box, none); return; }
  const plots = plotSet(ctx), refine = refiner(ctx);
  const profitPlots = plotSet(ctx);
  let profitSig = null;
  const P0 = ctx.state.params || {};
  let by = listOf(P0.lanes), per = P0.lanes_per === "row" ? "row" : "deal", handle = null;
  const head = h("div", { class: "card anv-shead" }), sales = h("div", { class: "anv-stack" }), labels = h("div", { class: "anv-stack" });
  const profits = h("div", { class: "anv-profitability" });
  const waitEl = h("div", { class: "anv-waitslot" }, loading());
  put(box, head, profits, sales, labels);
  put(head, h("h3", null, viewLabel(ctx, "sales", "Sales lanes")), waitEl);
  ctx.life.on(() => { if (handle) handle.stop(); });
  const pathOf = () => withQ(`${base(ctx)}/sales`, query([["by", by.join(",")], ["per", per]]));
  const save = () => ctx.setState({ params: { ...(ctx.state.params || {}), lanes: by.join(","), lanes_per: per } });
  function load() {
    if (handle) handle.stop();
    put(waitEl, loading());
    handle = job(ctx, null, pathOf(), draw, { line: waitEl, onState: d => drawProfits(d.profitability),
      onError: e => put(waitEl, errBanner(e)) });
  }
  function drawProfits(data) {
    if (!data) return;
    const sig = JSON.stringify(data);
    if (sig === profitSig) return;
    profitSig = sig;
    profitPlots.clear();
    const p = profitabilityCharts(data, { tUnit: ((ctx.overview || {}).business || {}).t_unit,
      addPlot: (root, cfg) => profitPlots.add(root, cfg), link: `history-profit-${ctx.bid}` });
    put(profits, p.el);
    p.draw();
  }
  function draw(d) {
    put(waitEl);
    plots.clear();
    const w = d.words || {}, s = d.sales, l = d.labels, pw = perOf(ctx, w);
    if (s && Array.isArray(s.by)) by = s.by;
    const dims = (s && s.dims_available) || [];
    const toggle = col => {
      by = by.includes(col) ? (by.length > 1 ? by.filter(c => c !== col) : by) : by.length >= 2 ? [by[0], col] : [...by, col];
      save(); load();
    };
    keepFocus(ctx, head, () => put(head, h("div", { class: "row spread anv-rhead" }, h("h3", null, w.title || viewLabel(ctx, "sales", "Sales lanes")), copyApiBtn(ctx, d)),
      h("p", { class: "small dim" }, w.intro), staleNote(d),
      h("div", { class: "hx-tools anv-dims" },
        dims.length ? h("div", { class: "hx-grp" }, h("span", { class: "hx-lab", title: w.dims_tip || null }, w.dims || "Split by"),
          h("span", { class: "row anv-chips" }, dims.map(x => chip(x.column, by.includes(x.column), `${w.dims_tip || ""} — ${x.column}: ${int(x.values)} values`.replace(/^ — /, ""),
            () => toggle(x.column), `dim-${x.column}`)))) : null,
        l ? h("div", { class: "hx-grp" }, h("span", { class: "hx-lab" }, labelsTitle(w)),
          seg([["deal", pw.deal, pw.tip], ["row", pw.row, pw.tip]], per, v => { per = v; save(); load(); }, pw.tip, "per")) : null),
      waitEl));
    keepFocus(ctx, sales, () => drawSales(d, w, s));
    keepFocus(ctx, labels, () => drawLabels(d, w, l));
    drawProfits(d.profitability);
    refocus(ctx);
  }
  const labelsTitle = w => w.labels || "Outcome lanes";
  function drawSales(d, w, s) {
    const cols = w.columns || {};
    if (!s) { put(sales, emptyEl(ctx, w.lanes || "Sales lanes", w.none_sales)); return; }
    const L = s.lanes || [], dimsBy = s.by || by;
    const lo = Math.min(...L.map(x => x.price_p10).filter(isNum)), hi = Math.max(...L.map(x => x.price_p90).filter(isNum));
    const laneF = x => (Array.isArray(x.lane) ? x.lane : []).map((v, j) => dimsBy[j] ? (v === null || v === undefined ? [dimsBy[j], "null", ""] : [dimsBy[j], "eq", String(v)]) : null).filter(Boolean);
    const isOther = x => !Array.isArray(x.lane) || isNum(x.other) || x.other === true;
    const go = x => { if (!isOther(x)) ctx.openRows(laneF(x), "sales"); };
    const ser = s.series || {}, T = ser.t || [];
    const home = T.length ? { min: Math.min(...T), max: Math.max(...T) } : {};
    const laneColor = new Map(L.map((x, k) => [x.label, isOther(x) ? "--ink3" : qualAt(k)]));
    const partsOf = (a, key) => ((a || {}).parts || []).map((pt, k) => ({ id: `l${k}`, label: pt.lane, color: laneColor.get(pt.lane) || (pt.lane === "other" ? "--ink3" : qualAt(L.length + k)),
      data: (a.t || []).map((t, i) => [t, (pt[key] || [])[i]]).filter(q => isNum(q[1])) }));
    const laneOfLabel = new Map(L.map(x => [x.label, x]));
    const pick = c => {
      const its = (c.items || []).filter(it => isNum(it.value) && it.value > 0);
      const lane = its.length === 1 ? laneOfLabel.get(its[0].series.label) : null;
      if (!isNum(c.x)) return;
      if (!ser.exact && !lane) return;
      ctx.openRows([...(ser.exact ? [["T", "eq", String(c.x)]] : []), ...(lane && !isOther(lane) ? laneF(lane) : [])], "sales");
    };
    let pu = null, pr = null;
    const cfg = (a, key, title) => ({ label: title, height: 240, link: "sales", pickHint: PICK, x: { type: "num", label: tAxis(ctx), ...home },
      y: { label: key === "units" ? cols.units : cols.revenue }, stack: { parts: partsOf(a, key), allowShare: true }, onPick: pick,
      onView: ser.exact ? null : v => refine(v.zoomed ? withQ(pathOf(), query([["lo", v.x0], ["hi", v.x1], ["part", "sales"]])) : null, a2 => {
        const S2 = a2 && a2.sales ? a2.sales.series : ser;
        if (pu) pu.update(cfg(S2, "units", w.units), { keepView: true });
        if (pr) pr.update(cfg(S2, "revenue", w.revenue), { keepView: true });
      }) });
    const u = chartCard(plots, w.units, null, cfg(ser, "units", w.units)), r = chartCard(plots, w.revenue, null, cfg(ser, "revenue", w.revenue));
    pu = u.p; pr = r.p;
    const box5 = x => boxPlot(x, lo, hi);
    const name = x => isOther(x) ? x.label : x.lane.map(v => v === null || v === undefined || v === "" ? BLANK : raw(v)).join(" · ");
    put(sales, h("div", { class: "card anv-lanes" }, h("div", { class: "row spread anv-rhead" }, h("h3", null, w.lanes || "Sales lanes"),
      csvBtn(`${stem("sales-lanes", ...dimsBy)}.csv`, () => [["lane", "rows", "keys", "units", "revenue", "price_mean", "price_p10", "price_p25", "price_p50", "price_p75", "price_p90", "T_first", "T_last"],
        ...L.map(x => [x.label, x.rows, x.keys, x.units, x.revenue, x.price_mean, x.price_p10, x.price_p25, x.price_p50, x.price_p75, x.price_p90, x.T_first, x.T_last])], "Download as CSV", "The lanes as a CSV file",
        "csv-lanes")),
    tbl([{ label: cols.lane || "Lane", get: x => h("span", { class: "anv-lane" }, h("i", { class: "anv-dot", style: { background: paint(laneColor.get(x.label)) } }), name(x)) },
      { label: cols.rows || "Rows", num: true, get: x => cnt(x.rows) }, { label: cols.keys || "Keys", num: true, get: x => cnt(x.keys) },
      { label: cols.units || "Units", num: true, get: x => nf(x.units) }, { label: cols.revenue || "Revenue", num: true, get: x => nf(x.revenue) },
      { label: cols.price || "Price", get: box5 },
      { label: cols.T || "T", num: true, get: x => isNum(x.T_first) ? `${fmtId(x.T_first)} … ${fmtId(x.T_last)}` : null },
      { label: "", get: (x, i) => isOther(x) ? null : h("button", { type: "button", class: "btn sm ghost", tip: ROWS_TIP, "data-fk": `lane-${i}`, onclick: () => go(x) }, "Rows ›") }], L, { cls: "anv-short" }),
    isNum(s.lanes_total) && s.lanes_total > L.length ? h("p", { class: "tiny muted" }, `${int(L.length)} of ${int(s.lanes_total)} lanes`) : null),
    h("div", { class: "grid g2 anv-plots" }, u.card, r.card));
  }
  function drawLabels(d, w, l) {
    const cols = w.columns || {};
    if (!l) { put(labels, emptyEl(ctx, labelsTitle(w), w.none_labels)); return; }
    const L = l.lanes || [], dims = l.dims || ["label_source", "label_method"];
    const cw = classMap(ctx, w);
    const laneF = x => (x.lane || []).map((v, j) => dims[j] ? (v === null || v === undefined ? [dims[j], "null", ""] : [dims[j], "eq", String(v)]) : null).filter(Boolean);
    const blankLane = x => Array.isArray(x.lane) && x.lane.length > 0 && x.lane.every(v => v === null || v === undefined || v === "");
    const laneName = x => !Array.isArray(x.lane) ? String(x.label ?? "") : blankLane(x) ? `No outcome (blank ${dims.join(" · ")})`
      : x.lane.map(v => v === null || v === undefined || v === "" ? BLANK : raw(v)).join(" · ");
    const ser = l.series || {}, T = ser.t || [];
    const parts = (ser.parts || []).map(pt => { const c = cw.get(pt.cls) || {}; return { id: pt.cls, label: c.label || pt.cls, tip: c.tip,
      color: c.var || "--ink3", data: T.map((t, i) => [t, (pt.rows || [])[i]]).filter(q => isNum(q[1])) }; }).filter(pt => pt.data.some(q => q[1] > 0));
    const title = classTitle(w, "Outcomes by class per T");
    const unitW = l.per === "deal" ? cols.deals || "Deals" : cols.rows || "Rows";
    const KNOWN = "observed,calculated,speculated,ours";
    const pick = c => {
      if (!isNum(c.x) || !ser.exact) return;
      const its = (c.items || []).filter(it => isNum(it.value) && it.value > 0);
      const one = its.length === 1 ? its[0].series.id : null;
      const cls = one === "none" ? [["profit", "null", ""]] : one === "unstated" ? [["label_source", "nin", KNOWN], ["profit", "notnull", ""]]
        : one ? [["label_source", "eq", one], ["profit", "notnull", ""]] : [];
      ctx.openRows([["T", "eq", String(c.x)], ...cls], "menus");
    };
    const ch = chartCard(plots, `${title}${l.per ? ` (${perWord(ctx, w, l.per)})` : ""}`, null,
      { label: title, height: 240, pickHint: PICK, x: { type: "num", label: tAxis(ctx) }, y: { label: unitW }, stack: { parts, allowShare: true }, onPick: pick,
        xBands: seriesBandsOf(d, ser) },
      lagNote(ctx, w));
    const notRec = l.chosen_recorded === false;
    const laneVar = x => { const src = (x.lane || [])[0]; return (cw.get(src) || {}).var || (src === null || src === undefined ? "--lb-none" : (cw.get("unstated") || {}).var || "--lb-unstated"); };
    const bn = outcomeNote(ctx, d, { ...w, bias: w.bias || w.biased || w.blank }, [total(L, x => x.labelled), total(L, x => x.rows), l.per === "row" ? "rows" : "deals"]);
    const posW = cols.pos && cols.pos !== "Positive" ? cols.pos : `Share with ${l.y || "profit"} > 0`;
    const lateCol = w.unsettled_lane_column && typeof w.unsettled_lane_column === "object" ? w.unsettled_lane_column : null;
    const late = L.some(x => x && x.unsettled);
    put(labels, h("div", { class: "card anv-lanes" }, h("div", { class: "row spread anv-rhead" }, h("h3", null, labelsTitle(w)),
      csvBtn(`${stem("outcome-lanes")}.csv`, () => [["lane", l.per === "deal" ? "deals" : "rows", "labelled", "profit_sum", "profit_mean", "profit_p50", "pos_share", "chosen",
        ...(late ? [l.per === "deal" ? "unsettled_deals" : "unsettled_rows", "unsettled_labelled", "unsettled_chosen"] : [])],
        ...L.map(x => [laneName(x), x.rows, x.labelled, x.profit_sum, x.profit_mean, x.profit_p50, x.pos_share, x.chosen,
          ...(late ? ["rows", "labelled", "chosen"].map(k => (x.unsettled || {})[k]) : [])])], "Download as CSV", "The outcome lanes as a CSV file",
      "csv-outcomes")),
    tbl([{ label: cols.lane || "Lane", get: x => h("span", { class: "anv-lane" }, h("i", { class: "anv-dot", style: { background: paint(laneVar(x)) } }), laneName(x)) },
      { label: unitW, num: true, tip: l.per ? perOf(ctx, w).tip : null, get: x => cnt(x.rows) },
      { label: cols.labelled || "With an outcome", num: true, get: x => cnt(x.labelled) },
      { label: cols.profit || "Profit", num: true, get: x => isNum(x.profit_sum) ? h("span", { class: signCls(x.profit_sum) }, nf(x.profit_sum)) : null },
      { label: "Mean", num: true, get: x => nf(x.profit_mean) }, { label: "Median", num: true, get: x => nf(x.profit_p50) },
      { label: posW, num: true, tip: "Of the lane's outcomes, the share above 0", get: x => pct(x.pos_share) },
      { label: cols.chosen || "Chosen", num: true, get: x => notRec ? h("span", { class: "muted" }, "—") : cnt(x.chosen) },
      ...(lateCol ? [{ label: lateCol.label, tip: lateCol.tip || null, num: true, cls: "muted", get: x => (x.unsettled ? cnt(x.unsettled.rows) : null) }] : []),
      { label: "", get: (x, i) => h("button", { type: "button", class: "btn sm ghost", tip: ROWS_TIP, "data-fk": `olane-${i}`, onclick: () => ctx.openRows(laneF(x), "menus") }, "Rows ›") }], L, { cls: "anv-short" }),
    bn,
    w.unsettled_lanes ? h("p", { class: "tiny muted anv-unsettled-note", "data-unsettled": "1" }, w.unsettled_lanes) : null),
    h("div", { class: "anv-plots" }, ch.card));
  }
  load();
}

const GROUP_TIP = "The deals that share this value of {column}, menu by menu";
function groupTip(w, g, col) {
  const t = String(w.group_tip || "");
  if (!t || t.includes("{column}")) return fill(t || GROUP_TIP, { column: col });
  const asked = g && g.column ? String(g.column) : "";
  if (!asked || asked === col || !t.includes(asked)) return t;
  const esc = asked.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const at = [...t.matchAll(new RegExp(`(^|[^\\w])${esc}(?![\\w])`, "g"))];
  return at.length === 1 ? t.slice(0, at[0].index + at[0][1].length) + col + t.slice(at[0].index + at[0][0].length) : fill(GROUP_TIP, { column: col });
}

function boxPlot(x, lo, hi) {
  if (!isNum(x.price_p50) || !(hi > lo)) return null;
  const W = 120, H = 16, X = v => isNum(v) ? 2 + (W - 4) * (v - lo) / (hi - lo) : null;
  const s = svg("svg", { class: "anv-boxp", viewBox: `0 0 ${W} ${H}`, width: String(W), height: String(H), "aria-hidden": "true" });
  const a = X(x.price_p10), b = X(x.price_p90), q1 = X(x.price_p25), q3 = X(x.price_p75), m = X(x.price_p50);
  if (a !== null && b !== null) svg("line", { class: "wh", x1: a, x2: b, y1: H / 2, y2: H / 2 }, s);
  if (q1 !== null && q3 !== null) svg("rect", { class: "bx", x: q1, y: 3, width: Math.max(1, q3 - q1), height: H - 6, rx: 1.5 }, s);
  if (m !== null) svg("line", { class: "md", x1: m, x2: m, y1: 2, y2: H - 2 }, s);
  const text = `10%: ${nf(x.price_p10)} · 25%: ${nf(x.price_p25)} · median: ${nf(x.price_p50)} · 75%: ${nf(x.price_p75)} · 90%: ${nf(x.price_p90)}`;
  return h("span", { class: "anv-boxw", title: text, role: "img", "aria-label": text }, s, h("span", { class: "tiny muted" }, fmtNum(+x.price_p50.toPrecision(3))));
}

export async function renderItem(box, ctx) {
  prep(box, ctx);
  const none = noTables(ctx);
  if (none) { put(box, none); return; }
  const plots = plotSet(ctx);
  let words = {}, shandle = null, ihandle = null, curKey = ctx.state.key || null, lastQ = "";
  let folded = !!curKey, nSugg = 0, toDeal = false, autoFor = null;
  ctx.life.on(() => { if (shandle) shandle.stop(); if (ihandle) ihandle.stop(); });
  const input = h("input", { type: "search", class: "anv-q", autocomplete: "off", spellcheck: "false", "aria-label": "Search a key or a title",
    tip: "At least 2 characters for the catalogue; press Enter to search the menus' keys", "data-fk": "item-q" });
  const menusBtn = h("button", { type: "button", class: "btn sm", tip: "Look for the text in the keys of data/menus", "data-fk": "item-menus",
    onclick: () => find(input.value.trim(), true) }, "Search the menus' keys");
  const SUGG_ID = `anv-sugg-${++SEQ}`;
  const note = h("div", { class: "small muted anv-note" }), sugg = h("div", { class: "anv-sugg", id: SUGG_ID }), detail = h("div", { class: "anv-detail" });
  const fold = h("button", { type: "button", class: "btn sm ghost anv-fold", "aria-controls": SUGG_ID, "data-fk": "fold",
    tip: "Show or hide the list of keys to pick from", onclick: () => { folded = !folded; syncFold(); } });
  const swait = h("div", { class: "anv-waitslot" });
  const intro = h("p", { class: "small dim" }), title = h("h3", null, viewLabel(ctx, "item", "Item history"));
  put(box, h("div", { class: "card anv-search" }, title, intro,
    h("div", { class: "row anv-qrow" }, input, menusBtn), swait, note, fold, sugg), detail);
  function syncFold() {
    const can = !!curKey && nSugg > 0;
    fold.hidden = !can;
    sugg.hidden = can && folded;
    fold.setAttribute("aria-expanded", sugg.hidden ? "false" : "true");
    setText(fold, sugg.hidden ? `Show the suggestions (${int(nSugg)}) ▾` : "Hide the suggestions ▴");
  }
  const later = debounce(q => { if (!dead(ctx) && q === input.value.trim() && q !== lastQ) find(q, false); }, 600);
  input.addEventListener("input", () => {
    if (folded) { folded = false; syncFold(); }
    const q = input.value.trim();
    if (q === lastQ) return;
    if (!q) { find("", false); return; }
    if (q.length >= 2) later(q);
    else put(note, fill(words.short || "Type at least {n} characters.", { n: 2 }));
  });
  input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); folded = false; find(input.value.trim(), true); } });

  let named = false;
  function applyWords(w, items = false) {
    words = { ...words, ...w };
    const sw2 = w.search && typeof w.search === "object" ? w.search : w;
    if (sw2.placeholder) input.placeholder = sw2.placeholder;
    if (sw2.tip && typeof sw2.tip === "string") { input.title = sw2.tip; input.dataset.tip = sw2.tip; }
    const mb = w.menus_button || w.search_menus, mt = w.menus_tip || w.search_menus_tip;
    if (mb) setText(menusBtn, mb);
    if (mt) { menusBtn.title = mt; menusBtn.dataset.tip = mt; }
    if (items && (w.title || w.intro)) named = true;
    if (items || !named) {
      if (w.title) setText(title, w.title);
      if (w.intro) intro.textContent = w.intro;
    }
  }
  function find(q, menus) {
    lastQ = q;
    if (shandle) shandle.stop();
    put(note);
    put(swait, working(null));
    shandle = job(ctx, null, withQ(`${base(ctx)}/items`, query([["q", q], ["limit", 20], ["menus", menus ? "1" : null]])), d => { put(swait); drawSugg(d, q); },
      { line: swait, onError: e => put(swait, errBanner(e)) });
  }
  function drawSugg(d, q) {
    const dw = d.words || {};
    applyWords(dw, true);
    const w = words, src = w.sources || {}, I = d.items || [];
    const cur = I.filter(i => i.source === "current"), rest = I.filter(i => i.source !== "current");
    put(note, dw.note || (!I.length ? dw.empty || (q ? "No key matches." : null) : null),
      d.more && q ? h("span", null, " ", dw.more || "More keys match: type more to narrow them.") : null);
    const item = (i, under) => h("div", { role: "listitem" }, h("button", { type: "button", class: "anv-sug" + (i.key === curKey ? " on" : ""), "data-key": i.key,
      "data-fk": `sug-${i.key}`, "aria-current": i.key === curKey ? "true" : null, tip: i.title ? `${i.key} — ${i.title}` : i.key, onclick: () => open(i.key, null, null, { pick: true }) },
    h("span", { class: "mono anv-sk" }, i.key), i.title ? h("span", { class: "anv-st" }, i.title) : null,
    h("span", { class: "tiny muted anv-ss" }, [under ? null : src[i.source] || i.source, i.menu && i.menu !== "0" ? `menu ${fmtId(i.menu)}` : null,
      isNum(i.T) && i.T !== 0 ? `T ${fmtId(i.T)}` : null].filter(Boolean).join(" · "))));
    const group = (head, list, under) => {
      if (!list.length) return null;
      const hid = head ? `${SUGG_ID}-${++SEQ}` : null;
      return h("div", { class: "anv-sgroup" }, head ? h("div", { class: "hx-lab anv-sh", id: hid }, head) : null,
        h("div", { class: "anv-slist", role: "list", "aria-labelledby": hid, "aria-label": hid ? null : "Keys" }, list.map(i => item(i, under))));
    };
    nSugg = I.length;
    keepFocus(ctx, sugg, () => put(sugg, group(cur.length ? w.current_first || "Today's menu" : null, cur, true), group(cur.length && rest.length && q ? q : null, rest, false)));
    syncFold();
    refocus(ctx);
  }
  function open(key, group = null, gt = null, o = {}) {
    const keep = !!o.keep && !!detail.querySelector(".anv-gwait");
    const fk = keep ? focusKey(ctx, detail) : null;
    curKey = key;
    toDeal = !!o.pick;
    for (const b of sugg.querySelectorAll(".anv-sug")) { b.classList.toggle("on", b.dataset.key === key); b.setAttribute("aria-current", b.dataset.key === key ? "true" : "false"); }
    ctx.setState({ key, group: group || null });
    if (ihandle) ihandle.stop();
    let slot;
    if (keep) {
      slot = detail.querySelector(".anv-gwait");
      put(slot, working(null));
    } else {
      plots.clear();
      put(detail, h("div", { class: "card" }, loading()));
      slot = detail.firstChild;
    }
    ihandle = job(ctx, slot, withQ(`${base(ctx)}/item`, query([["key", key], ["group", group], ["group_table", gt]])), d => {
      drawItem(d);
      if (fk) restoreFocus(ctx, detail, fk, detail.querySelector(".anv-group h3"));
    });
  }
  function drawItem(d) {
    const w = d.words || {};
    applyWords(w);
    const hadFocus = toDeal && lost(sugg);
    if (toDeal) folded = true;
    syncFold();
    plots.clear();
    const M = d.menus, C = d.current, S = d.sales, K = d.catalog;
    const at = (part, col) => part && part.rows && part.rows.length && (part.columns || []).includes(col) ? part.rows[0][part.columns.indexOf(col)] : null;
    const menu = at(M, "menu"), T = at(M, "T");
    const hl = d.history_link ? safeUrl(d.history_link, { hash: true }) : null;
    const capped = part => part && isNum(part.total) && part.total > (part.rows || []).length ? h("p", { class: "tiny muted" }, fill(w.capped, { n: int((part.rows || []).length) })) : null;
    const section = (title, part) => part && (part.rows || []).length ? [h("h4", null, title), rowsTbl(part, "anv-rows"), capped(part)] : null;
    const onToday = C && isNum(C.total) && C.total > 0;
    const nothing = !!w.not_found || d.found === false || (!(M && (M.rows || []).length) && !onToday && !(S && (S.rows || []).length) && !(K && (K.rows || []).length));
    const preds = d.predictions || [];
    const dealH = focusable(h("h3", { "data-fk": "deal-h" }, w.deal || "This deal (one menu)"));
    const deal = h("div", { class: "card anv-deal" },
      h("div", { class: "row spread anv-rhead" }, dealH,
        h("div", { class: "row anv-acts" }, hl ? h("a", { class: "btn sm", href: hl, tip: w.history || null, "data-fk": "history" }, w.history || "Open in the history explorer") : null,
          copyApiBtn(ctx, d))),
      h("div", { class: "anv-dealkey" }, h("span", { class: "mono" }, d.key),
        menu !== null ? h("span", { class: "small muted" }, ` · menu ${fmtId(menu)}`) : null, T !== null ? h("span", { class: "small muted" }, ` · T ${fmtId(T)}`) : null),
      staleNote(d),
      onToday || String(menu) === "0" ? h("p", { class: "small muted" }, w.reuse) : null,
      nothing ? h("p", { class: "muted anv-empty" }, w.not_found || "No row of this key in the tables.") : null,
      K && (K.rows || []).length ? [h("h4", null, w.catalog || "In the catalogue"), K.rows.length === 1 ? attrs(K) : rowsTbl(K, "anv-rows")] : null,
      section(w.options || "Its option rows", M), section(w.current || "On today's menu", C), section(w.sales || "Its sales-tape rows", S),
      nothing && !preds.length ? null : h("h4", null, w.predictions || "P34's predictions"),
      nothing && !preds.length ? null : preds.length ? tbl([{ label: "Fit", get: x => x.fit_label || raw(x.fit) }, { label: "qty", num: true, get: x => raw(x.qty) },
        { label: "profit", num: true, get: x => isNum(x.profit) ? h("span", { class: signCls(x.profit) }, nf(x.profit)) : null }], preds, { cls: "anv-short" })
        : h("p", { class: "small muted" }, w.predictions_none),
      d.line && d.lines ? [h("h4", null, d.lines.words.items_label), lineItemsTable(d.line, d.lines.words, (v, u) => isNum(v) ? nf(v) : null, null)] : null,
      d.line_menus && d.line_menus.length && d.lines ? [h("h4", null, d.lines.words.on_menus), h("p", { class: "small anv-lmenus" },
        d.line_menus.slice(0, 60).map((m, n) => [n ? " · " : "", h("a", { href: safeUrl(m.link, { hash: true }) || "#", tip: m.key }, `menu ${fmtId(m.menu)}`)]))] : null);
    const G = d.groups || [], g = d.group;
    const perT = x => isNum(x.per_t) ? x.per_t : isNum(x.keys) && isNum(x.t_count) && x.t_count > 0 ? x.keys / x.t_count : null;
    const broad = x => typeof x.category === "boolean" ? x.category : isNum(perT(x)) && perT(x) > 5;
    const own = G.filter(x => !broad(x)), wide = G.filter(broad);
    const ranked = G.some(x => x && "default" in x);
    const best = ranked ? own.find(x => x.default === true) || null : own[0] || null;
    const gtip = w.group_tip_none || (w.group_tip && !String(w.group_tip).includes("{column}") ? w.group_tip : null);
    const gintro = G.length && !own.length ? w.no_group || null : G.length && !g ? gtip : null;
    const gchip = x => chip(h("span", null, h("span", { class: "mono" }, x.column), " = ", x.value === null || x.value === undefined ? BLANK : fmtId(x.value),
      h("span", { class: "tiny muted" }, ` · ${int(x.keys)} deals${isNum(x.t_count) ? ` · ${int(x.t_count)} T` : ""}`)),
    !!g && g.column === x.column && (!g.table || g.table === x.table), x.tip || groupTip(w, g, x.column), () => open(d.key, x.column, x.table, { keep: true }),
    `group-${x.table || ""}-${x.column}`);
    const gcard = h("div", { class: "card anv-group" }, h("h3", { tabindex: "-1", "data-fk": "group-h" }, w.group || "Item over time"),
      gintro ? h("p", { class: "small muted anv-gintro" }, gintro) : null,
      own.length ? h("div", { class: "row anv-chips" }, own.map(gchip)) : null,
      wide.length ? [h("div", { class: "hx-lab anv-gbroad", title: w.categories_tip || "Many deals share each of these values in every T: a part of the market, not this item" },
        w.categories || "Broader groups (categories, not this item)"), h("div", { class: "row anv-chips" }, wide.map(gchip))] : null,
      !G.length ? h("p", { class: "muted" }, w.no_group) : null,
      h("div", { class: "anv-gwait" }));
    put(detail, deal, nothing && !G.length ? null : gcard);
    if (g) drawGroup(gcard, d, g, w);
    if (hadFocus) dealH.focus({ preventScroll: true });
    toDeal = false;
    refocus(ctx);
    if (!g && best && autoFor !== d.key) { autoFor = d.key; open(d.key, best.column, best.table, { keep: true }); }
  }
  function attrs(K) {
    const r = K.rows[0], cols = K.columns || [];
    return h("dl", { class: "anv-attrs" }, cols.map((c, j) => [h("dt", { class: "mono" }, c), h("dd", null, cellNode(r[j]) ?? h("span", { class: "muted" }, "—"))]));
  }
  function drawGroup(card, d, g, w) {
    const P = [...(g.points || [])].sort((a, b) => a.T - b.T), SS = [...(g.sales || [])].sort((a, b) => a.T - b.T);
    const xl = tAxis(ctx);
    const xsAll = [...P.map(p => p.T), ...SS.map(s => s.T)].filter(isNum);
    const home = xsAll.length ? { min: Math.min(...xsAll), max: Math.max(...xsAll) } : {};
    const pick = c => {
      const it = (c.items || [])[0], m = it && P[it.i];
      if (!m || m.menu === null || m.menu === undefined) return;
      ctx.openRows(g.table === "menus" ? [[g.column, "eq", String(g.value)], ["menu", "eq", fmtId(m.menu)]] : [["menu", "eq", fmtId(m.menu)]], "menus");
    };
    const base2 = (label, extra) => ({ label, height: 200, link: "item", pickHint: PICK, x: { type: "num", label: xl, ...home }, onPick: pick, ...extra });
    const a = chartCard(plots, "Cost and price", null, base2("Cost and price", { series: [
      { id: "cmin", label: "Lowest cost", kind: "line", color: SER.cost, data: P.map(p => [p.T, p.cost_min]) },
      { id: "cmean", label: "Mean cost", kind: "line", color: SER.cost, dash: MEDIAN_DASH, data: P.map(p => [p.T, p.cost_mean]) },
      { id: "price", label: "Mean price", kind: "line", color: SER.price, data: P.map(p => [p.T, p.price_mean]) }] }));
    const b = chartCard(plots, "Deals and chosen", null, base2("Deals and chosen", { series: [
      { id: "deals", label: "Deals", kind: "bars", color: SER.deals, opacity: COUNT_BARS, data: P.map(p => [p.T, p.deals]) },
      ...(g.chosen_recorded !== false ? [{ id: "chosen", label: "Chosen", kind: "line", color: SER.chosen, dash: CHOSEN_DASH, data: P.map(p => [p.T, p.chosen]) }] : []),
      { id: "lab", label: "With an outcome", kind: "line", color: SER.labelled, data: P.map(p => [p.T, p.labelled]) }] }));
    const c = chartCard(plots, "Profit", null, base2("Profit", { series: [
      { id: "profit", label: "Profit", kind: "bars", color: SER.profit, neg: SER.neg, data: P.map(p => [p.T, p.profit_sum]) }] }));
    const e = chartCard(plots, "Units sold", null, base2("Units sold", { onPick: null, series: [
      { id: "units", label: "Units", kind: "bars", color: SER.count, data: SS.map(s => [s.T, s.units]) }], empty: "No sale of these keys" }));
    card.appendChild(h("div", { class: "small muted anv-gline" }, h("span", { class: "mono" }, g.column),
      ` = ${g.value === null || g.value === undefined ? BLANK : fmtId(g.value)} · ${int(g.keys_used ?? g.keys)} of ${int(g.keys)} deals`,
      g.key_count_capped ? " (the newest ones)" : ""));
    card.appendChild(h("div", { class: "grid g2 anv-plots" }, a.card, b.card, c.card, e.card));
    card.appendChild(outcomeNote(ctx, null, { bias: w.bias || w.biased || w.blank }, [total(P, p => p.labelled), total(P, p => p.deals), "deals"]) || h("span"));
  }

  find("", false);
  if (curKey) open(curKey, ctx.state.group || null, null);
  else put(detail);
}
