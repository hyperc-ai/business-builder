import { h, svg, api, PAGE, stale, lifecycle, busy, failed, toast, modal, md, safeUrl, copyButton, copyText, stat,
  applyTip, isNum, int, onBus, popover, closePopover, debounce, clipWords } from "./core.js";
import { plot, fmtNum, fmtId, fmtCount, fmtShort, binCats, SERIES, QUAL, seriesColor, csvText, saveFile,
  stylesheet as plotSheet } from "./plot.js";
import { sheet } from "./sheet.js";
import { binBand } from "./unsettled.js";
const CSS_V = "1";

export function stylesheet() {
  if (typeof document === "undefined") return;
  for (const f of ["analyst.css", "analyst-views.css"]) {
    if (!document.querySelector(`link[href$="css/${f}"]`)) document.head.appendChild(h("link", { rel: "stylesheet", href: `static/css/${f}` }));
  }
  sheet("analyst", CSS_V);
  plotSheet();
}

const VIEWS = ["overview", "features", "rows", "tools", "menus", "sales", "item", "raw"];
const KNOWN = new Set(["view", "table", "rows", "f", "col", "tool", "key", "group", "menu", "path"]);
const VIEW_KEYS = { features: ["col"], tools: ["tool"], menus: ["menu"], item: ["key", "group"], raw: ["path"] };
const BAR = { features: "trf", rows: "trf", tools: "trf", menus: "f" };
const D2 = { tools: "renderTools", menus: "renderMenus", sales: "renderSales", item: "renderItem" };
const SCOPES = ["history", "task", "labelled", "sent", "all"];
const NOVALUE = new Set(["null", "notnull"]);
const QUOTED = new Set(["contains", "ncontains", "in", "nin"]);
const ORDER = { fail: 0, warn: 1, ok: 2, na: 3 };
const PAGE_SIZES = [25, 50, 100, 250, 500, 1000];
const RAW_PAGE = 100;
const CLASSES = [
  { id: "observed", label: "Observed", var: "--green" }, { id: "calculated", label: "Calculated", var: "--cyan" },
  { id: "speculated", label: "Speculated", var: "--lb-speculated" }, { id: "ours", label: "Ours", var: "--blue" },
  { id: "unstated", label: "Not classified yet", var: "--lb-unstated" }, { id: "none", label: "No outcome", var: "--lb-none" }];
const PER = { deal: "per deal", row: "per row" };
const UI = {
  views: "Views of this business's data",
  table: "Table", table_tip: "The table the views below read",
  scope: "Scope",
  filters: "Filters", add: "+ Add a filter", add_tip: "Keep only the rows where a column meets a condition",
  clear: "Clear", clear_tip: "Remove every filter",
  col: "Column…", col_tip: "The column this filter looks at", op_tip: "How the column is compared with the value",
  value: "value", value_tip: "The value to compare with (several: comma-separated) — Enter applies it",
  remove_tip: "Remove this filter",
  part_failed: "This part did not load — reload the page.",
  fresh: "The tables changed since this view was drawn.", refresh: "Refresh",
  refresh_tip: "Draw this view again from the tables as they are now",
  waiting: "Working…",
  copied: "Copied — the call names the app $APP: set it to this app's address.",
  copy_self: "The browser did not allow copying — the text below is selected: press Ctrl+C (⌘C).",
  close: "Close", close_tip: "Close this window",
  rows: "Rows", columns: "Columns", features: "Features", size: "Size", changed: "Changed", groups: "Row groups",
  folder: "Folder", files: "Files",
  raw_open: "Browse the raw files", raw_open_tip: "Open the Raw files view at the top of data/raw",
  meanings: "Where the meanings come from", related: "Elsewhere in this business", notes: "Notes",
  pick: "Click a bar to open its rows", pick_t: "Click to open the rows of this T",
  below_above: (a, b) => `${int(a)} rows below the bins · ${int(b)} above`,
  history: "History", task: "Task rows", rows_word: "Rows", band: "10–90%", median: "Median", mean: "Mean",
  values: "Values", values_of: n => `of ${fmtCount(n)} rows`, infinite: "Infinite (±∞)",
  infinite_tip: n => `${fmtCount(n)} values are +∞ or −∞: left out of every statistic and plot here (P34 cannot use them)`,
  not_on_task: "not on these rows", top_of: "top:", top_tip: (v, n) => `Most frequent value: ${v}${isNum(n) ? ` (${fmtCount(n)} rows)` : ""}`,
  outcome_of: (n, of, unit) => `${fmtCount(n)} of ${fmtCount(of)} ${unit || "deals"} carry an outcome`,
  no_match: "No row matches this scope and these filters.",
  task_elsewhere: "Today's task rows are in data/current_menu, not in the menus history.",
  task_open: "Open the current menu", task_open_tip: "Read the table data/current_menu instead (today's task rows)",
  passed: (n, bad) => `${int(n)} ${bad ? "other " : ""}check${n === 1 ? " passes" : "s pass"} — show them`,
  example_tip: "Open this example's rows in the Rows view",
  na: n => ` · ${int(n)} not applicable`,
  raw_text: "Raw text", raw_text_tip: "The file's first lines as they are written",
  ready: "Ready.",
  deals: "Deals", labelled: "With an outcome", chosen: "Chosen", pos: "Share with profit > 0", cls: "Class",
  pearson: "Pearson r", spearman: "Spearman ρ", smd: "SMD",
  with: "with an outcome", without: "without",
  top: "Most frequent values", value_col: "Value",
  close_panel: "Close this column's panel (Escape)",
  file_order: "File order", sort: "Sort", sort_tip: "Sort the rows by a column (a sorted page reaches row 100,000 at most)",
  desc: "↓ Descending", desc_tip: "Largest first", per_page: "Per page", per_page_tip: "Rows on one page",
  sample: "Sample", sample_tip: "Draw this many random rows of the matching ones instead of pages (0: off)",
  seed_tip: "The sample's seed: the same seed draws the same rows", new_sample_tip: "Draw another random sample",
  off: "Off", off_tip: "Back to pages of rows",
  cols_btn: n => `Columns (${n})`, cols_tip: "Choose the columns shown (60 at most)", cols_all: "All", cols_none: "None",
  cols_search: "Find a column…", apply: "Apply", apply_tip: "Show the columns ticked",
  prev: "‹ Prev", next: "Next ›", prev_tip: "The previous page", next_tip: "The next page",
  range: (a, b, n) => `${int(a)}–${int(b)} of ${int(n)}`,
  key_tip: "Open this key's item history", menu_tip: "Open this menu in the history explorer",
  open_up: "Up a folder", desc_raw_tip: "Reverse the order",
  not_addressable: "This folder's name is not valid UTF-8: it cannot be opened here (open it on the workspace machine)",
};

const MEM = new Map();
const mq = q => (typeof matchMedia === "function" ? matchMedia(q) : null);
const PHONE = mq("(max-width: 760px)");
const isPhone = () => !!(PHONE && PHONE.matches);

const put = (el, ...kids) => { el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false && k !== "")); return el; };
const infOf = v => v === Infinity || (typeof v === "string" && /^\+?(inf|infinity)$/i.test(v)) ? 1
  : v === -Infinity || (typeof v === "string" && /^-(inf|infinity)$/i.test(v)) ? -1 : 0;
const infText = v => { const i = infOf(v); return i > 0 ? "∞" : i < 0 ? "−∞" : null; };
const full = v => isNum(v) ? fmtNum(v, true) : infText(v) || (v === null || v === undefined || v === "" ? "—" : String(v));
const short = v => isNum(v) ? fmtShort(v) : infText(v) || "—";
const isIdCol = name => /^(key|menu|t|id|code)$/i.test(String(name || "")) || /(^|_)(id|code)$/i.test(String(name || ""));
const r3 = v => isNum(v) ? v.toFixed(3).replace("-", "−") : "—";
const pct = f => !isNum(f) ? "—" : f > 0 && f < 0.001 ? "<0.1%" : f < 1 && f > 0.999 ? ">99.9%"
  : `${(f * 100).toFixed((f < 0.1 && f > 0) || (f > 0.9 && f < 1) ? 1 : 0)}%`;
const stemOf = s => String(s || "business").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
  .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "business";
const msg = e => String((e && (e.message || e.detail)) || e || "");
const errBanner = e => h("div", { class: "banner error an-err" }, h("div", { class: "grow" }, msg(e)));
const relApi = u => typeof u === "string" && /^api\/[\w\-./?=&%:,~+]+$/.test(u) ? u : null;
const F_OPS = new Set(["eq", "ne", "lt", "le", "gt", "ge", "contains", "ncontains", "in", "nin", "null", "notnull"]);
function splitF(s) {
  s = String(s || "");
  for (let i = s.indexOf(":"); i >= 0; i = s.indexOf(":", i + 1)) {
    const j = s.indexOf(":", i + 1), op = j < 0 ? s.slice(i + 1) : s.slice(i + 1, j);
    if (F_OPS.has(op)) return [s.slice(0, i), op, j < 0 ? "" : s.slice(j + 1)];
  }
  const i = s.indexOf(":"), j = i < 0 ? -1 : s.indexOf(":", i + 1);
  return i < 0 ? [s, "eq", ""] : j < 0 ? [s.slice(0, i), s.slice(i + 1), ""] : [s.slice(0, i), s.slice(i + 1, j), s.slice(j + 1)];
}
const normF = list => (list || []).map(f => Array.isArray(f) ? [String(f[0] ?? ""), String(f[1] ?? "eq"), String(f[2] ?? "")] : splitF(f))
  .filter(f => f[0] && f[1]);
const validF = f => !!(f && f[0] && f[1] && (NOVALUE.has(f[1]) || String(f[2] ?? "") !== ""));
function sampledText(text, d) {
  if (!text || !d) return null;
  const s = d.stats || {}, n = isNum(d.sample_rows) ? d.sample_rows : s.sample_rows;
  const of = [d.rows_matched, d.rows_scanned, d.rows_total].find(isNum);
  let out = String(text);
  if (/\{n\}/.test(out)) { if (!isNum(n)) return null; out = out.replace(/\{n\}/g, fmtCount(n)); }
  if (/\{(of|m|total)\}/.test(out)) { if (!isNum(of)) return null; out = out.replace(/\{(of|m|total)\}/g, fmtCount(of)); }
  return out;
}
function seg(items, value, onChange, label, fk = "seg") {
  const el = h("div", { class: "hx-seg an-mini", role: "group", "aria-label": label || null });
  for (const [v, text, tip] of items) {
    const on = String(v) === String(value);
    el.appendChild(h("button", { type: "button", class: on ? "on" : "", "aria-pressed": on ? "true" : "false", tip, "data-fk": `${fk}-${v}`,
      onclick: () => { if (!on) onChange(v); } }, text));
  }
  return el;
}
const chip = (label, on, tip, onclick, extra = {}) => h("button", { type: "button", class: "chip" + (on ? " on" : ""), "aria-pressed": on ? "true" : "false", tip, onclick, ...extra }, label);

function focusKey(root) {
  const a = typeof document !== "undefined" ? document.activeElement : null;
  if (!a || !root || a === document.body || !root.contains(a)) return null;
  const k = a.closest("[data-fk]");
  return k && root.contains(k) ? k.dataset.fk || null : null;
}
function restoreFocus(root, fk, fallback = null) {
  if (!root || typeof document === "undefined") return false;
  const ok = el => el && el.isConnected && !el.disabled && !el.hidden && el.getClientRects().length > 0;
  const byKey = k => k ? root.querySelector(`[data-fk="${CSS.escape(String(k))}"]`) : null;
  const tries = [byKey(fk)];
  for (const f of Array.isArray(fallback) ? fallback : [fallback]) {
    if (!f) continue;
    tries.push(typeof f === "string" ? byKey(f) || root.querySelector(f) : f);
  }
  const el = tries.find(ok);
  if (!el) return false;
  if (document.activeElement !== el) el.focus({ preventScroll: true });
  return document.activeElement === el;
}
function keepFocus(root, redraw) {
  const fk = focusKey(root);
  const out = redraw();
  if (fk) restoreFocus(root, fk);
  return out;
}
function pendFocus(A, fk, fallback = null, hard = false) { A.fk = fk ? { k: fk, fb: fallback, t: Date.now(), hard } : null; }
function focusBack(A) {
  const p = A.fk;
  if (!p) return;
  const a = document.activeElement;
  if (Date.now() - p.t > 15000 || (a && a !== document.body && A.box.contains(a) && !a.closest(".an-waitline"))
      || (a && a !== document.body && !A.box.contains(a))) { A.fk = null; return; }
  if (restoreFocus(A.box, p.k, p.fb)) A.fk = null;
}
function download(url) {
  const u = relApi(url);
  if (!u) return;
  const a = h("a", { href: u, download: "", style: { display: "none" } });
  document.body.appendChild(a);
  a.click();
  a.remove();
}
let DLG = 0;
function dialog(content, heading, opener, o = {}) {
  const id = `an-dlg-${++DLG}`;
  if (heading) heading.id = id;
  const close = modal(content, { ...o, onClose: () => {
    if (o.onClose) o.onClose();
    setTimeout(() => { const a = document.activeElement; if (opener && opener.isConnected && (!a || a === document.body)) opener.focus({ preventScroll: true }); }, 0);
  } });
  if (heading && close.box) close.box.setAttribute("aria-labelledby", id);
  return close;
}
async function copyApi(d, opener = null) {
  const text = d && typeof d.curl === "string" ? d.curl : "";
  if (!text) return;
  if (await copyText(text)) { toast(UI.copied, "success", 3500); return; }
  const ta = h("textarea", { class: "an-copybox", readonly: true, rows: 3, "aria-label": (d.words && d.words.copy_api) || "API call" });
  ta.value = text;
  const hd = h("h2", null, (d.words && d.words.copy_api) || "API call");
  const close = dialog(h("div", null, hd, h("p", { class: "small dim" }, UI.copy_self), ta,
    h("div", { class: "mfoot" }, h("button", { type: "button", class: "btn", tip: UI.close_tip, onclick: () => close() }, UI.close))), hd, opener);
  ta.focus(); ta.select();
}
const apiButton = (d, w) => d && d.curl ? h("button", { type: "button", class: "btn sm ghost an-copyapi", "data-fk": "copyapi", tip: (w && w.copy_api_tip) || null,
  onclick: busy(e => copyApi(d, e && e.currentTarget)) }, (w && w.copy_api) || "Copy API call") : null;
function spark(counts, cls = "") {
  if (!counts || !counts.length) return null;
  const W = 72, H = 20, n = counts.length, mx = Math.max(...counts) || 1, bw = W / n;
  const s = svg("svg", { class: `an-spark ${cls}`.trim(), viewBox: `0 0 ${W} ${H}`, width: W, height: H, preserveAspectRatio: "none", "aria-hidden": "true" });
  counts.forEach((c, i) => {
    const hh = c > 0 ? Math.max(1, (H - 1) * c / mx) : 0;
    if (hh) svg("rect", { x: (i * bw + 0.2).toFixed(2), y: (H - hh).toFixed(2), width: Math.max(0.6, bw - 0.4).toFixed(2), height: hh.toFixed(2) }, s);
  });
  return s;
}
function classWords(w) {
  const src = w && w.classes;
  const own = Array.isArray(src) ? src.filter(c => c && typeof c === "object" && c.id)
    : src && typeof src === "object" ? Object.entries(src).map(([id, c]) => ({ id, ...(typeof c === "string" ? { label: c } : c || {}) })) : [];
  if (!own.length) return CLASSES;
  const fb = new Map(CLASSES.map(c => [c.id, c]));
  const out = own.map(c => ({ ...c, label: c.label || (fb.get(c.id) || {}).label || c.id, var: c.var || (fb.get(c.id) || {}).var || "--ink3" }));
  const obs = out.find(c => c.id === "observed"), calc = out.find(c => c.id === "calculated");
  if (obs && calc && calc.var === obs.var) calc.var = "--cyan";
  return out;
}
function perWords(w, alt = {}) {
  const p = w && w.per, q = alt && alt.per;
  const o = p && typeof p === "object" ? p : q && typeof q === "object" ? q : {};
  return { deal: o.deal || PER.deal, row: o.row || PER.row, tip: o.tip || (w && w.per_tip) || (alt && alt.per_tip) || null };
}
function codeText(s, max = 0) {
  s = String(s ?? "");
  let parts = [];
  const re = /`([^`\n]+)`/g;
  let i = 0, m;
  while ((m = re.exec(s))) {
    if (m.index > i) parts.push([s.slice(i, m.index), false]);
    parts.push([m[1], true]);
    i = re.lastIndex;
  }
  if (i < s.length) parts.push([s.slice(i), false]);
  const vis = parts.map(p => p[0]).join("");
  if (max > 0 && vis.length > max) {
    let left = clipWords(vis, max).length - 1;
    const cut = [];
    for (const [t, code] of parts) {
      if (left <= 0) break;
      const piece = t.slice(0, left);
      if (piece) cut.push([piece, code]);
      left -= piece.length;
    }
    parts = [...cut, ["…", false]];
  }
  return parts.map(([t, code]) => code ? h("code", { class: "an-code" }, t) : t);
}

function mem(bid) {
  if (!MEM.has(bid)) MEM.set(bid, { st: null, memo: {} });
  return MEM.get(bid);
}
const defTable = ov => { const p = (ov.tables || []).filter(t => t.present).map(t => t.name); return p.includes("menus") ? "menus" : p[0] || "menus"; };
function parse(params) {
  const st = { view: "overview", table: null, rows: "history", f: [], col: null, tool: null, key: null, group: null, menu: null, path: null, params: {} };
  for (const [k, v] of params) {
    if (k === "f") st.f.push(splitF(v));
    else if (KNOWN.has(k)) st[k] = v;
    else st.params[k] = v;
  }
  st.f = normF(st.f);
  return st;
}
function normalize(st, ov) {
  if (!VIEWS.includes(st.view)) st.view = "overview";
  const present = (ov.tables || []).filter(t => t.present).map(t => t.name);
  if (!present.includes(st.table)) st.table = defTable(ov);
  if (!SCOPES.includes(st.rows)) st.rows = "history";
  return st;
}
function hashOf(A) {
  const st = A.st, q = new URLSearchParams();
  if (st.view !== "overview") q.set("view", st.view);
  if (st.table && st.table !== defTable(A.ov)) q.set("table", st.table);
  if (st.table === "menus" && st.rows && st.rows !== "history") q.set("rows", st.rows);
  for (const f of st.f) q.append("f", f.join(":"));
  for (const k of VIEW_KEYS[st.view] || []) if (st[k] !== null && st[k] !== undefined && st[k] !== "") q.set(k, st[k]);
  for (const [k, v] of Object.entries(st.params || {})) if (v !== null && v !== undefined && v !== "" && !KNOWN.has(k)) q.set(k, v);
  const s = q.toString();
  return `#/b/${A.b.id}/analyst${s ? "?" + s : ""}`;
}
function writeHash(A) {
  if (stale(A.nav)) return;
  const hash = hashOf(A);
  if (location.hash !== hash) window.history.replaceState(null, "", hash);
  A.M.st = A.st;
  A.M.memo[A.st.view] = { ...A.st.params };
}
function setState(A, patch = {}, _o = {}) {
  const st = A.st, toolChanged = Object.prototype.hasOwnProperty.call(patch, "tool") && (patch.tool || null) !== (st.tool || null);
  for (const [k, v] of Object.entries(patch || {})) {
    if (k === "params" || k === "view") continue;
    if (k === "f") st.f = normF(v);
    else if (KNOWN.has(k)) st[k] = v === undefined || v === "" ? null : v;
  }
  if (toolChanged) st.params = {};
  if (patch && patch.params) {
    for (const [k, v] of Object.entries(patch.params)) {
      if (KNOWN.has(k)) continue;
      if (v === null || v === undefined || v === "") delete st.params[k];
      else st.params[k] = Array.isArray(v) ? v.join(",") : String(v);
    }
  }
  if (!SCOPES.includes(st.rows)) st.rows = "history";
  writeHash(A);
}
function go(A, view, patch = {}, o = {}) {
  if (!VIEWS.includes(view)) view = "overview";
  const moved = view !== A.st.view;
  A.M.memo[A.st.view] = { ...A.st.params };
  A.st.view = view;
  A.st.params = { ...(A.M.memo[view] || {}) };
  setState(A, patch || {});
  A.wantTop = moved || !!o.top;
  renderView(A);
}
function toTop(A) {
  const anchor = A.els.nav;
  if (!anchor || !anchor.isConnected || typeof getComputedStyle !== "function") return;
  let sc = null;
  for (let p = anchor.parentElement; p && !sc; p = p.parentElement) {
    const oy = getComputedStyle(p).overflowY;
    if ((oy === "auto" || oy === "scroll") && p.scrollHeight > p.clientHeight) sc = p;
  }
  sc = sc || document.scrollingElement || document.documentElement;
  const top = sc === document.scrollingElement || sc === document.documentElement ? 0 : sc.getBoundingClientRect().top;
  const dy = anchor.getBoundingClientRect().top - top;
  if (dy < 0) sc.scrollTop += dy - 8;
}
function filterQuery(st) {
  const q = new URLSearchParams();
  q.set("table", st.table);
  if (st.table === "menus") q.set("rows", st.rows || "history");
  for (const f of st.f) q.append("f", f.join(":"));
  return q.toString();
}
function openRows(A, f, table) {
  const t = table || A.st.table, same = t === A.st.table;
  const keep = same ? { ...(A.M.memo.rows || {}) } : {};
  delete keep.offset;
  A.M.memo.rows = keep;
  A.draft = null;
  go(A, "rows", { table: t, f: f || [] }, { top: true });
}
function openRowsApi(A, u) {
  const i = String(u || "").indexOf("?");
  if (i < 0) return;
  const q = new URLSearchParams(u.slice(i + 1));
  const patch = { f: q.getAll("f") };
  if (q.get("rows")) patch.rows = q.get("rows");
  A.M.memo.rows = {};
  A.draft = null;
  go(A, "rows", { table: q.get("table") || A.st.table, ...patch }, { top: true });
}
function rowsCall(A, q) {
  if (typeof q !== "string" || !q) return null;
  if (/^api\//.test(q)) return relApi(q);
  return /^\??[\w\-.~%]+=/.test(q) ? relApi(`api/businesses/${A.b.id}/analyst/rows?${q.replace(/^\?/, "")}`) : null;
}
function followHash(A, href) {
  const i = href.indexOf("?");
  const st = parse(new URLSearchParams(i < 0 ? "" : href.slice(i + 1)));
  const patch = { params: st.params };
  for (const k of ["table", "col", "tool", "key", "group", "menu", "path"]) if (st[k] !== null) patch[k] = st[k];
  if (st.f.length) patch.f = st.f;
  if (patch.table && patch.table !== A.st.table) { patch.f = patch.f || []; A.draft = null; }
  A.M.memo[st.view] = {};
  go(A, st.view, patch, { top: true });
}

function poll(A, alive, path, hd = {}) {
  const p = String(path || "").replace(/^\/?api\//, "");
  const fresh = A.freshOnce ? "&fresh=1" : "";
  let stopped = false, timer = 0, tick = 0, line = null, msgEl = null, secsEl = null, t0 = Date.now(), last = null, shown = false, end;
  const done = new Promise(r => { end = r; });
  const live = () => !stopped && alive();
  const host = () => (hd.line && hd.line.nodeType === 1 ? hd.line : A.els.wait);
  const stop = (out = null) => {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer); clearInterval(tick);
    if (line) line.remove();
    line = msgEl = secsEl = null;
    end(out);
  };
  const lineEl = () => {
    if (!line) {
      line = h("div", { class: "an-waitline small", role: "status", "aria-atomic": "false" },
        msgEl = h("span", { class: "an-waitmsg" }), secsEl = h("span", { class: "an-secs", "aria-hidden": "true" }));
      host().appendChild(line);
    }
    return line;
  };
  const say = (text, cls) => {
    lineEl();
    if (msgEl.className !== cls) msgEl.className = cls;
    if (msgEl.textContent !== text) msgEl.textContent = text;
  };
  const paint = () => {
    if (!last || stopped) return;
    say(last.message || UI.waiting, "an-waitmsg");
    const s = `${Math.max(0, Math.round((Date.now() - t0) / 1000))} s`;
    if (secsEl.textContent !== s) secsEl.textContent = s;
  };
  const note = text => { say(text, "an-waitmsg an-stale"); secsEl.textContent = ""; };
  async function ask(first) {
    if (!live()) return stop();
    const t = Date.now();
    let d;
    try { d = await api(p + (p.includes("?") ? "&" : "?") + "wait=4" + (first ? fresh : "")); }
    catch (e) {
      if (!live()) return stop();
      stop(null);
      if (hd.onError) hd.onError(e); else failed(e);
      return;
    }
    if (!live()) return stop();
    const st = d && d.state;
    if (st === "queued" || st === "running" || st === "busy") {
      last = d;
      if (!tick) tick = setInterval(() => { if (!live()) stop(); else paint(); }, 1000);
      paint();
      if (hd.onState) hd.onState(d, Math.round((Date.now() - t0) / 1000));
      const quick = Date.now() - t < 1000;
      timer = setTimeout(() => ask(false), st === "busy" || quick ? Math.max(300, d.retry_ms || 1500) : 120);
      return;
    }
    if (st === "error") {
      stop(d);
      if (hd.onError) hd.onError(d);
      else host().appendChild(h("div", { class: "banner error small an-err" }, d.message || ""));
      return;
    }
    if (d && d.words && Array.isArray(d.words.filters) && A.els.echo && A.st.view && BAR[A.st.view]) {
      const t = d.words.filters.length ? d.words.filters.join(" · ") : (d.words.filters_none || "");
      if (A.els.echo.textContent !== t) A.els.echo.textContent = t;
    }
    if (d && d.stale) {
      if (!shown) { shown = true; if (hd.onReady) hd.onReady(d); }
      if (d.refreshing && Date.now() - t0 < 600000) {
        clearInterval(tick); tick = 0;
        note(d.stale_words || "");
        timer = setTimeout(() => ask(false), Math.max(800, d.retry_ms || 1500));
        return;
      }
      showFresh(A, null, d.stale_words);
      stop(d);
      return;
    }
    stop(d);
    if (hd.onReady) hd.onReady(d);
  }
  ask(true);
  return { stop: () => stop(null), done };
}

function runExport(A, ctx, path, out) {
  if (!relApi(path)) return Promise.resolve(null);
  put(out);
  return ctx.poll(path, {
    line: out,
    onReady: d => {
      const u = relApi(d.url), w = d.words || {};
      const dl = u ? h("a", { class: "btn sm", href: u, download: "", tip: w.download_tip || null }, w.download || "Download") : null;
      put(out, d.cut ? h("div", { class: "banner warn small an-cut", "data-cut": d.capped ? "cap" : "limit" }, h("div", { class: "grow" }, w.ready || ""), dl)
        : [h("span", { class: "small an-ready" }, w.ready || ""), dl]);
      announce(A, w.ready);
      if (u) download(u);
    },
    onError: e => put(out, h("span", { class: "small neg" }, msg(e))),
  }).done;
}

const sigOf = ov => JSON.stringify((ov.tables || []).map(t => [t.name, t.present, t.modified, t.rows, t.bytes]));
function watchData(A) {
  let last = 0, timer = 0;
  const look = async () => {
    timer = 0; last = Date.now();
    if (document.hidden || stale(A.nav) || !A.life.alive()) return;
    let ov;
    try { ov = await api(`businesses/${A.b.id}/analyst`); } catch { return; }
    if (stale(A.nav) || !A.life.alive()) return;
    if (sigOf(ov) !== A.sig) showFresh(A, ov);
  };
  A.life.on(onBus("state", ev => {
    if (!ev || ev.business_id !== A.b.id || !["data", "datastream"].includes(ev.text) || timer) return;
    timer = setTimeout(look, Math.max(0, 30000 - (Date.now() - last)));
  }));
  A.life.on(() => clearTimeout(timer));
}
function showFresh(A, ov, words = null) {
  if (!A.els.fresh || A.els.fresh.childElementCount) return;
  put(A.els.fresh, h("div", { class: "banner info an-freshb" }, h("div", { class: "grow small" }, words || UI.fresh),
    h("button", { type: "button", class: "btn sm", tip: UI.refresh_tip, onclick: busy(async () => {
      let o = ov;
      if (!o) { o = await api(`businesses/${A.b.id}/analyst`); if (stale(A.nav) || !A.life.alive()) return; }
      A.ov = o; A.sig = sigOf(o);
      A.feats.clear();
      A.freshOnce = true;
      put(A.els.fresh);
      put(A.els.head, headCard(A));
      renderView(A);
    }) }, UI.refresh)));
}

export async function renderAnalyst(box, b, V) {
  const nav = PAGE.nav;
  stylesheet();
  box.classList.add("an");
  const life = lifecycle(box);
  let ov;
  try { ov = await api(`businesses/${b.id}/analyst`); }
  catch (e) {
    if (stale(nav) || !life.alive()) return;
    put(box, errBanner(e));
    return;
  }
  if (stale(nav) || !life.alive()) return;
  const M = mem(b.id);
  const params = (V && V.params) || new URLSearchParams();
  const st = normalize([...params.keys()].length || !M.st ? parse(params) : { ...M.st, f: [...M.st.f], params: { ...M.st.params } }, ov);
  const A = { b, ov, nav, life, M, st, seq: 0, vlife: null, feats: new Map(), featsP: new Map(), draft: null, draftOf: null,
    freshOnce: false, sig: sigOf(ov), els: {}, box, fk: null };
  A.els.head = h("div", { class: "an-headslot" }, headCard(A));
  A.els.nav = viewSwitch(A);
  A.els.bar = h("div", { class: "an-bar", hidden: true });
  A.els.fresh = h("div", { class: "an-fresh" });
  A.els.wait = h("div", { class: "an-wait" });
  A.els.sr = h("p", { class: "plt-sr an-sr", "aria-live": "polite" });
  A.els.body = h("div", { class: "an-body" });
  put(box, A.els.head, A.els.nav, A.els.bar, A.els.fresh, A.els.wait, A.els.body, A.els.sr);
  watchData(A);
  life.on(() => { if (A.vlife) A.vlife.dispose(); });
  renderView(A);
}

function headCard(A) {
  const ov = A.ov, W = ov.words || {}, bz = ov.business || {};
  const dict = relApi(ov.dictionary_api), guide = relApi(ov.guide_url);
  return h("div", { class: "card an-head" },
    h("div", { class: "an-headtop" },
      h("div", { class: "an-headtext grow" },
        h("div", { class: "an-title" }, h("h2", null, W.title), h("span", { class: "badge an-ro", tip: W.read_only_tip }, W.read_only),
          bz.status_label ? h("span", { class: "tiny muted an-status" }, bz.status_label) : null),
        h("p", { class: "an-intro" }, W.intro)),
      h("div", { class: "an-headacts" },
        h("button", { type: "button", class: "btn primary an-agent", tip: (W.agent || {}).tip, onclick: busy(e => openAgentDialog(A, e && e.currentTarget)) }, (W.agent || {}).button),
        h("div", { class: "an-headlinks" },
          dict ? h("a", { class: "btn sm", href: dict, download: "", tip: (W.dictionary || {}).tip }, (W.dictionary || {}).button) : null,
          guide ? h("a", { class: "btn sm", href: guide, target: "_blank", rel: "noopener noreferrer", tip: (W.guide || {}).tip }, (W.guide || {}).button) : null))));
}

async function openAgentDialog(A, opener) {
  const d = await api(`businesses/${A.b.id}/analyst/prompt`);
  if (stale(A.nav) || !A.life.alive()) return;
  const w = d.words || {};
  let cur = (d.variants || [])[0] || { key: "paste", text: d.prompt, how: "" };
  const promptEl = h("pre", { class: "cx-prompt su-prompt an-prompt", role: "tabpanel", id: "an-variant", "aria-label": w.prompt_label || null });
  const howEl = h("p", { class: "small dim cx-how" });
  const chips = h("div", { class: "cx-tabs", role: "tablist", "aria-label": w.variants_label || null });
  const fill = () => {
    promptEl.textContent = cur.text;
    howEl.textContent = cur.how || "";
    for (const c of chips.children) {
      const on = c.dataset.k === cur.key;
      c.classList.toggle("on", on);
      c.setAttribute("aria-selected", on ? "true" : "false");
      c.tabIndex = on ? 0 : -1;
    }
  };
  const vars = d.variants || [];
  const pickAt = i => { const v = vars[(i + vars.length) % vars.length]; if (!v) return; cur = v; fill(); const c = chips.querySelector(`[data-k="${CSS.escape(v.key)}"]`); if (c) c.focus(); };
  for (const v of vars) {
    chips.appendChild(h("button", { type: "button", class: "chip", role: "tab", "data-k": v.key, "aria-controls": "an-variant", tip: v.tip || null,
      onclick: () => { cur = v; fill(); },
      onkeydown: e => {
        const i = vars.indexOf(cur);
        const to = { ArrowRight: i + 1, ArrowDown: i + 1, ArrowLeft: i - 1, ArrowUp: i - 1, Home: 0, End: vars.length - 1 }[e.key];
        if (to === undefined) return;
        e.preventDefault();
        pickAt(to);
      } }, v.label));
  }
  const links = (d.links || []).map(l => ({ ...l, href: relApi(l.path) || (/^[\w\-./]+\.md$/.test(l.path || "") ? l.path : null) || safeUrl(l.url) }))
    .filter(l => l.href);
  const hd = h("h2", null, d.title);
  const close = dialog(h("div", { class: "su an-dialog" },
    h("div", { class: "row su-head" }, hd, w.badge ? h("span", { class: "badge AGENT" }, w.badge) : null),
    h("p", { class: "dim small" }, d.intro),
    h("section", { class: "su-pane" },
      chips, howEl, promptEl,
      h("div", { class: "row" }, copyButton(w.copy || "Copy", w.copy_tip || null, () => cur.text,
        { cls: "btn primary cx-big", done: w.copied, select: promptEl, failed: w.copy_failed })),
      (d.does || []).length ? h("div", { class: "su-does" }, h("h4", null, w.does_title), h("ul", { class: "small" }, d.does.map(x => h("li", null, x)))) : null,
      d.security ? h("p", { class: "tiny muted cx-warn" }, d.security) : null,
      links.length ? h("div", { class: "su-links" }, h("h4", null, w.links_title),
        h("p", { class: "linklist small" }, links.map(l => h("a", { href: l.href, target: "_blank", rel: "noopener noreferrer", title: l.tip || null }, l.title, " ↗")))) : null),
    h("div", { class: "mfoot" }, h("button", { type: "button", class: "btn ghost", tip: w.close_tip || UI.close_tip, onclick: () => close() }, w.close || UI.close))),
  hd, opener, { wide: true });
  fill();
}

function viewSwitch(A) {
  const views = (A.ov.words || {}).views || [];
  const segEl = h("div", { class: "hx-seg an-seg", role: "group", "aria-label": UI.views },
    views.map(v => h("button", { type: "button", "data-v": v.id, tip: v.tip, onclick: () => { if (A.st.view !== v.id) go(A, v.id); } }, v.label)));
  const sel = h("select", { class: "an-viewsel", tip: UI.views, "aria-label": UI.views, onchange: e => go(A, e.target.value) },
    views.map(v => h("option", { value: v.id }, v.label)));
  A.els.seg = segEl; A.els.vsel = sel;
  return h("div", { class: "an-nav" }, segEl, sel);
}
function syncSwitch(A) {
  for (const btn of A.els.seg.children) {
    const on = btn.dataset.v === A.st.view;
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  }
  A.els.vsel.value = A.st.view;
}

function echoText(A) {
  const W = (A.ov.words || {}).filter_bar || {}, st = A.st, out = [];
  if (st.table === "menus") { const s = (W.scopes || []).find(x => x.id === st.rows); if (s) out.push(s.label); }
  for (const [c, o, v] of st.f) {
    const w = (W.ops || {})[o] || o;
    out.push(NOVALUE.has(o) ? `${c} ${w}` : QUOTED.has(o) ? `${c} ${w} “${v}”` : `${c} ${w} ${v}`);
  }
  return out.length ? out.join(" · ") : W.filters_none || "";
}
function loadFeatures(A, t) {
  t = t || A.st.table;
  if (A.feats.has(t)) return Promise.resolve(A.feats.get(t));
  if (A.featsP.has(t)) return A.featsP.get(t);
  const pr = api(`businesses/${A.b.id}/analyst/features?table=${encodeURIComponent(t)}&wait=0`)
    .then(d => { A.featsP.delete(t); A.feats.set(t, d); return d; }, e => { A.featsP.delete(t); throw e; });
  A.featsP.set(t, pr);
  return pr;
}
function renderBar(A) {
  const parts = BAR[A.st.view] || "", bar = A.els.bar, st = A.st;
  A.els.echo = null;
  if (!parts || !(A.ov.tables || []).some(t => t.present)) { bar.hidden = true; put(bar); return; }
  bar.hidden = false;
  const W = (A.ov.words || {}).filter_bar || {};
  const present = (A.ov.tables || []).filter(t => t.present);
  const tsel = parts.includes("t") ? h("label", { class: "an-field" }, h("span", { class: "hx-lab" }, UI.table),
    h("select", { class: "an-sel", "data-fk": "table", tip: UI.table_tip, "aria-label": UI.table, onchange: e => changeTable(A, e.target.value) },
      present.map(t => h("option", { value: t.name, selected: t.name === st.table || null, title: t.tip || null }, t.label)))) : null;
  const scopeLabel = W.scope_label || UI.scope;
  const scopes = parts.includes("r") && st.table === "menus" ? h("div", { class: "an-field an-scopes" }, h("span", { class: "hx-lab", title: W.scope_tip || null }, scopeLabel),
    h("div", { class: "hx-chips", role: "group", "aria-label": scopeLabel }, (W.scopes || []).map(s => chip(s.label, s.id === st.rows, s.tip, () => {
      if (st.rows === s.id) return;
      setState(A, { rows: s.id, params: { offset: null } });
      renderView(A);
    }, { "data-fk": `scope-${s.id}` })))) : null;
  const fl = h("div", { class: "an-filters" });
  const echo = A.els.echo = h("p", { class: "an-echo tiny muted", "aria-live": "polite" }, echoText(A));
  put(bar, h("div", { class: "an-barrow" }, tsel, scopes), fl, echo);
  drawFilters(A, fl);
}
async function changeTable(A, t) {
  if (t === A.st.table) return;
  let keep = [];
  try {
    const d = await loadFeatures(A, t);
    const names = new Set(((d && d.columns) || []).map(c => c.name));
    keep = A.st.f.filter(f => names.has(f[0]));
  } catch { keep = []; }
  if (stale(A.nav) || !A.life.alive()) return;
  A.draft = null;
  for (const v of ["rows", "tools"]) A.M.memo[v] = {};
  const patch = { table: t, f: keep, col: null };
  if (A.st.view === "rows" || A.st.view === "tools") A.st.params = {};
  setState(A, patch);
  renderView(A);
}
function drawFilters(A, box) {
  const st = A.st, W = (A.ov.words || {}).filter_bar || {}, table = st.table;
  const sig = JSON.stringify([table, st.f]);
  if (!A.draft || A.draftOf !== sig) { A.draft = st.f.map(f => [...f]); A.draftOf = sig; }
  const apply = () => {
    const f = A.draft.filter(validF).map(x => [...x]);
    if (JSON.stringify(f) === JSON.stringify(st.f)) return;
    setState(A, { f, params: { offset: null } });
    A.draftOf = JSON.stringify([table, st.f]);
    renderView(A);
  };
  const draw = cols => {
    const rows = A.draft.map((f, i) => {
      const val = h("input", { type: "text", class: "an-fval", "data-fk": `fval-${i}`, value: f[2] || "", placeholder: UI.value, tip: UI.value_tip, "aria-label": UI.value_tip,
        hidden: NOVALUE.has(f[1]) || null,
        onchange: e => { f[2] = e.target.value; apply(); },
        onkeydown: e => { if (e.key === "Enter") { e.preventDefault(); f[2] = e.target.value; apply(); } } });
      return h("div", { class: "an-frow", "data-i": String(i) },
        h("select", { class: "an-sel an-fcol", "data-fk": `fcol-${i}`, tip: UI.col_tip, "aria-label": UI.col_tip, onchange: e => { f[0] = e.target.value; apply(); } },
          h("option", { value: "" }, UI.col),
          (cols || (f[0] ? [{ name: f[0] }] : [])).map(c => h("option", { value: c.name, selected: c.name === f[0] || null }, c.name))),
        h("select", { class: "an-sel an-fop", "data-fk": `fop-${i}`, tip: UI.op_tip, "aria-label": UI.op_tip, onchange: e => { f[1] = e.target.value; val.hidden = NOVALUE.has(f[1]); apply(); } },
          Object.entries(W.ops || {}).map(([k, label]) => h("option", { value: k, selected: k === f[1] || null }, label))),
        val,
        h("button", { type: "button", class: "btn sm ghost an-frm", "data-fk": `frm-${i}`, tip: UI.remove_tip, "aria-label": UI.remove_tip, onclick: () => {
          A.draft.splice(i, 1);
          pendFocus(A, "fadd", null, true);
          if (validF(f)) apply(); else { draw(cols); focusBack(A); }
        } }, "×"));
    });
    put(box, h("span", { class: "hx-lab an-flab" }, UI.filters), rows,
      h("div", { class: "an-facts" },
        h("button", { type: "button", class: "btn sm an-fadd", "data-fk": "fadd", tip: UI.add_tip, disabled: !cols || null, onclick: () => {
          A.draft.push(["", "eq", ""]);
          draw(cols);
          const all = box.querySelectorAll(".an-frow"), sel = all.length ? all[all.length - 1].querySelector(".an-fcol") : null;
          if (sel) sel.focus();
        } }, UI.add),
        st.f.length || A.draft.length ? h("button", { type: "button", class: "btn sm ghost", "data-fk": "fclear", tip: UI.clear_tip, onclick: () => {
          A.draft = [];
          pendFocus(A, "fadd", null, true);
          if (st.f.length) apply(); else { draw(cols); focusBack(A); }
        } }, UI.clear) : null));
  };
  draw(null);
  loadFeatures(A, table).then(d => {
    if (stale(A.nav) || !A.life.alive() || A.st.table !== table || !A.els.bar.contains(box)) return;
    keepFocus(box, () => draw((d && d.columns) || []));
    focusBack(A);
  }, () => { keepFocus(box, () => draw([])); focusBack(A); });
}

function renderView(A) {
  const seq = ++A.seq, view = A.st.view;
  const fk = focusKey(A.els.bar) || focusKey(A.els.body);
  if (fk && !(A.fk && A.fk.hard)) pendFocus(A, fk, fk === "next" ? ["prev"] : fk === "prev" ? ["next"] : null);
  if (A.vlife) A.vlife.dispose();
  closePopover();
  put(A.els.wait);
  syncSwitch(A);
  renderBar(A);
  writeHash(A);
  const el = h("div", { class: `an-view an-v-${view}`, "data-view": view });
  put(A.els.body, el);
  const life = A.vlife = lifecycle(el);
  const plots = [];
  life.on(() => { for (const p of plots.slice()) try { p.destroy(); } catch {  } });
  const alive = () => A.seq === seq && !stale(A.nav) && life.alive();
  const ctx = makeCtx(A, el, life, alive, plots);
  const run = { overview: vOverview, features: vFeatures, rows: vRows, raw: vRaw }[view];
  focusBack(A);
  const top = A.wantTop;
  A.wantTop = false;
  if (top) toTop(A);
  Promise.resolve().then(() => (run ? run(el, A, ctx) : vSecond(el, A, ctx, view)))
    .catch(e => { if (alive()) put(el, errBanner(e)); })
    .finally(() => { A.freshOnce = false; if (alive()) { if (top) toTop(A); focusBack(A); } });
}

function makeCtx(A, el, life, alive, plots) {
  return {
    b: A.b, bid: A.b.id, overview: A.ov,
    get features() { return A.feats.get(A.st.table) || null; },
    loadFeatures: t => loadFeatures(A, t),
    state: A.st,
    setState: (patch, o) => setState(A, patch, o),
    go: (view, patch) => go(A, view, patch),
    filterQuery: () => filterQuery(A.st),
    poll: (path, hd) => poll(A, alive, path, hd),
    nav: A.nav, life, alive,
    openRows: (f, table) => openRows(A, f, table),
    openItem: key => go(A, "item", { key, group: null }, { top: true }),
    copyApi: (d, opener) => copyApi(d, opener),
    plot: (root, cfg) => {
      const p = plot(root, cfg), end = p.destroy;
      plots.push(p);
      p.destroy = () => { end(); const i = plots.indexOf(p); if (i >= 0) plots.splice(i, 1); };
      return p;
    },
    classes: w => classWords(w),
    per: w => perWords(w, (A.ov.words || {}).filter_bar || {}),
    code: (text, max) => codeText(text, max),
    fmtNum, fmtId, fmtCount, fmtShort, binCats, colors: SERIES, qual: QUAL, seriesColor,
    focusKey, restoreFocus, keepFocus, refocus: () => focusBack(A), toTop: () => toTop(A), announce: text => announce(A, text),
    biasNote: o => biasNote(o), empty: (title, text, ...extra) => emptyBox(title, text, ...extra),
  };
}
function announce(A, text) {
  const el = A.els.sr;
  if (!el || !text) return;
  el.textContent = "";
  setTimeout(() => { if (el.isConnected) el.textContent = String(text); }, 60);
}
function biasNote({ text = "", n = null, of = null, unit = "" } = {}) {
  const count = isNum(n) && isNum(of) ? UI.outcome_of(n, of, unit) : "";
  if (!count && !text) return null;
  return h("p", { class: "tiny muted an-bias" }, count, count && text ? " — " : "", text ? codeText(text) : null);
}
function emptyBox(title, text, ...extra) {
  return h("div", { class: "hx-empty an-empty" }, title ? h("h3", null, title) : null, text ? h("p", null, text) : null, extra);
}

let SECOND = null;
const second = () => (SECOND ||= import("./analyst_views.js").catch(() => null));
async function vSecond(el, A, ctx, view) {
  const mod = await second();
  if (!ctx.alive()) return;
  const fn = mod && mod[D2[view]];
  if (typeof fn !== "function") { SECOND = null; put(el, h("div", { class: "banner warn" }, h("div", { class: "grow" }, UI.part_failed))); return; }
  const cleanup = await fn(el, ctx);
  if (typeof cleanup === "function") { if (ctx.alive()) ctx.life.on(cleanup); else cleanup(); }
}

function vOverview(el, A, ctx) {
  const ov = A.ov, W = ov.words || {};
  if (ov.empty) {
    put(el, emptyBox(ov.empty.title, ov.empty.text),
      h("div", { class: "an-ovgrid" }, rawCard(A, ov.raw || {}), meaningsCard(A, ov.meanings || {})), relatedCard(A, ov, W));
    return;
  }
  const checks = checksCard(A, ctx);
  const kpis = (ov.kpis || []).length ? h("div", { class: "an-kpis" }, ov.kpis.map(k => {
    const s = stat(k.label, isNum(k.n) ? fmtCount(k.n) : k.value, k.sub || null);
    s.dataset.kpi = k.id || "";
    if (isNum(k.unsettled) && k.unsettled > 0) s.dataset.unsettled = "1";
    if (k.id === "historical_outcomes") {
      s.classList.add("an-outcomes");
      if (k.metrics?.length) s.appendChild(h("dl", { class: "an-outcome-stats" }, k.metrics.map(m =>
        h("div", { "data-metric": m.id, title: m.tip || null }, h("dt", null, m.label), h("dd", null, m.value)))));
    }
    return applyTip(s, k.tip);
  })) : null;
  const tables = h("div", { class: "an-tables" }, (ov.tables || []).map(t => tableCard(A, ctx, t)));
  put(el, checks, kpis, tables,
    h("div", { class: "an-ovgrid" }, rawCard(A, ov.raw || {}), meaningsCard(A, ov.meanings || {})),
    relatedCard(A, ov, W));
}

function checksCard(A, ctx) {
  const W = (A.ov.words || {}).checks || {};
  const list = h("div", { class: "an-checklist" }, h("div", { class: "an-skel line", style: { width: "70%" } }), h("div", { class: "an-skel line", style: { width: "55%" } }));
  const foot = h("div", { class: "an-checkfoot" });
  const card = h("div", { class: "card an-checks" },
    h("div", { class: "an-cardhead" }, h("h3", null, W.title), foot),
    h("p", { class: "small dim an-cardintro" }, W.intro), list);
  ctx.poll(A.ov.checks_api, {
    line: list,
    onReady: d => {
      const cw = d.words || W;
      const rows = (d.checks || []).slice().sort((a, b) => (ORDER[a.state] ?? 9) - (ORDER[b.state] ?? 9));
      const row = c => {
        const ex = c.examples || [], exRows = Array.isArray(c.example_rows) ? c.example_rows : [];
        const rowsApi = rowsCall(A, c.rows_api);
        const example = (x, i) => {
          const u = rowsCall(A, exRows[i]), t = clipWords(String(x), 80), tip = cw.example_tip || UI.example_tip;
          return u ? h("button", { type: "button", class: "an-exb", "data-fk": `ex-${c.id}-${i}`, tip: t === String(x) ? tip : `${x} — ${tip}`,
            onclick: () => openRowsApi(A, u) }, t) : h("code", null, t);
        };
        return h("div", { class: `an-check s-${c.state}`, "data-check": c.id },
          h("span", { class: `an-st ${c.state}`, tip: c.tip || null }, c.state_label || c.state),
          h("div", { class: "an-checkbody" },
            h("div", null, h("b", { title: c.tip || null }, c.label), " ", h("span", { class: "small dim" }, c.text)),
            ex.length ? h("div", { class: "an-ex" }, ex.slice(0, 8).map(example),
              ex.length > 8 ? h("span", { class: "tiny muted" }, `+${ex.length - 8}`) : null) : null),
          rowsApi ? h("button", { type: "button", class: "btn sm", tip: cw.rows_tip || null, onclick: () => openRowsApi(A, rowsApi) }, cw.rows) : null);
      };
      const bad = rows.filter(c => c.state === "fail" || c.state === "warn"), good = rows.filter(c => !bad.includes(c));
      const states = cw.states || {}, count = st => good.filter(c => c.state === st).length;
      const ok = count("ok"), na = count("na");
      const sum = [h("span", { class: "an-st ok", "aria-hidden": "true" }, states.ok || "ok"), " ",
        cw.passed ? String(cw.passed).replace("{n}", int(ok)) : UI.passed(ok, bad.length), na ? (cw.na ? String(cw.na).replace("{n}", int(na)) : UI.na(na)) : ""];
      put(list, bad.map(row), good.length ? h("details", { class: "an-passed", open: bad.length ? null : true }, h("summary", { "data-fk": "passed" }, sum), good.map(row)) : null);
      put(foot, apiButton(d, cw));
    },
    onError: e => put(list, errBanner(e)),
  });
  return card;
}

function tableCard(A, ctx, t) {
  if (!t.present) {
    return h("div", { class: "card an-tcard off", "data-table": t.name },
      h("h4", { tip: t.tip || null }, t.label), h("p", { class: "small muted" }, t.text));
  }
  const out = h("div", { class: "an-exout" });
  const dl = relApi((t.download || {}).url), ex = t.export || {};
  const kv = [[UI.rows, isNum(t.rows) ? int(t.rows) : t.rows_text], [UI.columns, t.columns], [UI.features, t.features],
    [UI.size, t.bytes_text], [UI.changed, t.modified_text], [UI.groups, t.row_groups]]
    .filter(([, v]) => v !== null && v !== undefined && v !== "");
  return h("div", { class: "card an-tcard", "data-table": t.name },
    h("h4", { tip: t.tip || null }, t.label), h("p", { class: "tiny muted mono an-tfile" }, pathWords(t.file),
      t.format && !String(t.file || "").toLowerCase().endsWith(`.${String(t.format).toLowerCase()}`) ? ` · ${t.format}` : ""),
    h("dl", { class: "kv an-kv" }, kv.flatMap(([k, v]) => [h("dt", null, k), h("dd", null, String(v))])),
    h("div", { class: "an-tacts" },
      dl ? h("a", { class: "btn sm", href: dl, download: "", tip: (t.download || {}).tip || null }, (t.download || {}).label) : null,
      relApi(ex.csv_api) ? h("span", { class: "an-exgrp" }, h("span", { class: "tiny muted" }, ex.label),
        h("button", { type: "button", class: "btn sm", tip: ex.tip || null, onclick: busy(() => runExport(A, ctx, ex.csv_api, out)) }, ex.csv),
        h("button", { type: "button", class: "btn sm", tip: ex.tip || null, onclick: busy(() => runExport(A, ctx, ex.parquet_api, out)) }, ex.parquet)) : null),
    out);
}

const pathWords = p => String(p || "").split("/").flatMap((x, i, all) => i < all.length - 1 ? [x + "/", h("wbr")] : [x]);
function rawCard(A, r) {
  const top = r.top || [];
  return h("div", { class: "card an-rawcard" },
    h("div", { class: "an-cardhead" }, h("h3", { tip: r.tip || null }, r.title),
      h("button", { type: "button", class: "btn sm", tip: UI.raw_open_tip, onclick: () => go(A, "raw", { path: null, params: { offset: null, file: null } }) }, UI.raw_open)),
    h("p", { class: "small dim" }, r.text),
    top.length ? h("table", { class: "t an-toptab" },
      h("thead", null, h("tr", null, h("th", null, UI.folder), h("th", { class: "num" }, UI.files), h("th", { class: "num" }, UI.size))),
      h("tbody", null, top.map(x => h("tr", { "data-top": x.path },
        h("td", null, x.addressable === false ? h("span", { class: "mono an-noaddr", title: r.not_addressable || UI.not_addressable }, x.path)
          : h("button", { type: "button", class: "an-link mono", tip: `${UI.raw_open_tip}: ${x.path}`, onclick: () => go(A, "raw", { path: x.path, params: { offset: null, file: null } }) }, x.path)),
        h("td", { class: "num" }, isNum(x.files) ? int(x.files) : "—"), h("td", { class: "num" }, x.bytes_text))))) : null);
}

function meaningsCard(A, m) {
  return h("div", { class: "card an-meanings" },
    h("h3", null, UI.meanings), h("p", { class: "small dim" }, codeText(m.text)),
    h("ul", { class: "an-sources" }, (m.sources || []).map(s => h("li", { class: s.found ? "found" : "missing", "data-source": s.id },
      h("span", { class: "an-dot", "aria-hidden": "true" }),
      h("div", { class: "grow" }, h("span", { title: s.tip || null }, codeText(s.label)), " ", h("span", { class: "tiny muted mono" }, s.path)),
      relApi(s.view_api) ? h("button", { type: "button", class: "btn sm ghost", tip: s.view_tip || null, "aria-label": `${s.view} — ${s.label}`,
        onclick: busy(e => openSource(A, s, e && e.currentTarget)) }, s.view) : null))));
}
async function openSource(A, s, opener) {
  const text = await api(String(s.view_api).replace(/^api\//, ""));
  if (stale(A.nav) || !A.life.alive()) return;
  const hd = h("h2", null, s.label);
  const close = dialog(h("div", { class: "an-source" },
    hd, h("p", { class: "tiny muted mono" }, s.path),
    h("div", { class: "md an-md", html: md(typeof text === "string" ? text : JSON.stringify(text, null, 1)) }),
    h("div", { class: "mfoot" }, h("button", { type: "button", class: "btn", tip: UI.close_tip, onclick: () => close() }, UI.close))), hd, opener, { wide: true });
}

function relatedCard(A, ov) {
  const links = (ov.links || []).map(l => ({ ...l, href: safeUrl(l.href, { hash: true }) })).filter(l => l.href);
  const notes = (ov.notes || []).filter(Boolean);
  if (!links.length && !notes.length) return null;
  return h("div", { class: "card an-related" },
    notes.length ? [h("h4", null, UI.notes), h("ul", { class: "an-notes small dim" }, notes.map(n => h("li", null, n)))] : null,
    links.length ? [h("h4", null, UI.related), h("div", { class: "an-links" }, links.map(l => h("a", { class: "btn sm ghost", href: l.href, tip: l.tip || null }, l.label, " →")))] : null);
}

const FSORT = {
  name: c => c.name.toLowerCase(), role: c => c.role_label || c.role, type: c => c.type || "",
  meaning: c => (c.meaning && c.meaning.text) || "￿",
  nulls: (c, o) => nullShare(c, o.total, o.whole), min: (c, o) => numOf(c, "min", o.whole), p50: (c, o) => numOf(c, "p50", o.whole),
  max: (c, o) => numOf(c, "max", o.whole), mean: (c, o) => numOf(c, "mean", o.whole), std: (c, o) => numOf(c, "std", o.whole),
  distinct: (c, o) => numOf(c, "distinct", o.whole),
};
const COLS = ["name", "role", "meaning", "nulls", "hist", "distinct", "min", "p50", "max", "mean", "std"];
const NUMCOLS = new Set(["nulls", "min", "p50", "max", "mean", "std", "distinct"]);
function nullShare(c, total, whole = true) {
  if (c.stats && isNum(c.stats.null_share)) return c.stats.null_share;
  if (whole && c.footer && isNum(c.footer.nulls) && isNum(total) && total > 0) return c.footer.nulls / total;
  return null;
}
function numOf(c, k, whole = true) {
  const s = c.stats || {}, f = c.footer || {};
  const v = k in s ? s[k] : whole && (k === "min" || k === "max") ? f[k] : null;
  return isNum(v) ? v : null;
}

function vFeatures(el, A, ctx) {
  const st = A.st, table = st.table;
  if (!(A.ov.tables || []).some(t => t.present)) { put(el, emptyBox(A.ov.empty.title, A.ov.empty.text)); return; }
  const card = h("div", { class: "card an-feat" });
  const panelSlot = h("div", { class: "an-panelslot" });
  put(el, card, panelSlot);
  put(card, h("div", { class: "an-skel", style: { height: "220px" } }));
  let D = null;
  const draw = d => {
    D = d;
    if (!filtered(st)) A.feats.set(table, d);
    A.fcols = new Map((d.columns || []).map(c => [c.name, c]));
    A.fwords = d.words || {};
    keepFocus(card, () => drawFeatureList(card, A, ctx, d));
    focusBack(A);
    if (st.col && A.fcols.has(st.col) && !panelSlot.firstChild) openPanel(A, ctx, st.col, panelSlot, false, false);
  };
  ctx.poll(`businesses/${A.b.id}/analyst/features?${filterQuery(st)}`, {
    line: null,
    onState: d => { if (!D) draw(d); },
    onReady: d => draw(d),
    onError: e => put(card, errBanner(e)),
  });
  ctx.openPanel = col => openPanel(A, ctx, col, panelSlot, isPhone(), true);
}
const filtered = st => st.f.length > 0 || (st.table === "menus" && st.rows !== "history");

function drawFeatureList(card, A, ctx, d) {
  const st = A.st, P = st.params, W = d.words || {}, CW = W.columns || {}, total = d.rows_total, whole = !filtered(st);
  const typing = document.activeElement && card.contains(document.activeElement) && document.activeElement.matches(".an-search");
  const q = (P.q || "").trim().toLowerCase();
  const rolesHere = new Set((d.columns || []).map(c => c.role));
  const redraw = () => keepFocus(card, () => drawFeatureList(card, A, ctx, d));
  let cols = (d.columns || []).filter(c => (!P.role || c.role === P.role)
    && (P.undoc !== "1" || !c.meaning || ["none", "mentioned"].includes(c.meaning.kind))
    && (!q || c.name.toLowerCase().includes(q) || String((c.meaning && c.meaning.text) || "").toLowerCase().includes(q)));
  if (P.sort && FSORT[P.sort]) {
    const key = FSORT[P.sort], dir = P.desc === "1" ? -1 : 1, o = { total, whole };
    cols = cols.slice().sort((a, b) => {
      const x = key(a, o), y = key(b, o);
      if (x === null && y === null) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      return (x < y ? -1 : x > y ? 1 : 0) * dir;
    });
  }
  const running = d.stats_state && d.stats_state !== "ready";
  const none = !running && !whole && (isNum(d.rows_matched) ? d.rows_matched : d.rows_scanned) === 0;
  const elsewhere = none && st.table === "menus" && st.rows === "task" && (A.ov.tables || []).some(t => t.name === "current_menu" && t.present);
  const status = running ? h("p", { class: "small an-fstate", role: "status" }, h("span", { class: "gold" }, W.running || UI.waiting))
    : none ? h("div", { class: "banner warn small an-fstate an-nomatch" }, h("div", { class: "grow" }, W.no_match || UI.no_match,
      elsewhere ? [" ", W.task_elsewhere || UI.task_elsewhere] : null),
      elsewhere ? h("button", { type: "button", class: "btn sm", "data-fk": "task-open", tip: UI.task_open_tip, onclick: () => changeTable(A, "current_menu") }, UI.task_open) : null)
    : d.sampled && sampledText(W.sampled, d) ? h("p", { class: "tiny muted an-fstate an-sampled" }, sampledText(W.sampled, d)) : null;
  const search = h("input", { type: "search", class: "an-search", "data-fk": "search", placeholder: W.search_placeholder || "", value: P.q || "", tip: W.search_tip || null,
    "aria-label": W.search_tip || W.search_placeholder || null,
    oninput: debounce(e => {
      if (!ctx.alive() || !card.isConnected) {
        if (!stale(A.nav)) { const m = A.M.memo.features || (A.M.memo.features = {}); if (e.target.value) m.q = e.target.value; else delete m.q; }
        return;
      }
      setState(A, { params: { q: e.target.value } }); drawFeatureList(card, A, ctx, d);
    }, 160) });
  const roles = (W.roles || []).filter(r => rolesHere.has(r.id)).map(r => chip(r.label, P.role === r.id, r.tip, () => {
    setState(A, { params: { role: P.role === r.id ? null : r.id } });
    redraw();
  }, { "data-role": r.id, "data-fk": `role-${r.id}` }));
  const undoc = chip((W.undocumented || {}).label, P.undoc === "1", (W.undocumented || {}).tip, () => {
    setState(A, { params: { undoc: P.undoc === "1" ? null : "1" } });
    redraw();
  }, { "data-undoc": "1", "data-fk": "undoc" });
  const th = k => {
    const w = CW[k] || {}, sortable = !!FSORT[k], on = P.sort === k;
    const label = w.label || k;
    return h("th", { class: (NUMCOLS.has(k) ? "num " : "") + `an-c-${k}`, "aria-sort": on ? (P.desc === "1" ? "descending" : "ascending") : null },
      sortable ? h("button", { type: "button", class: "an-sort" + (on ? " on" : ""), "data-fk": `sort-${k}`, tip: w.tip || null, onclick: () => {
        const desc = on && P.desc !== "1";
        setState(A, { params: { sort: on && P.desc === "1" ? null : k, desc: desc ? "1" : null } });
        redraw();
      } }, label, on ? (P.desc === "1" ? " ↓" : " ↑") : "") : h("span", { title: w.tip || null }, label));
  };
  const rows = cols.map(c => featureRow(A, ctx, c, total, W, whole));
  const tbl = h("div", { class: "tablewrap an-fwrap" }, h("table", { class: "t an-ftable" },
    h("thead", null, h("tr", null, COLS.map(th))), h("tbody", null, rows)));
  const csvBtn = h("button", { type: "button", class: "btn sm", "data-fk": "csv", tip: W.csv_tip || null, onclick: () => featuresCsv(A, d, cols) }, W.csv || "CSV");
  const n = (d.columns || []).length;
  const meanings = st.table === "menus" && A.ov.meanings && A.ov.meanings.text ? A.ov.meanings.text : null;
  put(card,
    h("div", { class: "an-cardhead" }, h("h3", null, W.title, h("span", { class: "hx-sub" }, cols.length === n ? int(n) : `${int(cols.length)} / ${int(n)}`)),
      h("div", { class: "row an-fhacts" }, csvBtn, apiButton(d, W))),
    h("p", { class: "small dim an-cardintro" }, W.intro, meanings ? [" ", h("span", { class: "an-docs" }, codeText(meanings))] : null),
    h("div", { class: "an-ftools" }, search, h("div", { class: "hx-chips an-roles", role: "group" }, roles), undoc),
    status, tbl);
  markOpen(card, A.st.col);
  if (typing) refocusSearch(card);
}
function refocusSearch(root) {
  const el = root.querySelector(".an-search");
  if (el && document.activeElement !== el) { const n = el.value.length; el.focus(); try { el.setSelectionRange(n, n); } catch {  } }
}
function markOpen(root, col) {
  for (const tr of root.querySelectorAll("tr[data-col]")) {
    const on = tr.dataset.col === col;
    tr.classList.toggle("on", on);
    if (on) tr.setAttribute("aria-current", "true"); else tr.removeAttribute("aria-current");
  }
}

const mark = (cls, text, words) => applyTip(h("span", { class: cls, role: "img", "aria-label": words || text }, text), words);
const p34Mark = p => applyTip(h("span", { class: `tiny an-p34 s-${p.state}` }, p.tag), p.tip);

function featureRow(A, ctx, c, total, W, whole = true) {
  const s = c.stats || {}, f = c.footer || {}, m = c.meaning || {}, text = c.kind === "text" || c.kind === "other";
  const ids = isIdCol(c.name), ns = nullShare(c, total, whole), empty = isNum(s.count) && s.count === 0;
  const show = v => ids ? fmtId(v) : full(v);
  const cell = (k, v, cls = "num") => h("td", { class: cls + ` an-c-${k}` }, show(v));
  const minv = isNum(s.min) || typeof s.min === "string" ? s.min : whole && !empty ? f.min : null;
  const maxv = isNum(s.max) || typeof s.max === "string" ? s.max : whole && !empty ? f.max : null;
  const top = s.top && s.top[0] ? s.top[0] : null;
  const meaningText = m.text ? codeText(m.text, 90) : null;
  const meaningCell = m.text
    ? h("td", { class: "an-c-meaning", title: `${m.text}\n— ${m.source_label || ""}` }, h("span", { class: "an-mean" + (m.kind === "mentioned" ? " soft" : "") }, meaningText))
    : h("td", { class: "an-c-meaning" }, h("span", { class: "muted" }, m.source_label || "—"));
  const open = () => {
    setState(A, { col: c.name });
    markOpen(document.querySelector(".an-feat") || document.body, c.name);
    if (ctx.openPanel) ctx.openPanel(c.name);
  };
  const inf = isNum(s.infinite) && s.infinite > 0 ? s.infinite : 0;
  return h("tr", { class: "an-frowc", "data-col": c.name, "data-fk": `col-${c.name}`, tabindex: "0", title: null,
    onclick: e => { if (!e.target.closest("button, a")) open(); },
    onkeydown: e => { if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) { e.preventDefault(); open(); } } },
  h("td", { class: "an-c-name" },
    h("div", { class: "an-cline" }, h("span", { class: "mono an-cname", title: c.name.length > 18 ? c.name : null }, c.name),
      c.missing_on_task ? mark("an-warnmark", "!", W.missing_on_task || null) : null,
      c.since && !c.since.first && c.since.text ? mark("tiny muted an-since", `v${c.since.version}`, [c.since.text, c.since.tip].filter(Boolean).join(" — ")) : null),
    c.type || c.role_label ? h("div", { class: "tiny muted mono an-ctype" }, c.type || "",
      c.role_label ? h("span", { class: `an-role an-crole2 r-${c.role}`, title: c.role_tip || null }, c.role_label) : null) : null,
    c.p34 ? h("div", { class: "an-p34line" }, p34Mark(c.p34)) : null,
    m.text ? h("div", { class: "an-mphone" }, codeText(m.text, 90)) : null),
  h("td", { class: "an-c-role" }, h("span", { class: `an-role r-${c.role}`, title: c.role_tip || null }, c.role_label)),
  meaningCell,
  h("td", { class: "num an-c-nulls" }, isNum(ns) ? h("span", { class: "an-nb", "aria-hidden": "true" }, h("i", { style: { width: `${Math.max(ns > 0 ? 2 : 0, Math.min(100, ns * 100)).toFixed(1)}%` } })) : null,
    h("span", { class: "an-nbt" }, pct(ns)),
    inf ? mark("an-infmark", "±∞", UI.infinite_tip(inf)) : null),
  h("td", { class: "an-c-hist", title: text && top ? UI.top_tip(String(top.value), top.n) : null },
    spark(s.hist ? s.hist.counts : s.top ? s.top.map(t => t.n) : null, s.hist ? "" : "top")),
  h("td", { class: "num an-c-distinct" }, isNum(s.distinct) ? (s.distinct_capped ? "≥ " : "") + fmtCount(s.distinct) : "—"),
  text ? h("td", { class: "an-c-min an-txt", title: minv ?? null }, clipWords(full(minv), 14)) : cell("min", minv),
  text ? h("td", { class: "an-c-p50 an-txt", title: top ? UI.top_tip(String(top.value), top.n) : null },
    top ? [h("span", { class: "muted an-topw" }, UI.top_of), " ", clipWords(String(top.value), 12)] : "—") : cell("p50", s.p50),
  text ? h("td", { class: "an-c-max an-txt", title: maxv ?? null }, clipWords(full(maxv), 14)) : cell("max", maxv),
  h("td", { class: "num an-c-mean" }, text ? "—" : full(s.mean)), h("td", { class: "num an-c-std" }, text ? "—" : full(s.std)));
}

function featuresCsv(A, d, cols) {
  const W = (d.words || {}).columns || {}, L = k => (W[k] || {}).label || k, total = d.rows_total, whole = !filtered(A.st);
  const p34 = cols.some(c => c.p34);
  const rows = [[L("name"), L("role"), L("type"), L("meaning"), "source", L("nulls"), "infinite", L("min"), L("p50"), L("max"), L("mean"), L("std"), L("distinct"), ...(p34 ? ["P34", "P34 says"] : [])]];
  for (const c of cols) {
    const s = c.stats || {}, f = c.footer || {}, m = c.meaning || {}, ft = whole && !(isNum(s.count) && s.count === 0) ? f : {};
    rows.push([c.name, c.role_label, c.type, m.text || "", m.text ? m.source_label || "" : "", nullShare(c, total, whole), s.infinite ?? null,
      s.min ?? ft.min ?? null, s.p50 ?? null, s.max ?? ft.max ?? null, s.mean ?? null, s.std ?? null, s.distinct ?? null,
      ...(p34 ? [c.p34 ? c.p34.label : "", c.p34 ? c.p34.tip : ""] : [])]);
  }
  saveFile(`${stemOf(A.b.name)}-${d.table || A.st.table}-features.csv`, csvText(rows));
}

function openPanel(A, ctx, col, slot, asModal, focusIn = true) {
  if (A.panelEnd) A.panelEnd();
  const panel = h("div", { class: "card an-fpanel", "data-col": col, tabindex: "-1" });
  const mine = [], polls = [];
  const pctx = Object.create(ctx);
  pctx.plot = (r, c) => { const p = ctx.plot(r, c); mine.push(p); return p; };
  pctx.poll = (path, hd) => { const q = ctx.poll(path, hd); polls.push(q); return q; };
  const end = panel._end = () => {
    for (const p of mine.splice(0)) try { p.destroy(); } catch {  }
    for (const q of polls.splice(0)) try { q.stop(); } catch {  }
  };
  let closeModal = null, ended = false;
  const finish = () => { if (ended) return; ended = true; end(); if (A.panelEnd === finish) A.panelEnd = null; };
  A.panelEnd = finish;
  ctx.life.on(finish);
  const backToRow = force => {
    const tr = document.querySelector(`.an-ftable tr[data-col="${CSS.escape(col)}"]`), a = document.activeElement;
    if (tr && (force || !a || a === document.body)) { tr.focus({ preventScroll: true }); if (typeof tr.scrollIntoView === "function") tr.scrollIntoView({ block: "nearest" }); }
  };
  const done = () => {
    const wasInside = panel.contains(document.activeElement);
    setState(A, { col: null });
    const card = document.querySelector(".an-feat");
    if (card) markOpen(card, null);
    finish();
    if (closeModal) { const c = closeModal; closeModal = null; c(); }
    else { put(slot); backToRow(wasInside); }
  };
  if (asModal) {
    put(slot);
    closeModal = modal(panel, { wide: true, onClose: () => {
      closeModal = null;
      finish();
      if (A.st.col === col) { setState(A, { col: null }); const card = document.querySelector(".an-feat"); if (card) markOpen(card, null); }
    } });
    ctx.life.on(() => { if (closeModal) closeModal(); });
  } else {
    put(slot, panel);
    panel.addEventListener("keydown", e => {
      if (e.key !== "Escape" || e.defaultPrevented || (e.target.closest && e.target.closest("input, select, textarea"))) return;
      e.preventDefault();
      done();
    });
  }
  drawPanel(A, pctx, col, panel, done);
  if (!asModal && slot.isConnected) {
    if (typeof panel.scrollIntoView === "function") panel.scrollIntoView({ block: "nearest" });
    const hd = panel.querySelector(".an-fphead h3");
    if (focusIn && hd) hd.focus({ preventScroll: true });
  }
}

function drawPanel(A, ctx, col, panel, close) {
  const st = A.st, P = st.params, per = P.per === "row" ? "row" : "deal", log = P.log === "1";
  const fk = focusKey(panel);
  if (panel._end) panel._end();
  const gen = panel._gen = (panel._gen || 0) + 1;
  const entry = (A.fcols && A.fcols.get(col)) || { name: col };
  const FW = A.fwords || {}, CW = FW.columns || {}, L = k => (CW[k] || {}).label || k;
  const base = `businesses/${A.b.id}/analyst/feature?${filterQuery(st)}&column=${encodeURIComponent(col)}&bins=40`;
  const req = base + (log ? "&log=1" : "") + (per === "row" ? "&per=row" : "");
  const head = h("div", { class: "an-fphead" },
    h("div", { class: "grow" }, h("h3", { tabindex: "-1" }, h("span", { class: "mono" }, col),
      entry.role ? h("span", { class: `an-role r-${entry.role}`, title: entry.role_tip || null }, entry.role_label) : null,
      entry.type ? h("span", { class: "tiny muted mono" }, entry.type) : null)),
    h("button", { type: "button", class: "btn sm ghost an-fpclose", "data-fk": "fpclose", tip: UI.close_panel, "aria-label": UI.close_panel, onclick: close }, "×"));
  const waitEl = h("div", { class: "an-fpwait" });
  const body = h("div", { class: "an-fpbody" }, h("div", { class: "an-skel", style: { height: "180px" } }));
  put(panel, head, waitEl, body);
  if (fk) restoreFocus(panel, fk, [".an-fphead h3"]);
  const mine = () => panel._gen === gen && ctx.alive() && panel.isConnected && A.st.col === col;
  ctx.poll(req, {
    line: waitEl,
    onReady: d => {
      if (!mine()) return;
      drawPanelBody(A, ctx, d, body, { base, per, log, entry, L, FW, panel, close });
      if (fk) { const a = document.activeElement; if (!a || a === document.body || (panel.contains(a) && a.matches(".an-fphead h3"))) restoreFocus(panel, fk); }
    },
    onError: e => { if (mine()) put(body, errBanner(e)); },
  });
}

function drawPanelBody(A, ctx, d, body, o) {
  const W = d.words || {}, s = d.stats || {}, m = d.meaning || o.entry.meaning || {}, col = d.column || d.x, kind = d.kind || s.kind;
  const ids = isIdCol(col), show = v => ids ? fmtId(v) : full(v);
  const tiles = [];
  const T = (k, v, sub, cls) => { const t = stat(k, v, sub || null); if (cls) t.classList.add(cls); tiles.push(t); return t; };
  const inScope = isNum(d.rows_matched) ? d.rows_matched : isNum(s.count) && isNum(s.nulls) ? s.count + s.nulls + (s.infinite || 0) : null;
  T(UI.values, isNum(s.count) ? fmtCount(s.count) : "—", isNum(inScope) ? UI.values_of(inScope) : null);
  T(o.L("nulls"), pct(s.null_share), s.nulls > 0 ? fmtCount(s.nulls) : null);
  if (isNum(s.infinite) && s.infinite > 0) applyTip(T(UI.infinite, fmtCount(s.infinite), null, "an-warnstat"), UI.infinite_tip(s.infinite));
  if (kind === "num" || kind === "bool") {
    T(o.L("mean"), full(s.mean)); T(o.L("std"), full(s.std));
    T(o.L("min"), show(s.min)); T(o.L("p50"), show(s.p50)); T(o.L("max"), show(s.max));
  } else if (kind === "time") {
    T(o.L("min"), full(s.min)); T(o.L("max"), full(s.max));
  }
  T(o.L("distinct"), isNum(s.distinct) ? (s.distinct_capped ? "≥ " : "") + fmtCount(s.distinct) : "—");
  const since = o.entry.since;
  const meaning = h("div", { class: "an-fpmeaning" },
    m.text ? h("p", { class: "an-mtext" }, codeText(m.text)) : null,
    h("p", { class: "tiny muted" }, m.text ? `— ${m.source_label || ""}` : (m.source_label || "")),
    since && !since.first && since.text ? h("p", { class: "tiny muted", title: since.tip || null }, since.text) : null,
    o.entry.p34 ? h("p", { class: "small an-fpp34" }, h("span", { class: `an-p34 s-${o.entry.p34.state}` }, o.entry.p34.tag), " ", o.entry.p34.tip) : null,
    d.missing_on_task || o.entry.missing_on_task ? h("div", { class: "banner warn small" }, o.FW.missing_on_task || "") : null,
    o.entry.on_task === false && !(d.missing_on_task || o.entry.missing_on_task) && o.FW.on_task_no ? h("p", { class: "small gold" }, o.FW.on_task_no) : null);
  const sections = [];
  if (d.hist && (d.hist.edges || []).length > 1) sections.push(histSection(A, ctx, d, o));
  else if (s.top && s.top.length) sections.push(topSection(ctx, d));
  if (d.drift && (d.drift.points || []).length) sections.push(driftSection(A, ctx, d, o));
  if (d.task) sections.push(taskSection(d, o));
  sections.push(outcomeSection(A, ctx, d, o));
  if ((d.by_class || []).length) sections.push(byClassSection(d, o));
  const tools = (W.tools || []).map(t => ({ ...t, href: safeUrl(t.href, { hash: true }) })).filter(t => t.href);
  const acts = h("div", { class: "an-fpacts" },
    tools.length ? [h("span", { class: "hx-lab" }, W.tools_label || ""), tools.map(t => h("a", { class: "btn sm", href: t.href, tip: t.tip || null,
      onclick: e => { if (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) return; e.preventDefault(); followHash(A, t.href); } }, t.label))] : null,
    h("span", { class: "grow" }), apiButton(d, W));
  const sampled = d.sampled ? sampledText(W.sampled || o.FW.sampled, d) : null;
  put(body, meaning, h("div", { class: "an-fptiles" }, tiles), sampled ? h("p", { class: "tiny muted an-sampled" }, sampled) : null, sections, acts);
}

function sectionHead(title, tip, ...right) {
  return h("div", { class: "an-sechead" }, h("h4", { title: tip || null }, title), h("div", { class: "an-secright" }, right));
}

function histSection(A, ctx, d, o) {
  const W = d.words || {}, col = d.column || d.x, H0 = d.hist;
  const classes = classWords(d.words);
  const edges0 = H0.edges, home = [edges0[0], edges0[edges0.length - 1]];
  const cfgOf = H => {
    const e = H.edges || [], bars = (vals) => e.slice(0, -1).map((x, i) => [x, e[i + 1], vals[i] || 0]);
    const split = H.by_class && Object.keys(H.by_class).length;
    const parts = split ? classes.map(c => ({ id: c.id, label: c.label, color: c.var, tip: c.tip || null, data: bars(H.by_class[c.id] || []) }))
      .filter(p => p.data.some(r => r[2] > 0)) : null;
    return {
      label: `${col} — ${W.hist || ""}`, height: 230,
      x: { type: "num", label: (W.axis || {}).x || col, log: !!H.log, min: home[0], max: home[1] },
      y: { label: (W.axis || {}).y || UI.rows, zero: true, allowLog: true },
      series: parts ? [] : [{ id: "rows", label: UI.rows, kind: "bars", color: seriesColor(col) || SERIES.rows, data: bars(H.counts || []) }],
      stack: parts ? { parts, allowShare: true } : null,
      onView: v => refine(v), onPick: c => pickBin(c), pickHint: UI.pick,
    };
  };
  const slot = h("div", { class: "an-plot" }), wait = h("div", { class: "an-plotwait" });
  const p = ctx.plot(slot, cfgOf(H0));
  const ba = h("p", { class: "tiny muted an-ba" });
  const setBa = H => {
    const lo = isNum(H.below) ? H.below : 0, hi = isNum(H.above) ? H.above : 0;
    ba.hidden = !(lo + hi > 0);
    ba.textContent = lo + hi > 0 ? UI.below_above(lo, hi) : "";
  };
  setBa(H0);
  let seq = 0;
  function refine(v) {
    const my = ++seq;
    if (!v.zoomed) { p.update(cfgOf(H0), { keepView: true }); setBa(H0); return; }
    ctx.poll(`${o.base}${o.log ? "&log=1" : ""}&lo=${encodeURIComponent(v.x0)}&hi=${encodeURIComponent(v.x1)}`, {
      line: wait,
      onReady: dd => {
        if (my !== seq || !dd.hist || (dd.hist.edges || []).length < 2) return;
        p.update(cfgOf(dd.hist), { keepView: true });
        setBa(dd.hist);
      },
      onError: () => {  },
    });
  }
  function pickBin(c) {
    if (!isNum(c.x0) || !isNum(c.x1)) return;
    const last = c.x1 >= home[1];
    ctx.openRows([...A.st.f, [col, "ge", String(c.x0)], [col, last ? "le" : "lt", String(c.x1)]]);
  }
  const logBtn = chip(W.log || "Log", o.log, W.log_tip || null, () => {
    setState(A, { params: { log: o.log ? null : "1" } });
    drawPanel(A, ctx, col, o.panel, o.close);
  }, { "data-fk": "log" });
  return h("section", { class: "an-sec", "data-sec": "hist" }, sectionHead(W.hist, W.hist_tip, logBtn), slot, wait, ba);
}

function topSection(ctx, d) {
  const s = d.stats || {}, top = s.top || [], cats = top.map(t => String(t.value));
  const slot = h("div", { class: "an-plot" });
  ctx.plot(slot, { label: `${d.column || d.x} — ${UI.top}`, height: 210, x: { type: "cat", cats, label: UI.value_col }, y: { label: UI.rows, zero: true },
    series: [{ id: "n", label: UI.rows, kind: "bars", color: SERIES.count, data: top.map(t => [String(t.value), t.n]) }], zoom: false,
    onPick: c => { const v = cats[Math.round(c.x)]; if (v !== undefined) ctx.openRows([...ctx.state.f, [d.column || d.x, "eq", v]]); }, pickHint: UI.pick });
  return h("section", { class: "an-sec", "data-sec": "top" }, sectionHead(UI.top, null), slot);
}

function driftSection(A, ctx, d, o) {
  const W = d.words || {}, col = d.column || d.x, P0 = d.drift.points;
  const home = [P0[0].t0 ?? P0[0].t, P0[P0.length - 1].t1 ?? P0[P0.length - 1].t];
  let pts = P0;
  const cfgOf = list => ({
    label: `${col} — ${W.drift || ""}`, height: 220, x: { type: "num", label: "T", min: home[0], max: home[1] }, y: { label: col },
    series: [
      { id: "band", label: UI.band, kind: "band", color: SERIES.band, data: list.map(p => [p.t, p.p10, p.p90]) },
      { id: "p50", label: UI.median, kind: "line", color: SERIES.median, data: list.map(p => [p.t, p.p50]) },
      { id: "mean", label: UI.mean, kind: "line", color: SERIES.mean, dash: [4, 3], data: list.map(p => [p.t, p.mean]) }],
    onPick: c => {
      const it = (c.items || [])[0], p = it ? pts[it.i] : null;
      if (!p) return;
      const f = isNum(p.t0) && isNum(p.t1) ? [["T", "ge", String(p.t0)], ["T", "lt", String(p.t1)]] : [["T", "eq", String(p.t)]];
      ctx.openRows([...A.st.f, ...f]);
    },
    pickHint: UI.pick_t,
    onView: v => refine(v),
  });
  const slot = h("div", { class: "an-plot" }), wait = h("div", { class: "an-plotwait" });
  const p = ctx.plot(slot, cfgOf(P0));
  const bucketed = P0.some(x => isNum(x.t0) && isNum(x.t1));
  let seq = 0;
  function refine(v) {
    const my = ++seq;
    if (!v.zoomed) { if (pts !== P0) { pts = P0; p.update(cfgOf(P0), { keepView: true }); } return; }
    if (!bucketed) return;
    ctx.poll(`${o.base}&t_lo=${encodeURIComponent(v.x0)}&t_hi=${encodeURIComponent(v.x1)}`, {
      line: wait,
      onReady: dd => {
        const list = dd.drift && dd.drift.points;
        if (my !== seq || !(list || []).length) return;
        pts = list;
        p.update(cfgOf(list), { keepView: true });
      },
      onError: () => {  },
    });
  }
  return h("section", { class: "an-sec", "data-sec": "drift" }, sectionHead(W.drift, W.drift_tip), slot, wait);
}

function taskSection(d, o) {
  const W = d.words || {}, hs = d.stats || {}, ts = d.task || {}, FW = o.FW, sc = {};
  for (const x of FW.scopes || []) sc[x.id] = x.label;
  const num = (hs.kind || ts.kind) === "num" || (hs.kind || ts.kind) === "bool";
  const cols = num ? ["count", "nulls", "mean", "p25", "p50", "p75"] : ["count", "nulls", "distinct"];
  const head = { count: UI.values, nulls: o.L("nulls"), mean: o.L("mean"), p50: o.L("p50"), distinct: o.L("distinct"), p25: "p25", p75: "p75" };
  const ids = isIdCol(d.column || d.x);
  const val = (s, k) => k === "nulls" ? pct(s.null_share) : k === "count" ? (isNum(s.count) ? fmtCount(s.count) : "—")
    : k === "distinct" ? (isNum(s[k]) ? fmtCount(s[k]) : "—") : ids ? fmtId(s[k]) : full(s[k]);
  const missing = !!(d.missing_on_task || o.entry.missing_on_task);
  const taskCells = missing ? [h("td", { class: "muted", colspan: String(cols.length) }, UI.not_on_task)] : cols.map(k => h("td", { class: "num" }, val(ts, k)));
  const scope = d.scope || "history";
  return h("section", { class: "an-sec", "data-sec": "task" }, sectionHead(W.task, W.task_tip),
    h("div", { class: "tablewrap an-short" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, ""), cols.map(k => h("th", { class: "num" }, head[k])))),
      h("tbody", null,
        scope === "task" ? null : h("tr", { "data-row": "scope" }, h("td", null, sc[scope] || sc.history || UI.history), cols.map(k => h("td", { class: "num" }, val(hs, k)))),
        h("tr", { "data-row": "task" }, h("td", null, `${sc.task || UI.task}${d.task_source ? ` (${d.task_source})` : ""}`), taskCells)))));
}

function outcomeSection(A, ctx, d, o) {
  const W = d.words || {}, out = d.outcome;
  const late = W.unsettled_note ? h("p", { class: "tiny muted an-bias an-unsettled-note", "data-unsettled": "1" }, W.unsettled_note) : null;
  const bands = binBand(d.unsettled, d.outcome_unsettled);
  const pw = perWords(W, (A.ov.words || {}).filter_bar || {});
  const perSeg = seg([["deal", pw.deal, pw.tip], ["row", pw.row, pw.tip]], o.per, v => {
    setState(A, { params: { per: v === "deal" ? null : v } });
    drawPanel(A, ctx, d.column || d.x, o.panel, o.close);
  }, pw.tip, "per");
  if (!out || !(out.bins || []).length) {
    const why = (W.outcome_reasons || {})[d.outcome_none] || W.outcome_none || null;
    return why ? h("section", { class: "an-sec", "data-sec": "outcome" }, sectionHead(W.outcome, W.outcome_tip), h("p", { class: "small muted" }, why), late) : null;
  }
  const bins = out.bins, bc = binCats(bins), cats = bc.cats, ub = Array.isArray(W.unsettled_bins) ? W.unsettled_bins : [];
  const tips = bc.tips.map((t, i) => (ub[i] ? `${t} · ${ub[i]}` : t));
  const ylab = ((((A.ov.tools || []).find(t => t.id === "outcome") || {}).params || []).find(p => p.name === "y") || {}).choices;
  const yname = ((ylab || []).find(c => c.id === (out.y || "profit")) || {}).label || out.y || "profit";
  const pickBin = c => {
    const i = Math.round(c.x), b = bins[i];
    if (!b) return;
    const col = d.column || d.x;
    ctx.openRows([...A.st.f, [col, "ge", String(b.lo)], [col, i === bins.length - 1 ? "le" : "lt", String(b.hi)]]);
  };
  const selSlot = h("div", { class: "an-plot" }), outSlot = h("div", { class: "an-plot" });
  ctx.plot(selSlot, {
    label: `${d.column || d.x} — ${W.selection || ""}`, height: 200, zoom: false,
    x: { type: "cat", cats, tips, label: (W.axis || {}).x || d.column }, y: { label: UI.deals, zero: true }, y2: { label: "%", fmt: v => pct(v), zero: true, min: 0, max: 1 },
    xBands: bands,
    series: [
      { id: "deals", label: UI.deals, kind: "bars", color: SERIES.deals, opacity: 0.35, data: bins.map((b, i) => [i, b.deals]) },
      { id: "lab", label: UI.labelled, kind: "line", color: SERIES.labelled, axis: 2, data: bins.map((b, i) => [i, b.labelled_share]) },
      ...(out.chosen_recorded === false ? [] : [{ id: "ch", label: UI.chosen, kind: "line", color: SERIES.chosen, axis: 2, dash: [4, 3], data: bins.map((b, i) => [i, b.chosen_share]) }])],
    onPick: pickBin, pickHint: UI.pick,
  });
  ctx.plot(outSlot, {
    label: `${d.column || d.x} — ${W.outcome || ""}`, height: 200, zoom: false,
    x: { type: "cat", cats, tips, label: (W.axis || {}).x || d.column }, y: { label: yname, zero: true }, y2: { label: "%", fmt: v => pct(v), zero: true, min: 0, max: 1 },
    xBands: bands,
    series: [
      { id: "mean", label: UI.mean, kind: "bars", color: SERIES.profit, neg: SERIES.neg, data: bins.map((b, i) => [i, b.mean]) },
      { id: "p50", label: UI.median, kind: "line", color: SERIES.median, dash: [4, 3], data: bins.map((b, i) => [i, b.p50]) },
      { id: "pos", label: UI.pos, kind: "line", color: SERIES.pos, axis: 2, data: bins.map((b, i) => [i, b.pos_share]) }],
    onPick: pickBin, pickHint: UI.pick,
  });
  const lv = d.labelled_vs_none;
  const corr = [isNum(out.pearson) ? `${UI.pearson} ${r3(out.pearson)}` : null, isNum(out.spearman) ? `${UI.spearman} ${r3(out.spearman)}` : null]
    .filter(Boolean).join(" · ");
  const ids = isIdCol(d.column || d.x), mean = v => ids ? fmtId(v) : full(v);
  const unit = o.per === "row" ? "rows" : "deals";
  return h("section", { class: "an-sec an-outcome", "data-sec": "outcome" },
    sectionHead(W.selection, W.selection_tip, perSeg), selSlot,
    lv ? h("p", { class: "small an-lvn", title: W.labelled_vs_none_tip || null }, h("b", null, W.labelled_vs_none || ""), " — ",
      `${UI.smd} ${r3(lv.smd)} · ${UI.with}: ${UI.mean.toLowerCase()} ${mean(lv.labelled_mean)} (${fmtCount(lv.labelled_n)}) · ${UI.without}: ${mean(lv.none_mean)} (${fmtCount(lv.none_n)})`) : null,
    sectionHead(W.outcome, W.outcome_tip), outSlot,
    corr ? h("p", { class: "small dim an-corr" }, corr) : null,
    biasNote({ text: W.biased || W.bias || "", n: out.n, of: out.deals, unit }),
    late,
    W.judge ? h("p", { class: "tiny muted an-bias" }, codeText(W.judge)) : null);
}

function byClassSection(d, o) {
  const W = d.words || {}, names = new Map(classWords(d.words).map(c => [c.id, c]));
  return h("section", { class: "an-sec", "data-sec": "by_class" }, sectionHead(W.by_class, W.by_class_tip),
    h("div", { class: "tablewrap an-short" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", null, UI.cls), h("th", { class: "num" }, d.per === "row" ? UI.rows : UI.deals),
        h("th", { class: "num" }, o.L("mean")), h("th", { class: "num" }, o.L("p50")))),
      h("tbody", null, d.by_class.map(r => {
        const c = names.get(r.cls) || { label: r.cls, var: "--ink3" };
        return h("tr", { "data-cls": r.cls }, h("td", { title: c.tip || null }, h("i", { class: "an-sw", style: { background: `var(${c.var})` } }), c.label),
          h("td", { class: "num" }, fmtCount(r.n)), h("td", { class: "num" }, full(r.mean)), h("td", { class: "num" }, full(r.p50)));
      })))));
}

function vRows(el, A, ctx) {
  const st = A.st, P = st.params;
  if (!(A.ov.tables || []).some(t => t.present)) { put(el, emptyBox(A.ov.empty.title, A.ov.empty.text)); return; }
  const limit = PAGE_SIZES.includes(+P.limit) ? +P.limit : 50, offset = Math.max(0, +P.offset || 0), sample = Math.max(0, Math.min(1000, +P.sample || 0));
  const q = new URLSearchParams(filterQuery(st));
  if (P.columns) q.set("columns", P.columns);
  if (P.sort) q.set("sort", P.sort);
  if (P.desc === "1") q.set("desc", "1");
  if (sample) { q.set("sample", String(sample)); q.set("seed", P.seed || "1"); }
  else { q.set("offset", String(offset)); q.set("limit", String(limit)); }
  const card = h("div", { class: "card an-rows" });
  const tools = h("div", { class: "an-rtools" });
  const head = h("div", { class: "an-cardhead" }, h("h3", null, "—"));
  const tableSlot = h("div", { class: "an-rtable" }, h("div", { class: "an-skel", style: { height: "260px" } }));
  const pager = h("div", { class: "an-pager" }), acts = h("div", { class: "an-racts" }), out = h("div", { class: "an-exout" });
  put(card, head, tools, tableSlot, pager, acts, out);
  put(el, card);
  const redo = patch => { setState(A, { params: patch }); renderView(A); };
  drawRowTools(A, ctx, tools, { limit, sample, redo });
  ctx.poll(`businesses/${A.b.id}/analyst/rows?${q}`, {
    line: tableSlot,
    onReady: d => {
      if (!sample && isNum(d.matched) && offset > 0 && offset >= d.matched) {
        redo({ offset: d.matched > limit ? Math.floor((d.matched - 1) / limit) * limit : null });
        return;
      }
      const W = d.words || {};
      put(head, h("h3", null, W.title || "Rows", h("span", { class: "hx-sub" }, W.matched || "")), apiButton(d, W));
      const elsewhere = d.matched === 0 && st.table === "menus" && st.rows === "task" && (A.ov.tables || []).some(t => t.name === "current_menu" && t.present);
      put(tableSlot, W.sampled ? h("p", { class: "tiny muted" }, W.sampled) : null,
        elsewhere ? h("div", { class: "banner warn small an-nomatch" }, h("div", { class: "grow" }, UI.task_elsewhere),
          h("button", { type: "button", class: "btn sm", "data-fk": "task-open", tip: UI.task_open_tip, onclick: () => changeTable(A, "current_menu") }, UI.task_open)) : null,
        rowsTable(A, ctx, d));
      if (!sample && isNum(d.matched) && (d.matched > limit || offset > 0)) {
        const a = offset + 1, z = Math.min(offset + limit, d.matched);
        put(pager,
          h("button", { type: "button", class: "btn sm", "data-fk": "prev", disabled: offset <= 0 || null, tip: UI.prev_tip, onclick: () => redo({ offset: Math.max(0, offset - limit) || null }) }, UI.prev),
          h("span", { class: "small muted an-range" }, UI.range(a, z, d.matched)),
          h("button", { type: "button", class: "btn sm", "data-fk": "next", disabled: offset + limit >= d.matched || null, tip: UI.next_tip, onclick: () => redo({ offset: offset + limit }) }, UI.next));
      } else put(pager);
      const ex = d.export || {};
      const kinds = d.kinds || [], cells = (r, i) => (Array.isArray(r) ? r : (d.columns || []).map(c => r[c])).map((v, j) => {
        const k = infOf(v);
        return k && (kinds[j] === "num" || typeof v === "number") ? (k > 0 ? Infinity : -Infinity) : v;
      });
      put(acts,
        h("button", { type: "button", class: "btn sm", "data-fk": "rcsv", tip: W.csv_tip || null, onclick: () => saveFile(`${stemOf(A.b.name)}-${d.table || st.table}-rows.csv`, csvText([d.columns || [], ...(d.rows || []).map(cells)])) }, W.csv || "CSV"),
        relApi(ex.csv_api) ? h("span", { class: "an-exgrp" }, h("span", { class: "tiny muted", title: W.export_tip || null }, W.export_label),
          h("button", { type: "button", class: "btn sm", "data-fk": "excsv", tip: W.export_tip || null, onclick: busy(() => runExport(A, ctx, ex.csv_api, out)) }, "CSV"),
          h("button", { type: "button", class: "btn sm", "data-fk": "expq", tip: W.export_tip || null, onclick: busy(() => runExport(A, ctx, ex.parquet_api, out)) }, "Parquet")) : null);
      focusBack(A);
    },
    onError: e => { put(tableSlot, errBanner(e)); put(head, h("h3", null, "Rows")); },
  });
}

function drawRowTools(A, ctx, box, { limit, sample, redo }) {
  const P = A.st.params, table = A.st.table;
  const chosen = P.columns ? P.columns.split(",").filter(Boolean) : null;
  const colsBtn = h("button", { type: "button", class: "btn sm an-colsbtn", "data-fk": "cols", "aria-haspopup": "dialog", tip: UI.cols_tip, onclick: e => colsPicker(A, ctx, e.currentTarget, chosen, redo) },
    UI.cols_btn(chosen ? chosen.length : "…"));
  const sortSel = h("select", { class: "an-sel", "data-fk": "sort", tip: UI.sort_tip, "aria-label": UI.sort, onchange: e => redo({ sort: e.target.value || null, offset: null }) },
    h("option", { value: "" }, UI.file_order));
  const desc = chip(UI.desc, P.desc === "1", UI.desc_tip, () => redo({ desc: P.desc === "1" ? null : "1", offset: null }), { "data-fk": "desc" });
  const size = h("select", { class: "an-sel", "data-fk": "limit", tip: UI.per_page_tip, "aria-label": UI.per_page, disabled: sample ? true : null, onchange: e => redo({ limit: e.target.value, offset: null }) },
    PAGE_SIZES.map(n => h("option", { value: String(n), selected: n === limit || null }, String(n))));
  const sIn = h("input", { type: "number", min: "0", max: "1000", step: "1", class: "an-num", "data-fk": "sample", value: sample ? String(sample) : "", placeholder: "0",
    tip: UI.sample_tip, "aria-label": UI.sample, onchange: e => redo({ sample: +e.target.value > 0 ? String(Math.min(1000, Math.round(+e.target.value))) : null, offset: null }) });
  const seedIn = sample ? h("input", { type: "number", min: "0", step: "1", class: "an-num", "data-fk": "seed", value: P.seed || "1", tip: UI.seed_tip, "aria-label": UI.seed_tip,
    onchange: e => redo({ seed: String(Math.max(0, Math.round(+e.target.value || 0))) }) }) : null;
  const newS = sample ? h("button", { type: "button", class: "btn sm", "data-fk": "newsample", tip: UI.new_sample_tip, onclick: () => redo({ seed: String(1 + Math.floor(Math.random() * 1e6)) }) }, "New sample") : null;
  const off = sample ? h("button", { type: "button", class: "btn sm ghost", "data-fk": "off", tip: UI.off_tip, onclick: () => { pendFocus(A, "sample", null, true); redo({ sample: null, seed: null }); } }, UI.off) : null;
  put(box, colsBtn,
    h("label", { class: "an-field" }, h("span", { class: "hx-lab" }, UI.sort), sortSel), desc,
    h("label", { class: "an-field" }, h("span", { class: "hx-lab" }, UI.per_page), size),
    h("label", { class: "an-field" }, h("span", { class: "hx-lab" }, UI.sample), sIn),
    seedIn ? h("label", { class: "an-field" }, h("span", { class: "hx-lab" }, "Seed"), seedIn) : null, newS, off);
  loadFeatures(A, table).then(d => {
    if (!ctx.alive() || A.st.table !== table) return;
    const cols = ((d && d.columns) || []).map(c => c.name);
    for (const c of cols) sortSel.appendChild(h("option", { value: c, selected: c === P.sort || null }, c));
    if (!chosen) colsBtn.firstChild.textContent = UI.cols_btn(Math.min(60, cols.length));
    colsBtn._all = cols;
  }, () => {  });
  focusBack(A);
}

function colsPicker(A, ctx, anchor, chosen, redo) {
  const all = anchor._all || [];
  const on = new Set(chosen || all.slice(0, 60));
  const list = h("div", { class: "an-colslist" });
  const find = h("input", { type: "search", class: "an-search", placeholder: UI.cols_search, "aria-label": UI.cols_search,
    oninput: () => fill() });
  const fill = () => {
    const q = find.value.trim().toLowerCase();
    put(list, all.filter(c => !q || c.toLowerCase().includes(q)).map(c => h("label", { class: "an-colitem" },
      h("input", { type: "checkbox", checked: on.has(c), onchange: e => { if (e.target.checked) on.add(c); else on.delete(c); } }), h("span", { class: "mono" }, c))));
  };
  fill();
  const box = h("div", { class: "an-colspop" }, find,
    h("div", { class: "row an-colsacts" },
      h("button", { type: "button", class: "btn sm ghost", tip: UI.cols_tip, onclick: () => { all.slice(0, 60).forEach(c => on.add(c)); fill(); } }, UI.cols_all),
      h("button", { type: "button", class: "btn sm ghost", tip: UI.cols_tip, onclick: () => { on.clear(); fill(); } }, UI.cols_none)),
    list,
    h("div", { class: "row an-colsacts" }, h("button", { type: "button", class: "btn sm primary", tip: UI.apply_tip, onclick: () => {
      const pickd = all.filter(c => on.has(c)).slice(0, 60);
      pendFocus(A, "cols", null, true);
      closeP();
      redo({ columns: pickd.length && pickd.length < all.length ? pickd.join(",") : null, offset: null, sort: null });
    } }, UI.apply)));
  box.addEventListener("keydown", e => {
    if (e.key !== "Tab") return;
    const f = [...box.querySelectorAll("input, button")].filter(x => !x.disabled && x.getClientRects().length);
    if (!f.length) return;
    const i = f.indexOf(document.activeElement);
    if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
    else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
  });
  const closeP = popover(anchor, box, { cls: "an-pop", onClose: why => {
    if (why === "outside") return;
    setTimeout(() => { const a = document.activeElement; if ((!a || a === document.body) && anchor.isConnected) anchor.focus({ preventScroll: true }); else focusBack(A); }, 0);
  } });
  setTimeout(() => find.focus(), 0);
}

function rowsTable(A, ctx, d) {
  const cols = d.columns || [], kinds = d.kinds || [], rows = d.rows || [];
  const keyAt = cols.indexOf("key"), menuAt = (d.table || A.st.table) === "menus" || (d.table || A.st.table) === "current_menu" ? cols.indexOf("menu") : -1;
  const isNumCol = i => kinds[i] === "num" || kinds[i] === "bool";
  const cell = (v, i) => {
    if (v === null || v === undefined || v === "") return h("td", { class: "an-null" + (isNumCol(i) ? " num" : "") }, "—");
    if (isNumCol(i) && infOf(v)) return h("td", { class: "num an-inf", title: UI.infinite }, infText(v));
    if (i === keyAt) return h("td", null, h("button", { type: "button", class: "an-link mono", tip: UI.key_tip, onclick: () => ctx.openItem(String(v)) }, String(v)));
    if (i === menuAt && String(v) !== "0") {
      return h("td", { class: "mono" }, h("a", { href: `#/b/${A.b.id}/history_menus?hmenu=${encodeURIComponent(String(v))}`, title: UI.menu_tip }, String(v)));
    }
    const t = typeof v === "object" ? JSON.stringify(v) : String(v);
    return h("td", { class: isNumCol(i) ? "num" : t.length > 40 ? "an-long" : null, title: t.length > 40 ? t : null }, t.length > 120 ? t.slice(0, 119) + "…" : t);
  };
  return h("div", { class: "tablewrap an-rwrap" }, h("table", { class: "t an-rtab" },
    h("thead", null, h("tr", null, cols.map((c, i) => h("th", { class: isNumCol(i) ? "num" : null }, c)))),
    h("tbody", null, rows.map(r => h("tr", null, (Array.isArray(r) ? r : cols.map(c => r[c])).map(cell))))));
}

async function vRaw(el, A, ctx) {
  const st = A.st, P = st.params, path = st.path || "";
  const sort = ["name", "size", "mtime"].includes(P.sort) ? P.sort : "name", offset = Math.max(0, +P.offset || 0);
  const q = new URLSearchParams({ path, sort, offset: String(offset), limit: String(RAW_PAGE) });
  if (P.desc === "1") q.set("desc", "1");
  const card = h("div", { class: "card an-raw" }, h("div", { class: "an-skel", style: { height: "220px" } }));
  const prev = h("div", { class: "an-previewslot" });
  put(el, card, prev);
  let d;
  try { d = await api(`businesses/${A.b.id}/analyst/raw?${q}`); }
  catch (e) {
    if (stale(ctx.nav) || !ctx.life.alive()) return;
    put(card, h("h3", null, (A.ov.raw || {}).title || ""), errBanner(e),
      path ? h("button", { type: "button", class: "btn sm", tip: UI.raw_open_tip, onclick: () => go(A, "raw", { path: null, params: { offset: null, file: null } }) }, UI.raw_open) : null);
    return;
  }
  if (stale(ctx.nav) || !ctx.life.alive()) return;
  const W = d.words || {}, C = W.columns || {}, CT = W.column_tips || {}, pg = W.pager || {};
  const to = (p, extra = {}) => { pendFocus(A, "here", null, true); go(A, "raw", { path: p || null, params: { offset: null, file: null, ...extra } }); };
  const crumbs = h("nav", { class: "an-crumbs", "aria-label": W.title || null }, (d.parts || []).map((x, i) => [
    i ? h("span", { class: "muted", "aria-hidden": "true" }, " / ") : null,
    i === d.parts.length - 1 ? h("b", { class: "mono", title: x.tip || null, tabindex: "-1", "data-fk": "here", "aria-current": "location" }, x.name)
      : h("button", { type: "button", class: "an-link mono", "data-fk": `crumb-${i}`, tip: x.tip || x.path || null, onclick: () => to(x.path) }, x.name)]));
  const sortSeg = seg((W.sorts || []).map(s => [s.id, s.label, W.sort_tip]), sort, v => { setState(A, { params: { sort: v === "name" ? null : v, offset: null } }); renderView(A); }, W.sort_tip, "rsort");
  const descChip = chip(P.desc === "1" ? "↓" : "↑", P.desc === "1", UI.desc_raw_tip, () => { setState(A, { params: { desc: P.desc === "1" ? null : "1", offset: null } }); renderView(A); }, { "data-fk": "rdesc" });
  const th = (k, num) => h("th", { class: num ? "num" : null, title: CT[k] || null }, C[k] || k);
  const rows = [
    ...(d.dirs || []).map(x => h("tr", { class: "an-dir" },
      h("td", null, h("button", { type: "button", class: "an-link an-dname", "data-fk": `dir-${x.path}`, tip: CT.name || null, onclick: () => to(x.path) }, h("span", { class: "an-ico", "aria-hidden": "true" }, "▸"), x.name, "/")),
      h("td", { class: "num" }, x.bytes_text + (x.partial ? "+" : "")),
      h("td", { class: "num" }, isNum(x.files) ? int(x.files) + (x.partial ? "+" : "") : "—"),
      h("td", { class: "muted small", title: CT.newest || null }, x.newest_text || ""), h("td", null, ""))),
    ...(d.files || []).map(x => h("tr", { class: "an-file" + (x.blocked ? " blocked" : "") + (P.file === x.path ? " on" : ""), "data-path": x.path },
      h("td", null, h("span", { class: "mono an-fname" }, x.name), " ", h("span", { class: "tiny muted an-kind", title: CT.kind || null }, x.kind_label || x.kind || "")),
      h("td", { class: "num" }, x.bytes_text),
      h("td", { class: "num muted" }, ""),
      h("td", { class: "muted small" }, x.modified_text || ""),
      h("td", { class: "an-facts2" }, x.blocked ? h("span", { class: "tiny muted an-blocked" }, x.blocked_text || W.blocked || "")
        : [relApi(x.preview_api) ? h("button", { type: "button", class: "btn sm", "data-fk": `prev-${x.path}`, tip: W.preview_tip || null, onclick: busy(() => {
          setState(A, { params: { file: x.path } });
          for (const tr of card.querySelectorAll("tr.an-file")) tr.classList.toggle("on", tr.dataset.path === x.path);
          return showPreview(A, ctx, x, prev, W);
        }) }, W.preview || "Preview") : null,
        relApi(x.download_url) ? h("a", { class: "btn sm ghost", href: x.download_url, download: "", tip: W.file_tip || null }, W.file || "Download") : null]))),
  ];
  const total = (d.total_dirs || 0) + (d.total_files || 0);
  const pager = total > RAW_PAGE ? h("div", { class: "an-pager" },
    h("button", { type: "button", class: "btn sm", "data-fk": "prev", disabled: offset <= 0 || null, tip: pg.prev_tip || UI.prev_tip, onclick: () => { setState(A, { params: { offset: Math.max(0, offset - RAW_PAGE) || null } }); renderView(A); } }, pg.prev || UI.prev),
    h("span", { class: "small muted an-range" }, (pg.range || "{a}–{b} of {n}").replace("{a}", int(offset + 1)).replace("{b}", int(Math.min(offset + RAW_PAGE, total))).replace("{n}", int(total))),
    h("button", { type: "button", class: "btn sm", "data-fk": "next", disabled: offset + RAW_PAGE >= total || null, tip: pg.next_tip || UI.next_tip, onclick: () => { setState(A, { params: { offset: offset + RAW_PAGE } }); renderView(A); } }, pg.next || UI.next)) : null;
  put(card,
    h("div", { class: "an-cardhead" }, h("h3", null, W.title, h("span", { class: "hx-sub" }, d.summary || "")), h("div", { class: "row an-rawsort" }, sortSeg, descChip)),
    crumbs,
    W.budget ? h("p", { class: "tiny gold" }, W.budget) : null,
    rows.length ? h("div", { class: "tablewrap an-rawwrap" }, h("table", { class: "t an-rawtab" },
      h("thead", null, h("tr", null, th("name"), th("size", true), th("files", true), th("modified"), h("th", null, ""))),
      h("tbody", null, rows))) : h("div", { class: "empty small" }, (A.ov.raw || {}).text || ""),
    pager);
  focusBack(A);
  const want = P.file && (d.files || []).find(x => x.path === P.file);
  if (want && !want.blocked) showPreview(A, ctx, want, prev, W);
}

async function showPreview(A, ctx, f, slot, W) {
  const card = h("div", { class: "card an-preview", "data-path": f.path }, h("div", { class: "an-cardhead" }, h("h3", null, h("span", { class: "mono" }, f.name))),
    h("div", { class: "an-skel", style: { height: "160px" } }));
  put(slot, card);
  let d;
  try { d = await api(String(f.preview_api).replace(/^api\//, "")); }
  catch (e) {
    if (stale(ctx.nav) || !ctx.life.alive() || !card.isConnected) return;
    put(card, h("div", { class: "an-cardhead" }, h("h3", null, h("span", { class: "mono" }, f.name))), errBanner(e));
    return;
  }
  if (stale(ctx.nav) || !ctx.life.alive() || !card.isConnected) return;
  const dl = relApi(d.download_url);
  const types = (d.table && d.table.types) || [], prow = (d.table && d.table.rows) || [];
  const NUMRE = /^\s*[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?\s*$/;
  const numCol = (d.table && d.table.columns || []).map((c, i) => /^(int|uint|float|double|decimal|num|number)/i.test(String(types[i] || ""))
    || (!types[i] && prow.some(r => r[i] !== null && r[i] !== "") && prow.every(r => r[i] === null || r[i] === undefined || r[i] === "" || typeof r[i] === "number" || NUMRE.test(String(r[i])))));
  const numAt = i => !!numCol[i];
  const typedNum = i => /^(float|double|decimal|num|number)/i.test(String(types[i] || ""));
  const cellOf = (v, i) => typedNum(i) && infOf(v) ? h("td", { class: "num an-inf", title: UI.infinite }, infText(v))
    : h("td", { class: numAt(i) || typeof v === "number" ? "num" : null }, v === null || v === undefined ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));
  const tbl = d.table && (d.table.columns || []).length ? h("div", { class: "tablewrap an-short" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, d.table.columns.map((c, i) => h("th", { class: numAt(i) ? "num" : null, title: types[i] || null }, String(c))))),
    h("tbody", null, (d.table.rows || []).map(r => h("tr", null, r.map(cellOf)))))) : null;
  const rawText = d.head ? h("pre", { class: "an-pre an-head64" }, d.head) : null;
  put(card,
    h("div", { class: "an-cardhead" }, h("h3", null, h("span", { class: "mono" }, d.name || f.name), h("span", { class: "hx-sub" }, [d.kind_label, d.bytes_text].filter(Boolean).join(" · "))),
      dl ? h("a", { class: "btn sm", href: dl, download: "", tip: W.file_tip || null }, W.file || "Download") : null),
    h("p", { class: "tiny muted mono" }, d.path),
    d.note ? h("p", { class: "small gold" }, d.note) : null,
    tbl,
    (d.outline || []).length ? h("pre", { class: "an-pre an-outline" }, d.outline.join("\n")) : null,
    rawText && tbl ? h("details", { class: "an-rawtext" }, h("summary", { tip: UI.raw_text_tip }, UI.raw_text), rawText) : rawText);
  if (typeof card.scrollIntoView === "function") card.scrollIntoView({ block: "nearest" });
}
