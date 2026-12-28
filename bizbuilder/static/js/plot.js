import { h, isNum, debounce, TOUCH } from "./core.js";
import { sheet } from "./sheet.js";
const CSS_V = "1";
import { palette, niceTicks } from "./orderbook.js";

export function stylesheet() {
  if (typeof document === "undefined") return;
  if (!document.querySelector('link[href$="css/plot.css"]')) {
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/plot.css" }));
  }
  sheet("plot", CSS_V);
}

const KINDS = new Set(["line", "step", "area", "points", "bars", "band"]);
const COLORS = ["--blue", "--gold", "--green", "--violet", "--cyan", "--red", "--ink2", "--lb-speculated"];
const LAYER = { band: 0, area: 1, bars: 2, line: 3, step: 3, points: 4 };
const KIND_WORD = { line: "line", step: "steps", area: "area", points: "points", bars: "bars", band: "band", stack: "stacked bars" };
const HINT = TOUCH ? "Pinch to zoom · drag sideways to pan once zoomed · tap for values"
  : "Drag to zoom · Shift-drag to pan · double-click to reset · Ctrl+wheel zooms";
const LINKS = new Map();
const MIN = 60, HOUR = 3600, DAY = 86400;
const TSTEP = [1, 2, 5, 10, 15, 30, MIN, 2 * MIN, 5 * MIN, 10 * MIN, 15 * MIN, 30 * MIN, HOUR, 2 * HOUR, 3 * HOUR,
  6 * HOUR, 12 * HOUR, DAY, 2 * DAY, 7 * DAY, 14 * DAY];
const MSTEP = [1, 2, 3, 6, 12, 24, 60, 120, 240, 600];
const PICK_MS = 260;
const NEAR_PX = 40;
let SEQ = 0;

export function fmtNum(v, full = false, digits = 3) {
  if (v === Infinity) return "∞";
  if (v === -Infinity) return "−∞";
  if (!isNum(v)) return "—";
  const a = Math.abs(v), p = Math.max(1, Math.min(15, Math.round(+digits) || 3));
  if (a >= 1e15 || (a > 0 && a < 1e-4)) return expo(v, full ? Math.max(6, p) : p);
  if (!full && a >= 1000) {
    const U = [[1e3, "k"], [1e6, "M"], [1e9, "B"], [1e12, "T"]];
    let u = U.findIndex(([d]) => a < d * 1000);
    if (u < 0) u = U.length - 1;
    let q = +(v / U[u][0]).toPrecision(p);
    if (Math.abs(q) >= 1000 && u < U.length - 1) q = +(v / U[++u][0]).toPrecision(p);
    return `${q}${U[u][1]}`;
  }
  if (Number.isInteger(v)) return full ? v.toLocaleString("en-US") : String(v);
  if (full && a >= 1) {
    const d = Math.max(0, 6 - Math.floor(Math.log10(a)) - 1);
    return v.toLocaleString("en-US", { maximumFractionDigits: d });
  }
  return String(+v.toPrecision(6));
}
const expo = (v, p) => (+v.toPrecision(p)).toExponential().replace("e+", "e");
export function fmtId(v) {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "number") {
    if (v !== v) return "—";
    if (!isFinite(v)) return v > 0 ? "∞" : "−∞";
    return Number.isInteger(v) && Math.abs(v) >= 1e21 ? BigInt(v).toString() : String(v);
  }
  return String(v);
}
export const fmtCount = v => isNum(v) ? (Number.isInteger(v) && Math.abs(v) < 1e15 ? v.toLocaleString("en-US") : fmtNum(v, true)) : fmtNum(v);
export const fmtShort = v => !isNum(v) ? fmtNum(v)
  : Math.abs(v) >= 1000 || (v !== 0 && Math.abs(v) < 1e-4) ? fmtNum(v) : String(+v.toPrecision(4));
export function binCats(bins, o = {}) {
  const lo = o.lo || "lo", hi = o.hi || "hi", list = bins || [];
  const tips = list.map(b => `${fmtNum(b[lo], true)} – ${fmtNum(b[hi], true)}`);
  for (let p = 3; p <= 15; p++) {
    const f = v => !isNum(v) ? fmtNum(v) : Math.abs(v) >= 1000 || (v !== 0 && Math.abs(v) < 1e-4) ? fmtNum(v, false, p)
      : String(+v.toPrecision(Math.max(p, 4)));
    const cats = list.map(b => `${f(b[lo])}–${f(b[hi])}`);
    if (new Set(cats).size === cats.length && list.every(b => b[lo] === b[hi] || f(b[lo]) !== f(b[hi]))) return { cats, tips };
  }
  return { cats: list.map(b => `${fmtNum(b[lo], true)}–${fmtNum(b[hi], true)}`), tips };
}
export const SERIES = Object.freeze({ price: "--gold", cost: "--blue", profit: "--green", neg: "--red", count: "--ink2",
  deals: "--ink2", rows: "--ink2", chosen: "--violet", taken: "--violet", labelled: "--cyan", mean: "--gold",
  median: "--ink", band: "--blue", fit: "--ink", pos: "--blue" });
export const QUAL = Object.freeze(["#F0A0C0", "#C8D46A", "#C9A27A", "#E7E9EE", "#4FA39A", "#E2D27A", "#D58BC8"]);
export function seriesColor(name) {
  const n = String(name || "").toLowerCase();
  if (/(^|_)price$/.test(n)) return SERIES.price;
  if (/(^|_)cost$/.test(n)) return SERIES.cost;
  if (/(^|_)profit$/.test(n)) return SERIES.profit;
  return null;
}

export function csvCell(v) {
  if (v === null || v === undefined) return "";
  if (typeof v === "number") return isFinite(v) ? String(v) : v === Infinity ? "inf" : v === -Infinity ? "-inf" : "";
  let s = v instanceof Date ? v.toISOString() : String(v);
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return /[",\r\n]/.test(s) || /^\s|\s$/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}
export const csvText = rows => rows.map(r => r.map(csvCell).join(",")).join("\r\n") + "\r\n";

export function saveFile(name, data, type = "text/csv;charset=utf-8") {
  const blob = typeof Blob !== "undefined" && data instanceof Blob ? data : new Blob([data], { type });
  const url = URL.createObjectURL(blob);
  const a = h("a", { href: url, download: name, style: { display: "none" } });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

const stemOf = label => String(label || "plot").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase()
  .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "plot";

function lower(a, v, n) {
  let lo = 0, hi = n;
  while (lo < hi) { const m = (lo + hi) >> 1; if (a[m] < v) lo = m + 1; else hi = m; }
  return lo;
}
function upper(a, v, n) {
  let lo = 0, hi = n;
  while (lo < hi) { const m = (lo + hi) >> 1; if (a[m] <= v) lo = m + 1; else hi = m; }
  return lo;
}
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const toNum = v => typeof v === "number" ? v : v === null || v === undefined || v === "" ? NaN : +v;
const lerp = (xa, ya, xb, yb, x) => xb === xa ? ya : ya + (yb - ya) * (x - xa) / (xb - xa);
const tidy = v => +(+v).toPrecision(12);

function numTicks(lo, hi, n, log) {
  if (!(hi > lo)) return [];
  const eps = (hi - lo) * 1e-9;
  if (!log) {
    let t = niceTicks(lo, hi, n).filter(v => v >= lo - eps && v <= hi + eps);
    if (t.length < 2) t = niceTicks(lo, hi, n * 2.5).filter(v => v >= lo - eps && v <= hi + eps);
    return t.map(v => ({ t: v, v }));
  }
  const out = [];
  for (let e = Math.ceil(lo - eps); e <= Math.floor(hi + eps); e++) out.push({ t: e, v: 10 ** e });
  if (hi - lo < 2.2) {
    for (let e = Math.floor(lo); e <= Math.ceil(hi); e++) for (const m of [2, 5]) {
      const t = e + Math.log10(m);
      if (t >= lo && t <= hi) out.push({ t, v: m * 10 ** e });
    }
  }
  if (out.length >= 2) return out.sort((a, b) => a.t - b.t);
  return niceTicks(10 ** lo, 10 ** hi, n).filter(v => v > 0).map(v => ({ t: Math.log10(v), v })).filter(o => o.t >= lo - eps && o.t <= hi + eps);
}

function timeTicks(t0, t1, n) {
  const raw = (t1 - t0) / Math.max(1, n), out = [];
  const st = TSTEP.find(s => s >= raw);
  if (st) {
    const off = st >= 7 * DAY ? 4 * DAY : 0;
    for (let t = Math.ceil((t0 - off) / st) * st + off; t <= t1 && out.length < 400; t += st) out.push(t);
    return { ticks: out, unit: st < MIN ? "s" : st < DAY ? "m" : "d" };
  }
  const ms = MSTEP.find(m => m * 30.44 * DAY >= raw) || 1200;
  const d0 = new Date(t0 * 1000);
  let i = Math.ceil((d0.getUTCFullYear() * 12 + d0.getUTCMonth()) / ms) * ms;
  for (let k = 0; k < 400; k++, i += ms) {
    const t = Date.UTC(Math.floor(i / 12), i % 12, 1) / 1000;
    if (t < t0) continue;
    if (t > t1) break;
    out.push(t);
  }
  return { ticks: out, unit: ms >= 12 ? "y" : "mo" };
}
function timeLabels(ticks, unit) {
  let prev = null;
  return ticks.map(t => {
    const s = new Date(t * 1000).toISOString(), ymd = s.slice(0, 10);
    let l;
    if (unit === "y") l = s.slice(0, 4);
    else if (unit === "mo") l = s.slice(0, 7);
    else if (unit === "d") l = prev === null || prev.slice(0, 4) !== s.slice(0, 4) ? ymd : s.slice(5, 10);
    else {
      const hm = unit === "s" ? s.slice(11, 19) : s.slice(11, 16);
      l = prev === null || prev.slice(0, 10) !== ymd ? `${s.slice(5, 10)} ${hm}` : hm;
    }
    prev = s;
    return l;
  });
}
function timeFull(t) {
  if (!isNum(t)) return "—";
  const s = new Date(t * 1000).toISOString();
  if (s.slice(11, 19) === "00:00:00") return s.slice(0, 10);
  return `${s.slice(0, 10)} ${s.slice(11, s.slice(17, 19) === "00" ? 16 : 19)} UTC`;
}
function tickLabels(ticks, f) {
  if (f) return ticks.map(o => String(f(o.v)));
  const short = ticks.map(o => fmtNum(o.v));
  return new Set(short).size < short.length ? ticks.map(o => fmtNum(o.v, true)) : short;
}

function makeGrid(cap) {
  const G = { n: 0, k: new Int32Array(cap), i: new Int32Array(cap), x: new Float32Array(cap), y: new Float32Array(cap) };
  G.add = (k, i, x, y) => { const j = G.n++; G.k[j] = k; G.i[j] = i; G.x[j] = x; G.y[j] = y; };
  return G;
}
function indexGrid(G, W, H) {
  const C = 12, cols = Math.ceil(W / C) + 1, rows = Math.ceil(H / C) + 1, start = new Int32Array(cols * rows + 1);
  const cell = new Int32Array(G.n);
  for (let j = 0; j < G.n; j++) {
    const c = clamp(Math.floor(G.y[j] / C), 0, rows - 1) * cols + clamp(Math.floor(G.x[j] / C), 0, cols - 1);
    cell[j] = c; start[c + 1]++;
  }
  for (let c = 0; c < cols * rows; c++) start[c + 1] += start[c];
  const fill = start.slice(0, cols * rows), order = new Int32Array(G.n);
  for (let j = 0; j < G.n; j++) order[fill[cell[j]]++] = j;
  Object.assign(G, { C, cols, rows, start, order });
}
function gridNear(G, px, py, R) {
  if (!G || !G.n || !G.order) return -1;
  const C = G.C, cx = Math.floor(px / C), cy = Math.floor(py / C), rr = Math.ceil(R / C);
  let best = -1, bd = R * R;
  for (let yy = Math.max(0, cy - rr); yy <= Math.min(G.rows - 1, cy + rr); yy++) {
    for (let xx = Math.max(0, cx - rr); xx <= Math.min(G.cols - 1, cx + rr); xx++) {
      const c = yy * G.cols + xx;
      for (let q = G.start[c]; q < G.start[c + 1]; q++) {
        const j = G.order[q], dx = G.x[j] - px, dy = G.y[j] - py, d = dx * dx + dy * dy;
        if (d <= bd) { bd = d; best = j; }
      }
    }
  }
  return best;
}

function verts(xs, ys, i0, i1, XP, YP, dense, step, connect) {
  const runs = [];
  let cur = null, col = NaN, f = 0, lo = 0, hi = 0, last = 0;
  const end = () => { if (cur && cur.length >= 2) runs.push(cur); cur = null; };
  const flush = () => {
    if (col !== col) return;
    if (!cur) cur = [col, f];
    else { if (step) cur.push(col, cur[cur.length - 1]); cur.push(col, f); }
    if (lo !== f || hi !== f) cur.push(col, lo, col, hi);
    if (last !== cur[cur.length - 1]) cur.push(col, last);
    col = NaN;
  };
  for (let i = i0; i <= i1; i++) {
    const y = ys[i], py = y === y ? YP(y) : NaN;
    if (py !== py) { if (dense) flush(); if (!connect) end(); continue; }
    const px = XP(xs[i]);
    if (px !== px) continue;
    if (!dense) {
      if (!cur) cur = [px, py];
      else { if (step) cur.push(px, cur[cur.length - 1]); cur.push(px, py); }
      continue;
    }
    const c = Math.round(px);
    if (c !== col) { flush(); col = c; f = lo = hi = last = py; }
    else { if (py < lo) lo = py; if (py > hi) hi = py; last = py; }
  }
  if (dense) flush();
  end();
  return runs;
}

export function plot(root, cfg) {
  stylesheet();
  if (root._pl) root._pl.destroy();
  const S = { c: null, xt: "num", cats: null, xlog: false, P: [], K: null, home: [0, 1], vx: [0, 1], vy: null,
    ylog: false, share: false, userLog: null, userShare: null, hidden: new Set(), known: new Set(), L: null, dpr: 1,
    hover: null, hit: null, sticky: false, kb: null, sel: null, drag: null, touch: new Map(), raf: 0, clickT: 0,
    tipKey: null, dead: false, link: null, ro: null, T: null, kbMid: false };
  const num = ++SEQ, sumId = `plt-sum-${num}`;
  root.replaceChildren();
  root.classList.add("plt");
  const legendEl = h("div", { class: "plt-legend", role: "group" });
  const toolsEl = h("div", { class: "plt-tools", role: "toolbar" });
  const head = h("div", { class: "plt-head" }, legendEl, toolsEl);
  const cv = h("canvas", { class: "plt-cv", "aria-hidden": "true" }), ov = h("canvas", { class: "plt-ov", "aria-hidden": "true" });
  const emptyEl = h("div", { class: "plt-empty", hidden: true });
  const box = h("div", { class: "plt-box", tabindex: "0", role: "application", "aria-roledescription": "plot", "aria-describedby": sumId }, cv, ov, emptyEl);
  const tip = h("div", { class: "xc-tip plt-tip", hidden: true, "aria-live": "polite" });
  const stage = h("div", { class: "plt-stage" }, box, tip);
  const hint = h("div", { class: "plt-hint" });
  const sum = h("p", { class: "plt-sr", id: sumId });
  root.append(head, stage, hint, sum);
  const g = cv.getContext("2d"), og = ov.getContext("2d");
  let rangeEl = null, resetBtn = null, logBtn = null, shareBtn = null;

  const xval = v => {
    if (S.xt === "cat") {
      if (typeof v === "number") return v;
      const i = S.catIx.get(String(v));
      return i === undefined ? NaN : i;
    }
    if (S.xt === "time" && typeof v === "string") return Date.parse(v) / 1000;
    return toNum(v);
  };
  const tX = v => S.xlog ? (v > 0 ? Math.log10(v) : NaN) : v;
  const iX = t => S.xlog ? 10 ** t : t;
  const zoomOn = () => !!S.c && S.c.zoom !== false;
  const xyZoom = () => !!S.c && S.c.zoom === "xy";

  function autoWidth(xs, n) {
    if (S.xt === "cat") return 0.8;
    let gap = Infinity;
    for (let i = 1; i < n; i++) { const d = xs[i] - xs[i - 1]; if (d > 0 && d < gap) gap = d; }
    return isFinite(gap) ? gap * 0.8 : (Math.abs(xs[0]) * 0.1 || 1);
  }

  function prepSeries(s, k) {
    const kind = KINDS.has(s.kind) ? s.kind : "line", d = Array.isArray(s.data) ? s.data : [];
    const o = { src: s, k, kind, key: `s:${s.id ?? k}`, label: String(s.label ?? s.id ?? `Series ${k + 1}`),
      axis: s.axis === 2 && S.c.y2 ? 2 : 1, color: s.color || COLORS[k % COLORS.length], width: s.width ?? 1.6,
      r: s.r, opacity: s.opacity, neg: s.neg || null, connect: !!s.connect, legend: s.legend !== false,
      dash: Array.isArray(s.dash) ? s.dash : typeof s.dash === "string" ? s.dash.split(/[\s,]+/).map(Number).filter(isFinite) : null };
    const xr = new Float64Array(d.length), keep = new Int32Array(d.length);
    let m = 0;
    for (let i = 0; i < d.length; i++) {
      const r = d[i];
      if (!Array.isArray(r)) continue;
      const x = xval(r[0]);
      if (x === x) { xr[m] = x; keep[m++] = i; }
    }
    let ord = null;
    if (kind !== "points") {
      for (let j = 1; j < m; j++) {
        if (xr[j] < xr[j - 1]) { ord = Array.from({ length: m }, (_, q) => q).sort((a, b) => xr[a] - xr[b] || a - b); break; }
      }
    }
    o.n = m;
    o.idx = new Int32Array(m);
    o.xs = new Float64Array(m);
    for (let j = 0; j < m; j++) { const q = ord ? ord[j] : j; o.idx[j] = keep[q]; o.xs[j] = xr[q]; }
    const col = c => { const a = new Float64Array(m); for (let j = 0; j < m; j++) a[j] = toNum(d[o.idx[j]][c]); return a; };
    if (kind === "bars") {
      o.edges = m > 0 && d[o.idx[0]].length >= 3;
      o.y = col(o.edges ? 2 : 1);
      o.x0 = new Float64Array(m); o.x1 = new Float64Array(m);
      if (o.edges) {
        for (let j = 0; j < m; j++) { o.x0[j] = o.xs[j]; o.x1[j] = xval(d[o.idx[j]][1]); o.xs[j] = (o.x0[j] + o.x1[j]) / 2; }
      } else {
        const bw = isNum(s.barWidth) ? s.barWidth : autoWidth(o.xs, m);
        for (let j = 0; j < m; j++) { o.x0[j] = o.xs[j] - bw / 2; o.x1[j] = o.xs[j] + bw / 2; }
      }
    } else if (kind === "band") { o.lo = col(1); o.hi = col(2); }
    else o.y = col(1);
    let ny = 0;
    for (let j = 0; j < m; j++) if (kind === "band" ? isFinite(o.lo[j]) || isFinite(o.hi[j]) : isFinite(o.y[j])) ny++;
    o.ny = ny;
    return o;
  }

  function prepStack(st) {
    const parts = (st.parts || []).map((p, k) => ({ src: p, k, kind: "stack", key: `p:${p.id ?? k}`,
      label: String(p.label ?? p.id ?? `Part ${k + 1}`), color: p.color || COLORS[(S.P.length + k) % COLORS.length], legend: true }));
    if (!parts.length) return null;
    const keys = new Map();
    for (const p of parts) for (const r of p.src.data || []) {
      if (!Array.isArray(r)) continue;
      const x = xval(r[0]);
      if (x === x && !keys.has(x)) keys.set(x, r.length >= 3 ? xval(r[1]) : null);
    }
    const xs = Float64Array.from([...keys.keys()].sort((a, b) => a - b)), m = xs.length, pos = new Map();
    xs.forEach((x, j) => pos.set(x, j));
    const edges = m > 0 && keys.get(xs[0]) !== null;
    const bw = isNum(st.barWidth) ? st.barWidth : autoWidth(xs, m);
    const K = { parts, m, edges, axis: st.axis === 2 && S.c.y2 ? 2 : 1, xs: new Float64Array(m), x0: new Float64Array(m),
      x1: new Float64Array(m), vals: parts.map(() => new Float64Array(m)), at: parts.map(() => new Int32Array(m).fill(-1)) };
    for (let j = 0; j < m; j++) {
      const e = keys.get(xs[j]);
      K.x0[j] = edges && isNum(e) ? xs[j] : xs[j] - bw / 2;
      K.x1[j] = edges && isNum(e) ? e : xs[j] + bw / 2;
      K.xs[j] = (K.x0[j] + K.x1[j]) / 2;
    }
    parts.forEach((p, k) => (p.src.data || []).forEach((r, i) => {
      if (!Array.isArray(r)) return;
      const j = pos.get(xval(r[0])), v = toNum(r[r.length >= 3 ? 2 : 1]);
      if (j === undefined) return;
      if (v > 0) K.vals[k][j] += v;
      K.at[k][j] = i;
    }));
    return K;
  }

  function prep(c) {
    S.c = c || {};
    const xc = S.c.x || {};
    S.xt = ["num", "time", "cat"].includes(xc.type) ? xc.type : "num";
    S.cats = S.xt === "cat" ? (xc.cats || []).map(String) : null;
    S.catIx = new Map((S.cats || []).map((v, i) => [v, i]));
    S.xlog = S.xt === "num" && !!xc.log;
    S.P = (S.c.series || []).map(prepSeries);
    S.K = S.c.stack ? prepStack(S.c.stack) : null;
    for (const e of entries()) {
      if (S.known.has(e.key)) continue;
      S.known.add(e.key);
      if (e.src.hidden) S.hidden.add(e.key);
    }
    S.ylog = S.userLog ?? !!(S.c.y && S.c.y.log);
    S.share = !!S.K && (S.userShare ?? !!S.c.stack.share);
    S.home = homeX();
  }
  const entries = () => [...S.P, ...(S.K ? S.K.parts : [])];
  const shown = e => !S.hidden.has(e.key);
  const empty = () => !S.P.some(p => p.ny > 0) && !(S.K && S.K.vals.some(row => row.some(v => v > 0)));

  function homeX() {
    const xc = S.c.x || {};
    if (S.xt === "cat") {
      let n = S.cats.length;
      for (const p of S.P) if (p.n) n = Math.max(n, Math.floor(p.xs[p.n - 1]) + 1);
      if (S.K && S.K.m) n = Math.max(n, Math.floor(S.K.xs[S.K.m - 1]) + 1);
      return [-0.5, Math.max(n, 1) - 0.5];
    }
    let lo = Infinity, hi = -Infinity, pts = false;
    const add = v => { const t = tX(v); if (t === t && isFinite(t)) { if (t < lo) lo = t; if (t > hi) hi = t; } };
    for (const p of S.P) {
      if (!p.n) continue;
      if (p.kind === "bars") { for (let i = 0; i < p.n; i++) { add(p.x0[i]); add(p.x1[i]); } }
      else if (p.kind === "points" || S.xlog) { pts = pts || p.kind === "points"; for (let i = 0; i < p.n; i++) add(p.xs[i]); }
      else { add(p.xs[0]); add(p.xs[p.n - 1]); }
    }
    if (S.K && S.K.m) for (let j = 0; j < S.K.m; j++) { add(S.K.x0[j]); add(S.K.x1[j]); }
    const fixedLo = isNum(xc.min) && isFinite(tX(xc.min)), fixedHi = isNum(xc.max) && isFinite(tX(xc.max));
    if (fixedLo) lo = tX(xc.min);
    if (fixedHi) hi = tX(xc.max);
    if (!(lo <= hi)) { lo = 0; hi = 1; }
    if (hi === lo) { const d = S.xlog ? 0.5 : S.xt === "time" ? HOUR : Math.abs(lo) * 0.05 || 0.5; lo -= d; hi += d; }
    else if (pts && !fixedLo && !fixedHi) { const d = (hi - lo) * 0.03; lo -= d; hi += d; }
    return [lo, hi];
  }
  const minSpan = () => Math.max((S.home[1] - S.home[0]) * 1e-6, S.xt === "cat" ? 1 : S.xt === "time" ? 1 : 1e-9);
  function clampX(a, b) {
    const [h0, h1] = S.home, span = Math.min(h1 - h0, Math.max(b - a, minSpan()));
    let x0 = (a + b) / 2 - span / 2;
    x0 = clamp(x0, h0, h1 - span);
    return [x0, x0 + span];
  }
  const zoomedX = () => {
    const [h0, h1] = S.home, e = (h1 - h0) * 1e-9;
    return S.vx[0] > h0 + e || S.vx[1] < h1 - e;
  };
  const zoomed = () => zoomedX() || !!S.vy;

  const zeroBand = axis => {
    return axis === 1 && !!(S.c.y && S.c.y.zeroBand) && S.ylog;
  };
  function yFit(axis) {
    if (axis === 1 && S.vy) return S.vy;
    const c = S.c, yc = (axis === 2 ? c.y2 : c.y) || {}, log = axis === 2 ? !!yc.log : S.ylog;
    const tY = log ? v => (v > 0 ? Math.log10(v) : NaN) : v => v;
    const xlo = iX(S.vx[0]), xhi = iX(S.vx[1]);
    let lo = Infinity, hi = -Infinity, floor = false;
    const add = v => { const t = tY(v); if (t === t && isFinite(t)) { if (t < lo) lo = t; if (t > hi) hi = t; } };
    for (const p of S.P) {
      if (p.axis !== axis || !p.n || !shown(p)) continue;
      const xs = p.xs, n = p.n;
      if (p.kind === "points") { for (let i = 0; i < n; i++) if (xs[i] >= xlo && xs[i] <= xhi) add(p.y[i]); continue; }
      if (p.kind === "bars") {
        const i1 = lower(p.x0, xhi, n) - 1;
        for (let i = Math.max(0, lower(p.x0, xlo, n) - 64); i <= i1; i++) if (p.x1[i] > xlo) add(p.y[i]);
        add(0); floor = true;
        continue;
      }
      const i0 = lower(xs, xlo, n), i1 = upper(xs, xhi, n) - 1;
      if (p.kind === "band") { for (let i = i0; i <= i1; i++) { add(p.lo[i]); add(p.hi[i]); } continue; }
      for (let i = i0; i <= i1; i++) add(p.y[i]);
      if (i0 > 0 && i0 < n) add(p.kind === "step" ? p.y[i0 - 1] : lerp(xs[i0 - 1], p.y[i0 - 1], xs[i0], p.y[i0], xlo));
      if (i1 >= 0 && i1 < n - 1) add(p.kind === "step" ? p.y[i1] : lerp(xs[i1], p.y[i1], xs[i1 + 1], p.y[i1 + 1], xhi));
      if (p.kind === "area") { add(0); floor = true; }
    }
    const K = S.K;
    if (K && K.axis === axis && K.m) {
      floor = true; add(0);
      if (S.share) add(1);
      else {
        const j1 = lower(K.x0, xhi, K.m) - 1;
        for (let j = Math.max(0, lower(K.x0, xlo, K.m) - 64); j <= j1; j++) {
          if (!(K.x1[j] > xlo)) continue;
          let t = 0;
          K.parts.forEach((p, k) => { if (shown(p)) t += K.vals[k][j]; });
          add(t);
        }
      }
    }
    for (const r of c.refs || []) if ((r.axis === 2 && c.y2 ? 2 : 1) === axis) add(toNum(r.y));
    if (yc.zero) add(0);
    if (!(lo <= hi)) { lo = 0; hi = 1; }
    if (lo === hi) { const d = log ? 0.5 : Math.abs(lo) * 0.1 || 1; if (floor && !log && lo === 0) hi += d; else { lo -= d; hi += d; } }
    else if (!(K && S.share && K.axis === axis)) {
      const pad = (hi - lo) * 0.06;
      if (!(floor && !log && lo >= 0)) lo -= pad;
      if (!(floor && !log && hi <= 0)) hi += pad;
    }
    if (isNum(yc.min) && isFinite(tY(yc.min))) lo = tY(yc.min);
    if (isNum(yc.max) && isFinite(tY(yc.max))) hi = tY(yc.max);
    if (!(hi > lo)) hi = lo + 1;
    return [lo, hi];
  }

  function theme() {
    const cs = typeof getComputedStyle === "function" ? getComputedStyle(root) : null, C = palette();
    const get = (n, f) => (cs && cs.getPropertyValue(n).trim()) || f;
    const T = { grid: get("--line", "#2A3345"), line2: get("--line2", "#344057"), ink: get("--ink", "#EEF0F4"), ink2: C.ink2,
      ink3: C.muted, bg: get("--panel", "#151c29"), bub: get("--panel3", "#222c3d"), gold: C.gold,
      selBg: get("--gold-bg", "rgba(233,175,69,.12)"), mono: get("--mono", "ui-monospace, monospace"), sans: get("--sans", "sans-serif") };
    T.col = v => !v ? C.blue : String(v).startsWith("--") ? get(String(v), C.muted) : String(v);
    return T;
  }
  const cssColor = v => !v ? "var(--blue)" : String(v).startsWith("--") ? `var(${v}, ${palette().muted})` : String(v);

  const yFmt = axis => {
    const yc = (axis === 2 ? S.c.y2 : S.c.y) || {};
    if (S.share && S.K && S.K.axis === axis) return v => `${Math.round(v * 100)}%`;
    return yc.fmt || null;
  };
  const yText = (axis, v) => { const f = yFmt(axis); return f ? String(f(v)) : fmtNum(v, true); };
  function xTip(v) {
    const tips = S.xt === "cat" && S.c.x && Array.isArray(S.c.x.tips) ? S.c.x.tips : null, t = tips ? tips[Math.round(v)] : null;
    return t !== null && t !== undefined && t !== "" ? String(t) : xText(v);
  }
  function xText(v) {
    const f = (S.c.x || {}).fmt;
    if (S.xt === "cat") { const i = Math.round(v), c = S.cats[i] ?? String(i); return f ? String(f(c, i)) : c; }
    if (f) return String(f(v));
    return S.xt === "time" ? timeFull(v) : fmtNum(v, true);
  }
  const span = (a, b, sep) => S.xt === "cat" ? `${xShort(Math.max(0, Math.ceil(a)))}${sep}${xShort(Math.max(0, Math.floor(b)))}`
    : `${xShort(a)}${sep}${xShort(b)}`;
  function xShort(v) {
    if (S.xt === "cat") return xText(v);
    const f = (S.c.x || {}).fmt;
    if (f) return String(f(v));
    if (S.xt === "time") return timeFull(v).replace(" UTC", "");
    return fmtNum(v, true);
  }

  function layout(W, H, T) {
    const c = S.c, xc = c.x || {}, yc = c.y || {}, y2c = c.y2;
    let tickSize = 10.5;
    g.font = `${tickSize}px ${T.mono}`;
    const tw = s => g.measureText(s).width;
    const top = 8 + (yc.label || (y2c && y2c.label) ? 14 : 0) + ((c.marks || []).some(m => m.label) ? 4 : 0);
    let bottom = 20 + (xc.label ? 15 : 0);
    const y1 = yFit(1), y2 = y2c ? yFit(2) : null;
    const yTicks = (r, axis, ph) => {
      const log = axis === 2 ? !!(y2c && y2c.log) : S.ylog;
      const t = numTicks(r[0], r[1], clamp(Math.round((ph - (zeroBand(axis) ? 22 : 0)) / 46), 2, 7), log);
      if (zeroBand(axis)) t.push({ t: null, v: 0 });
      const labels = tickLabels(t, yFmt(axis));
      return t.map((o, k) => ({ ...o, label: labels[k] }));
    };
    let ph = Math.max(40, H - top - bottom);
    let t1 = yTicks(y1, 1, ph), t2 = y2 ? yTicks(y2, 2, ph) : [];
    const gutter = (ticks, axis) => {
      const fit = !!(axis === 2 ? y2c && y2c.fitLabels : yc.fitLabels);
      return clamp(Math.ceil(Math.max(0, ...ticks.map(o => tw(o.label)))) + 12, 34, fit ? Infinity : 96);
    };
    let l = gutter(t1, 1), r = y2 ? gutter(t2, 2) : 12;
    if ((yc.fitLabels || y2c && y2c.fitLabels) && l + r + 48 > W) {
      tickSize *= Math.max(.1, (W - 48 - 24) / Math.max(1, l + r - 24));
      g.font = `${tickSize}px ${T.mono}`;
      l = gutter(t1, 1); r = y2 ? gutter(t2, 2) : 12;
    }
    const w = Math.max(40, W - l - r);
    const [vx0, vx1] = S.vx, xt = [];
    let rot = false;
    if (S.xt === "cat") {
      const per = w / (vx1 - vx0), labs = [];
      for (let i = Math.ceil(vx0); i <= Math.floor(vx1); i++) {
        let s = xText(i);
        if (s.length > 18) s = s.slice(0, 17) + "…";
        labs.push({ t: i, v: i, label: s, w: tw(s) });
      }
      const mw = Math.max(0, ...labs.map(o => o.w));
      let k = 1;
      if (mw + 8 > per) {
        if (mw > 40 && per >= 3) { rot = true; k = Math.ceil(13 / per); }
        else k = Math.ceil((mw + 8) / Math.max(per, 0.01));
      }
      labs.forEach((o, q) => { if (q % k === 0) xt.push(o); });
      if (rot) bottom = 12 + Math.ceil(mw * 0.72) + (xc.label ? 15 : 0);
    } else if (S.xt === "time") {
      const { ticks, unit } = timeTicks(vx0, vx1, Math.max(2, Math.floor(w / 105)));
      const labels = xc.fmt ? ticks.map(t => String(xc.fmt(t))) : timeLabels(ticks, unit);
      ticks.forEach((t, k) => xt.push({ t, v: t, label: labels[k], w: tw(labels[k]) }));
    } else {
      const t = numTicks(vx0, vx1, Math.max(2, Math.floor(w / 78)), S.xlog), labels = tickLabels(t, xc.fmt);
      t.forEach((o, k) => xt.push({ ...o, label: labels[k], w: tw(labels[k]) }));
    }
    const hgt = Math.max(30, H - top - bottom);
    if (Math.abs(hgt - ph) > 20) { ph = hgt; t1 = yTicks(y1, 1, ph); t2 = y2 ? yTicks(y2, 2, ph) : []; }
    const kx = w / (vx1 - vx0), ox = l - vx0 * kx;
    const XP = S.xlog ? v => ox + kx * Math.log10(v) : v => ox + kx * v;
    const XI = px => iX(vx0 + (px - l) / kx);
    const yScale = (r, log, separateZero) => {
      const band = separateZero ? Math.min(22, hgt / 4) : 0, positiveBottom = top + hgt - band;
      const ky = (hgt - band) / (r[1] - r[0]), oy = top + r[1] * ky;
      const P = log ? v => (v > 0 ? oy - ky * Math.log10(v) : separateZero && v === 0 ? top + hgt - 3.5 : NaN) : v => oy - ky * v;
      P.inv = py => {
        if (separateZero && py > positiveBottom) return py >= top + hgt - 6 ? 0 : NaN;
        const t = (oy - py) / ky; return log ? 10 ** t : t;
      };
      P.base = log ? top + hgt : clamp(oy, top, top + hgt);
      P.zeroBand = !!separateZero;
      P.positiveBottom = positiveBottom;
      return P;
    };
    const YP1 = yScale(y1, S.ylog, zeroBand(1)), YP2 = y2 ? yScale(y2, !!y2c.log, zeroBand(2)) : YP1;
    return { W, H, l, t: top, w, h: hgt, r, tickSize, xlo: iX(vx0), xhi: iX(vx1), XP, XI, YP1, YP2, y1, y2, t1, t2, xt, rot, grid: null };
  }

  function draw() {
    S.raf = 0;
    if (S.dead) return;
    const W = Math.floor(box.getBoundingClientRect().width || box.clientWidth || 0), H = Math.max(80, +S.c.height || 260);
    box.style.height = `${H}px`;
    syncAttrs();
    if (W < 40) return;
    const dpr = (typeof window !== "undefined" && window.devicePixelRatio) || 1;
    S.dpr = dpr;
    for (const c of [cv, ov]) {
      const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
      if (c.width !== bw || c.height !== bh) { c.width = bw; c.height = bh; }
      c.style.width = `${W}px`; c.style.height = `${H}px`;
    }
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    const none = empty();
    emptyEl.hidden = !none;
    head.hidden = none || (legendEl.hidden && toolsEl.hidden);
    hint.hidden = none || !hintText();
    if (none) { emptyEl.textContent = S.c.empty || "No data to plot"; S.L = null; drawOverlay(); summary(); return; }
    const T = theme(), L = layout(W, H, T);
    S.L = L; S.T = T;
    g.lineWidth = 1;
    g.strokeStyle = T.grid; g.globalAlpha = 0.7;
    g.beginPath();
    for (const o of L.t1) { const y = Math.round(L.YP1(o.v)) + 0.5; g.moveTo(L.l, y); g.lineTo(L.l + L.w, y); }
    for (const o of L.xt) { const x = Math.round(L.l + (o.t - S.vx[0]) / (S.vx[1] - S.vx[0]) * L.w) + 0.5; g.moveTo(x, L.t); g.lineTo(x, L.t + L.h); }
    g.stroke();
    g.globalAlpha = 1;
    if (L.YP1.zeroBand) {
      const y = L.YP1.positiveBottom + (L.t + L.h - L.YP1.positiveBottom) / 2;
      g.strokeStyle = T.ink3; g.globalAlpha = .55; g.setLineDash([2, 4]);
      g.beginPath(); g.moveTo(L.l, y); g.lineTo(L.l + L.w, y); g.stroke(); g.setLineDash([]);
      g.beginPath(); g.moveTo(L.l - 3, y + 2); g.lineTo(L.l + 3, y - 2);
      g.moveTo(L.l - 3, y + 6); g.lineTo(L.l + 3, y + 2); g.stroke(); g.globalAlpha = 1;
    }
    if (!S.ylog && L.y1[0] < 0 && L.y1[1] > 0) {
      const y = Math.round(L.YP1(0)) + 0.5;
      g.strokeStyle = T.ink3; g.globalAlpha = 0.7; g.beginPath(); g.moveTo(L.l, y); g.lineTo(L.l + L.w, y); g.stroke(); g.globalAlpha = 1;
    }
    g.save();
    g.beginPath(); g.rect(L.l, L.t - 1, L.w, L.h + 2); g.clip();
    drawBands(L, T);
    const order = S.P.map((p, i) => [LAYER[p.kind] ?? 3, i, p]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cap = S.P.reduce((t, p) => t + (p.kind === "points" && shown(p) ? p.n : 0), 0);
    L.grid = cap ? makeGrid(cap) : null;
    let stacked = false;
    for (const [layer, , p] of order) {
      if (layer > 2 && !stacked) { drawStack(L, T); stacked = true; }
      if (!p.n || !shown(p)) continue;
      const col = T.col(p.color);
      g.globalAlpha = 1; g.setLineDash([]);
      if (p.kind === "bars") drawBars(p, L, col, p.neg ? T.col(p.neg) : col);
      else if (p.kind === "band") drawBand(p, L, col);
      else if (p.kind === "points") drawPoints(p, L, col);
      else drawLine(p, L, col);
    }
    if (!stacked) drawStack(L, T);
    g.globalAlpha = 1; g.setLineDash([]);
    veilBands(L, T);
    drawRefs(L, T);
    g.restore();
    if (L.grid) indexGrid(L.grid, W, H);
    drawAxes(L, T);
    if (S.kbMid) { S.kbMid = false; if (S.kb !== null) S.kb = centreItem(); }
    S.hit = S.hover ? nearest(S.hover.px, S.hover.py) : S.kb !== null ? kbHit() : null;
    drawOverlay();
    if (S.hit || S.kb !== null) placeTip(); else hideTip();
    summary();
  }
  const request = () => { if (!S.raf && !S.dead) S.raf = requestAnimationFrame(draw); };
  const flush = () => { if (S.raf) { cancelAnimationFrame(S.raf); draw(); } };

  function drawLine(p, L, col) {
    const n = p.n, xs = p.xs, YP = p.axis === 2 ? L.YP2 : L.YP1;
    const i0 = Math.max(0, lower(xs, L.xlo, n) - 1), i1 = Math.min(n - 1, upper(xs, L.xhi, n));
    if (i1 < i0) return;
    const lineY = YP.zeroBand ? v => v === 0 ? NaN : YP(v) : YP;
    const runs = verts(xs, p.y, i0, i1, L.XP, lineY, i1 - i0 > L.w * 1.5, p.kind === "step", YP.zeroBand ? false : p.connect);
    if (p.kind === "area") {
      const base = YP.base;
      g.fillStyle = col; g.globalAlpha = 0.16;
      for (const v of runs) {
        g.beginPath(); g.moveTo(v[0], base);
        for (let q = 0; q < v.length; q += 2) g.lineTo(v[q], v[q + 1]);
        g.lineTo(v[v.length - 2], base); g.closePath(); g.fill();
      }
    }
    g.globalAlpha = p.opacity ?? 1;
    g.strokeStyle = col; g.lineWidth = p.width; g.lineJoin = "round"; g.lineCap = "round";
    if (p.dash) g.setLineDash(p.dash);
    for (const v of runs) {
      g.beginPath(); g.moveTo(v[0], v[1]);
      for (let q = 2; q < v.length; q += 2) g.lineTo(v[q], v[q + 1]);
      if (v.length === 2) g.lineTo(v[0] + 0.01, v[1]);
      g.stroke();
    }
    if (YP.zeroBand) {
      g.fillStyle = col; g.beginPath();
      for (let i = i0; i <= i1; i++) if (p.y[i] === 0) {
        const x = L.XP(xs[i]), y = YP(0);
        g.moveTo(x + 2.7, y); g.arc(x, y, 2.7, 0, 2 * Math.PI);
      }
      g.fill();
    }
  }

  function drawBand(p, L, col) {
    const n = p.n, xs = p.xs, YP = p.axis === 2 ? L.YP2 : L.YP1;
    const i0 = Math.max(0, lower(xs, L.xlo, n) - 1), i1 = Math.min(n - 1, upper(xs, L.xhi, n));
    const dense = i1 - i0 > L.w * 1.5;
    g.fillStyle = col; g.globalAlpha = p.opacity ?? 0.18;
    let a = -1;
    const fill = (s, e) => {
      const up = verts(xs, p.hi, s, e, L.XP, YP, dense, false, true)[0], dn = verts(xs, p.lo, s, e, L.XP, YP, dense, false, true)[0];
      if (!up || !dn) return;
      g.beginPath(); g.moveTo(up[0], up[1]);
      for (let q = 2; q < up.length; q += 2) g.lineTo(up[q], up[q + 1]);
      for (let q = dn.length - 2; q >= 0; q -= 2) g.lineTo(dn[q], dn[q + 1]);
      g.closePath(); g.fill();
    };
    for (let i = i0; i <= i1 + 1; i++) {
      const ok = i <= i1 && p.lo[i] === p.lo[i] && p.hi[i] === p.hi[i];
      if (ok && a < 0) a = i;
      else if (!ok && a >= 0) { fill(a, i - 1); a = -1; }
    }
  }

  function drawBars(p, L, col, neg) {
    const n = p.n, YP = p.axis === 2 ? L.YP2 : L.YP1, base = YP.base;
    const i0 = Math.max(0, lower(p.x0, L.xlo, n) - 64), i1 = lower(p.x0, L.xhi, n) - 1;
    g.globalAlpha = p.opacity ?? 0.85;
    if (i1 - i0 > L.w) {
      const up = new Float32Array(L.W + 2).fill(NaN), dn = new Float32Array(L.W + 2).fill(NaN);
      for (let i = i0; i <= i1; i++) {
        if (!(p.x1[i] > L.xlo)) continue;
        const py = YP(p.y[i]);
        if (py !== py) continue;
        const c = clamp(Math.floor(L.XP(p.xs[i])), 0, L.W + 1);
        if (p.y[i] >= 0) { if (!(up[c] <= py)) up[c] = py; } else if (!(dn[c] >= py)) dn[c] = py;
      }
      for (let c = 0; c < up.length; c++) {
        if (up[c] === up[c]) { g.fillStyle = col; g.fillRect(c, up[c], 1, Math.max(1, base - up[c])); }
        if (dn[c] === dn[c]) { g.fillStyle = neg; g.fillRect(c, base, 1, Math.max(1, dn[c] - base)); }
      }
      return;
    }
    for (let i = i0; i <= i1; i++) {
      if (!(p.x1[i] > L.xlo)) continue;
      const y = p.y[i], py = YP(y);
      if (py !== py) continue;
      const a = L.XP(p.x0[i]), b = L.XP(p.x1[i]), wpx = b - a, gap = wpx > 5 ? 1 : wpx > 2.5 ? 0.5 : 0;
      g.fillStyle = y < 0 ? neg : col;
      g.fillRect(a + gap, Math.min(py, base), Math.max(0.8, wpx - 2 * gap), Math.max(1, Math.abs(base - py)));
    }
  }

  function drawStack(L, T) {
    const K = S.K;
    if (!K || !K.m) return;
    const YP = K.axis === 2 ? L.YP2 : L.YP1, log = K.axis === 2 ? !!(S.c.y2 && S.c.y2.log) : S.ylog;
    const cols = K.parts.map(p => T.col(p.color)), on = K.parts.map(p => shown(p));
    const j0 = Math.max(0, lower(K.x0, L.xlo, K.m) - 64), j1 = lower(K.x0, L.xhi, K.m) - 1;
    g.globalAlpha = 0.92;
    for (let j = j0; j <= j1; j++) {
      if (!(K.x1[j] > L.xlo)) continue;
      const a = L.XP(K.x0[j]), b = L.XP(K.x1[j]), wpx = Math.max(1, b - a), gap = wpx > 5 ? 1 : 0;
      let tot = 0;
      if (S.share) K.parts.forEach((p, k) => { if (on[k]) tot += K.vals[k][j]; });
      let run = 0;
      for (let k = 0; k < K.parts.length; k++) {
        let v = K.vals[k][j];
        if (!on[k] || !(v > 0)) continue;
        if (S.share) v = tot > 0 ? v / tot : 0;
        const y0 = log && run <= 0 ? L.t + L.h : YP(run), y1 = YP(run + v);
        run += v;
        if (y1 !== y1 || y0 !== y0) continue;
        const hpx = y0 - y1;
        g.fillStyle = cols[k];
        g.fillRect(a + gap, y1, Math.max(0.8, wpx - 2 * gap), Math.max(0.6, hpx - (hpx > 3 && wpx >= 3 ? 1 : 0)));
      }
    }
  }

  function drawPoints(p, L, col) {
    const n = p.n, xs = p.xs, ys = p.y, YP = p.axis === 2 ? L.YP2 : L.YP1, G = L.grid;
    const big = n > 3000, r = p.r ?? (big ? 1.4 : 2.6), y0 = L.t - r, y1 = L.t + L.h + r;
    g.fillStyle = col; g.globalAlpha = p.opacity ?? (big ? 0.55 : 0.85);
    if (!big) g.beginPath();
    for (let i = 0; i < n; i++) {
      const x = xs[i];
      if (!(x >= L.xlo && x <= L.xhi)) continue;
      const py = YP(ys[i]);
      if (!(py >= y0 && py <= y1)) continue;
      const px = L.XP(x);
      if (big) g.fillRect(px - r, py - r, 2 * r, 2 * r);
      else { g.moveTo(px + r, py); g.arc(px, py, r, 0, 2 * Math.PI); }
      G.add(p.k, i, px, py);
    }
    if (!big) g.fill();
  }

  function bandList() {
    const out = [];
    for (const b of Array.isArray(S.c.xBands) ? S.c.xBands : []) {
      if (!b) continue;
      const a = xval(b.x0), z = xval(b.x1);
      if (a === a && z === z && z > a) out.push({ b, a, z });
    }
    return out;
  }
  function bandsShown() {
    const [h0, h1] = S.home;
    return bandList().filter(({ a, z }) => { const ta = tX(a), tz = tX(z); return !(tz < h0 || ta > h1) || ta !== ta || tz !== tz; });
  }
  function bandAt(x) {
    if (!(x === x)) return null;
    for (const o of bandList()) if (x > o.a && x < o.z) return o.b;
    return null;
  }
  function bandPx(o, L) {
    const a = L.XP(o.a), z = L.XP(o.z);
    return [Math.max(L.l, a === a ? a : L.l), Math.min(L.l + L.w, z === z ? z : L.l + L.w)];
  }
  function drawBands(L, T) {
    for (const o of bandList()) {
      const [a, z] = bandPx(o, L);
      if (!(z > a)) continue;
      const col = T.col(o.b.color || "--ink3");
      g.save();
      g.beginPath(); g.rect(a, L.t, z - a, L.h); g.clip();
      g.globalAlpha = 0.08; g.fillStyle = col; g.fillRect(a, L.t, z - a, L.h);
      if (o.b.hatch) {
        g.globalAlpha = 0.32; g.strokeStyle = col; g.lineWidth = 1;
        g.beginPath();
        for (let x = a - L.h; x < z; x += 7) { g.moveTo(x, L.t + L.h); g.lineTo(x + L.h, L.t); }
        g.stroke();
      }
      g.globalAlpha = 0.55; g.strokeStyle = col; g.setLineDash([3, 3]);
      g.beginPath();
      if (a > L.l) { g.moveTo(Math.round(a) + 0.5, L.t); g.lineTo(Math.round(a) + 0.5, L.t + L.h); }
      if (z < L.l + L.w) { g.moveTo(Math.round(z) + 0.5, L.t); g.lineTo(Math.round(z) + 0.5, L.t + L.h); }
      g.stroke(); g.setLineDash([]);
      g.restore();
    }
    g.globalAlpha = 1;
  }
  function veilBands(L, T) {
    for (const o of bandList()) {
      if (o.b.mute === false) continue;
      let [a, z] = bandPx(o, L);
      if (a > L.l) a += 3.5;
      if (z < L.l + L.w) z -= 3.5;
      if (!(z > a)) continue;
      g.globalAlpha = 0.45; g.fillStyle = T.bg; g.fillRect(a, L.t - 1, z - a, L.h + 2);
    }
    g.globalAlpha = 1;
  }

  function drawRefs(L, T) {
    g.font = `10.5px ${T.mono}`; g.textBaseline = "alphabetic"; g.lineWidth = 1;
    for (const r of S.c.refs || []) {
      const YP = r.axis === 2 && S.c.y2 ? L.YP2 : L.YP1, y = YP(toNum(r.y));
      if (!(y >= L.t && y <= L.t + L.h)) continue;
      const col = r.color ? T.col(r.color) : T.ink3;
      g.strokeStyle = col; g.setLineDash([2, 4]); g.globalAlpha = 0.9;
      g.beginPath(); g.moveTo(L.l, Math.round(y) + 0.5); g.lineTo(L.l + L.w, Math.round(y) + 0.5); g.stroke();
      g.setLineDash([]);
      if (r.label) {
        g.fillStyle = col; g.textAlign = "left";
        g.fillText(String(r.label), L.l + 6, y - 14 < L.t ? y + 12 : y - 4);
      }
    }
    for (const m of S.c.marks || []) {
      const x = L.XP(xval(m.x));
      if (!(x >= L.l && x <= L.l + L.w)) continue;
      const col = m.color ? T.col(m.color) : T.gold;
      g.strokeStyle = col; g.setLineDash([2, 3]); g.globalAlpha = 0.6;
      g.beginPath(); g.moveTo(Math.round(x) + 0.5, L.t); g.lineTo(Math.round(x) + 0.5, L.t + L.h); g.stroke();
      g.setLineDash([]); g.globalAlpha = 1;
      if (m.label) {
        const s = String(m.label), w = g.measureText(s).width;
        g.fillStyle = col; g.textAlign = x + 4 + w > L.l + L.w ? "right" : "left";
        g.fillText(s, g.textAlign === "right" ? x - 4 : x + 4, L.t + 10);
      }
    }
    g.globalAlpha = 1;
  }

  function drawAxes(L, T) {
    const c = S.c;
    g.font = `${L.tickSize}px ${T.mono}`; g.fillStyle = T.ink3; g.globalAlpha = 1;
    g.strokeStyle = T.grid; g.lineWidth = 1;
    g.beginPath();
    g.moveTo(L.l - 0.5, L.t); g.lineTo(L.l - 0.5, L.t + L.h + 0.5); g.lineTo(L.l + L.w + 0.5, L.t + L.h + 0.5);
    if (c.y2) g.lineTo(L.l + L.w + 0.5, L.t);
    g.stroke();
    g.textBaseline = "middle";
    g.textAlign = "right";
    for (const o of L.t1) { const y = L.YP1(o.v); if (y >= L.t - 1 && y <= L.t + L.h + 1) g.fillText(o.label, L.l - 6, y); }
    g.textAlign = "left";
    for (const o of L.t2) { const y = L.YP2(o.v); if (y >= L.t - 1 && y <= L.t + L.h + 1) g.fillText(o.label, L.l + L.w + 6, y); }
    let edge = -Infinity;
    const ty = L.t + L.h + 5;
    g.textBaseline = "top";
    for (const o of L.xt) {
      const x = L.l + (o.t - S.vx[0]) / (S.vx[1] - S.vx[0]) * L.w;
      if (x < L.l - 1 || x > L.l + L.w + 1) continue;
      if (L.rot) {
        if (x < edge + 12) continue;
        edge = x;
        let s = o.label;
        const room = (x + 3) / 0.71 - 4;
        while (s.length > 1 && g.measureText(s).width > room) s = s.slice(0, -2) + "…";
        g.save(); g.translate(x + 3, ty + 1); g.rotate(-Math.PI / 4); g.textAlign = "right"; g.fillText(s, 0, 0); g.restore();
        continue;
      }
      const w = o.w ?? g.measureText(o.label).width, left = clamp(x - w / 2, 1, L.W - w - 1);
      if (left < edge + 8) continue;
      edge = left + w;
      g.textAlign = "left";
      g.fillText(o.label, left, ty);
    }
    g.font = `11px ${T.sans}`; g.fillStyle = T.ink2;
    if (c.x && c.x.label) { g.textAlign = "center"; g.textBaseline = "bottom"; g.fillText(String(c.x.label), L.l + L.w / 2, L.H - 1); }
    g.textBaseline = "top";
    if (c.y && c.y.label) { g.textAlign = "left"; g.fillText(String(c.y.label) + (S.ylog ? " (log)" : ""), 2, 2); }
    if (c.y2 && c.y2.label) { g.textAlign = "right"; g.fillText(String(c.y2.label), L.W - 2, 2); }
  }

  function item(p, j) {
    const i = p.idx[j], point = (p.src.data || [])[i];
    const value = p.kind === "band" ? [p.lo[j], p.hi[j]] : p.y[j];
    return { series: p.src, point, i, value, _p: p, _j: j };
  }
  function stackItems(j) {
    const K = S.K, out = [];
    K.parts.forEach((p, k) => {
      if (!shown(p) || K.at[k][j] < 0) return;
      out.push({ series: p.src, point: (p.src.data || [])[K.at[k][j]], i: K.at[k][j], value: K.vals[k][j], _p: p, _j: j });
    });
    return out;
  }
  function nearIdx(xs, ys, n, x) {
    const i = lower(xs, x, n);
    let a = i - 1, b = i;
    for (let s = 0; s < 64 && a >= 0 && !(ys[a] === ys[a]); s++) a--;
    for (let s = 0; s < 64 && b < n && !(ys[b] === ys[b]); s++) b++;
    const okA = a >= 0 && ys[a] === ys[a], okB = b < n && ys[b] === ys[b];
    if (!okA && !okB) return -1;
    if (!okA) return b;
    if (!okB) return a;
    return x - xs[a] <= xs[b] - x ? a : b;
  }
  function barAt(x0, x1, xs, n, x, XP) {
    const i = upper(x0, x, n) - 1;
    if (i >= 0 && x < x1[i]) return [i, 0];
    let best = -1, bd = Infinity;
    for (const j of [i, i + 1]) if (j >= 0 && j < n) { const d = Math.abs(XP(xs[j]) - XP(x)); if (d < bd) { bd = d; best = j; } }
    return [best, bd];
  }
  function nearest(px, py, kb = false) {
    const L = S.L;
    if (!L) return null;
    if (!kb && !(px >= L.l - 3 && px <= L.l + L.w + 3 && py >= L.t - 3 && py <= L.t + L.h + 3)) return null;
    const j = gridNear(L.grid, px, kb ? L.t + L.h / 2 : py, kb ? Math.max(L.w, L.h) : 24);
    if (j >= 0 && (!kb || !S.P.some(p => p.kind !== "points" && p.n && shown(p)))) {
      const p = S.P[L.grid.k[j]], it = item(p, L.grid.i[j]);
      return { px: L.grid.x[j], py: L.grid.y[j], x: p.xs[L.grid.i[j]], items: [it], point: true };
    }
    const x = L.XI(px), cand = [];
    for (const p of S.P) {
      if (!p.n || p.kind === "points" || !shown(p)) continue;
      if (p.kind === "bars") {
        const [i, d] = barAt(p.x0, p.x1, p.xs, p.n, x, L.XP);
        if (i >= 0 && p.y[i] === p.y[i]) cand.push({ p, i, cx: L.XP(p.xs[i]), d, half: (L.XP(p.x1[i]) - L.XP(p.x0[i])) / 2 });
        continue;
      }
      const i = nearIdx(p.xs, p.kind === "band" ? p.hi : p.y, p.n, x);
      if (i >= 0) { const cx = L.XP(p.xs[i]); cand.push({ p, i, cx, d: Math.abs(cx - px), half: 0 }); }
    }
    const K = S.K;
    if (K && K.m && K.parts.some(shown)) {
      const [j2, d] = barAt(K.x0, K.x1, K.xs, K.m, x, L.XP);
      if (j2 >= 0) cand.push({ stack: true, i: j2, cx: L.XP(K.xs[j2]), d, half: (L.XP(K.x1[j2]) - L.XP(K.x0[j2])) / 2 });
    }
    if (!cand.length) return null;
    const top = cand.reduce((a, b) => (b.d < a.d ? b : a));
    if (!kb && top.d > NEAR_PX) return null;
    const items = [];
    let x0 = null, x1 = null;
    for (const c of cand) {
      if (Math.abs(c.cx - top.cx) > Math.max(6, c.half)) continue;
      if (c.stack) { items.push(...stackItems(c.i)); if (c === top) { x0 = K.x0[c.i]; x1 = K.x1[c.i]; } }
      else {
        items.push(item(c.p, c.i));
        if (c === top && c.p.kind === "bars") { x0 = c.p.x0[c.i]; x1 = c.p.x1[c.i]; }
      }
    }
    if (!items.length) return null;
    const tx = top.stack ? K.xs[top.i] : top.p.xs[top.i];
    return { px: top.cx, py, x: tx, x0, x1, items, stack: !!top.stack, bars: x0 !== null };
  }
  const kbHit = () => {
    const L = S.L;
    if (!L || S.kb === null) return null;
    return nearest(L.XP(S.kb), L.t + L.h / 2, true);
  };
  const publicCtx = hit => hit && {
    x: hit.x, y: S.hover && S.L ? S.L.YP1.inv(S.hover.py) : null, x0: hit.x0, x1: hit.x1,
    items: hit.items.map(({ series, point, i, value }) => ({ series, point, i, value })),
  };

  function drawOverlay() {
    const dpr = S.dpr || 1, L = S.L;
    og.setTransform(1, 0, 0, 1, 0, 0);
    og.clearRect(0, 0, ov.width, ov.height);
    if (!L) return;
    og.setTransform(dpr, 0, 0, dpr, 0, 0);
    const T = S.T || theme();
    if (S.sel) {
      const s = S.sel;
      og.fillStyle = T.selBg; og.strokeStyle = T.gold; og.lineWidth = 1;
      const y0 = xyZoom() ? s.y0 : L.t, y1 = xyZoom() ? s.y1 : L.t + L.h;
      og.fillRect(s.x0, y0, s.x1 - s.x0, y1 - y0);
      og.strokeRect(Math.round(s.x0) + 0.5, Math.round(y0) + 0.5, Math.round(s.x1 - s.x0), Math.round(y1 - y0));
      return;
    }
    const hit = S.hit, hv = S.hover;
    if (!hit && !hv) return;
    const cx = hit ? hit.px : hv.px;
    if (cx >= L.l && cx <= L.l + L.w) {
      og.strokeStyle = T.ink3; og.lineWidth = 1; og.setLineDash([3, 3]);
      og.beginPath(); og.moveTo(Math.round(cx) + 0.5, L.t); og.lineTo(Math.round(cx) + 0.5, L.t + L.h); og.stroke();
      if (hv && hv.py >= L.t && hv.py <= L.t + L.h && hv.kind === "mouse") {
        og.beginPath(); og.moveTo(L.l, Math.round(hv.py) + 0.5); og.lineTo(L.l + L.w, Math.round(hv.py) + 0.5); og.stroke();
        og.setLineDash([]);
        const v = L.YP1.inv(hv.py), f = yFmt(1), st = L.t1.length > 1 ? Math.abs(L.t1[1].v - L.t1[0].v) : 0;
        const s = f ? String(f(v)) : S.ylog || Math.abs(v) >= 1000 || !(st > 0) ? fmtNum(v) : v.toFixed(clamp(1 - Math.floor(Math.log10(st)), 0, 6));
        og.font = `10px ${T.mono}`;
        const bw = Math.max(L.l - 3, og.measureText(s).width + 10);
        og.fillStyle = T.bub; og.strokeStyle = T.line2;
        og.fillRect(1, hv.py - 8, bw, 16); og.strokeRect(1.5, hv.py - 7.5, bw - 1, 15);
        og.fillStyle = T.ink; og.textAlign = "right"; og.textBaseline = "middle"; og.fillText(s, bw - 4, hv.py);
      }
      og.setLineDash([]);
    }
    if (!hit) return;
    for (const it of hit.items) {
      const p = it._p;
      og.lineWidth = 2;
      if (p.kind === "stack" || p.kind === "bars") continue;
      const YP = p.axis === 2 ? L.YP2 : L.YP1, x = L.XP(p.xs[it._j]);
      const ys = p.kind === "band" ? [p.lo[it._j], p.hi[it._j]] : [p.y[it._j]];
      for (const v of ys) {
        const y = YP(v);
        if (!(y === y)) continue;
        og.beginPath(); og.arc(x, y, p.kind === "points" ? (p.r ?? 2.6) + 3 : 3.5, 0, 2 * Math.PI);
        og.fillStyle = p.kind === "points" ? "transparent" : T.col(p.color); og.strokeStyle = p.kind === "points" ? T.ink : T.bg;
        if (p.kind !== "points") og.fill();
        og.stroke();
      }
    }
    if (hit.x0 !== null) {
      const a = L.XP(hit.x0), b = L.XP(hit.x1);
      og.strokeStyle = T.ink; og.globalAlpha = 0.75; og.lineWidth = 1;
      og.strokeRect(Math.round(a) + 0.5, L.t + 0.5, Math.max(1, Math.round(b - a) - 1), L.h - 1);
      og.globalAlpha = 1;
    }
  }

  const kv = (key, label, value) => [h("span", null, key, label), h("b", null, value)];
  const swatch = (p, small) => h("i", { class: "plt-key" + (["line", "step"].includes(p.kind) ? " ln" : "") + (small ? " sm" : ""),
    style: { background: cssColor(p.color) } });
  function defaultTip(hit) {
    const c = S.c, rows = [];
    let head, sub = null;
    if (hit.point) {
      const it = hit.items[0], p = it._p;
      head = p.label;
      rows.push(...kv(null, (c.x && c.x.label) || "x", xTip(p.xs[it._j])),
        ...kv(null, ((p.axis === 2 ? c.y2 : c.y) || {}).label || "y", yText(p.axis, it.value)));
    } else {
      head = hit.x0 !== null && (S.xt !== "cat" || hit.x1 - hit.x0 > 1.001) && (hit.stack ? S.K.edges : hit.items.some(i => i._p.edges))
        ? `${xShort(hit.x0)} – ${xShort(hit.x1)}` : xTip(hit.x);
      sub = (c.x && c.x.label) || null;
      let tot = 0;
      for (const it of hit.items) if (it._p.kind === "stack") tot += it.value;
      for (const it of hit.items) {
        const p = it._p, ax = p.kind === "stack" ? S.K.axis : p.axis;
        const v = p.kind === "band" ? `${yText(ax, it.value[0])} – ${yText(ax, it.value[1])}`
          : p.kind === "stack" && S.share ? `${tot > 0 ? Math.round(100 * it.value / tot) : 0}% · ${fmtNum(it.value, true)}` : yText(ax, it.value);
        rows.push(...kv(swatch(p, true), p.label, v));
      }
      if (hit.items.filter(i => i._p.kind === "stack").length > 1) rows.push(...kv(null, "Total", fmtNum(tot, true)));
    }
    return h("div", null, h("div", { class: "xc-th" }, h("b", { class: String(head ?? "").length > 30 ? "plt-long" : null }, head),
      sub ? h("span", null, sub) : null),
      h("div", { class: "xc-kv" }, rows), c.onPick && c.pickHint ? h("div", { class: "xc-hint" }, c.pickHint) : null);
  }
  function placeTip() {
    const hit = S.hit, L = S.L;
    if (!hit || !L) { hideTip(); return; }
    const key = hit.items.map(it => `${it._p.key}:${it.i}`).join("|");
    if (key !== S.tipKey) {
      S.tipKey = key;
      let content = null;
      try { content = S.c.tip ? S.c.tip(publicCtx(hit)) : defaultTip(hit); } catch (e) { console.warn("plot tip", e); }
      const band = content ? bandAt(hit.x) : null;
      if (band && band.tip) content = h("div", null, content, h("div", { class: "xc-hint plt-band-tip" }, String(band.tip)));
      if (content) tip.replaceChildren(content);
      tip.hidden = !content;
    }
    if (tip.hidden) return;
    const tw = tip.offsetWidth, th = tip.offsetHeight, W = L.W;
    let left = hit.px + 16;
    if (left + tw > W - 4) left = hit.px - tw - 16;
    const top = S.hover ? S.hover.py - th / 2 : L.t + 4;
    tip.style.left = `${Math.max(2, Math.min(left, W - tw - 2))}px`;
    tip.style.top = `${Math.max(2, Math.min(top, L.H - th - 2))}px`;
  }
  function hideTip() { tip.hidden = true; S.tipKey = null; }
  function clearHover() {
    S.hover = null; S.hit = null; S.sticky = false;
    if (S.kb !== null) S.hit = kbHit();
    drawOverlay();
    if (S.hit) placeTip(); else hideTip();
    document.removeEventListener("pointerdown", outside, true);
  }
  function outside(e) { if (!root.contains(e.target)) clearHover(); }
  function hoverAt(px, py, kind) {
    flush();
    S.hover = { px, py, kind };
    S.hit = nearest(px, py);
    drawOverlay();
    if (S.hit) placeTip(); else hideTip();
  }
  function pick(hit) {
    if (!hit || !S.c.onPick) return;
    try { S.c.onPick(publicCtx(hit)); } catch (e) { console.warn("plot pick", e); }
  }

  const fire = debounce(() => { if (!S.dead && S.c.onView) S.c.onView(view()); }, 400);
  function view() {
    const [a, b] = S.vx, y = yFit(1), ylog = S.ylog, out = { x0: tidy(iX(a)), x1: tidy(iX(b)),
      y0: zeroBand(1) ? 0 : tidy(ylog ? 10 ** y[0] : y[0]), y1: tidy(ylog ? 10 ** y[1] : y[1]), zoomed: zoomed() };
    if (zeroBand(1)) out.positiveY0 = tidy(10 ** y[0]);
    if (S.xt === "cat") { out.i0 = Math.max(0, Math.ceil(a)); out.i1 = Math.max(out.i0, Math.floor(b)); }
    return out;
  }
  function syncAttrs() {
    const v = view(), s = `${v.x0},${v.x1}`;
    if (root.dataset.view !== s) root.dataset.view = s;
    root.dataset.zoomed = v.zoomed ? "1" : "0";
    if (xyZoom()) root.dataset.yview = `${v.y0},${v.y1}`;
    if (rangeEl) {
      rangeEl.textContent = span(v.x0, v.x1, " – ");
      rangeEl.classList.toggle("on", v.zoomed);
      rangeEl.hidden = S.xt === "cat" && !v.zoomed;
    }
    if (resetBtn) resetBtn.disabled = !v.zoomed;
  }
  function changed(spread = true) {
    request();
    syncAttrs();
    fire();
    if (spread) broadcast();
  }
  function setX(a, b) { S.vx = clampX(a, b); }
  function zoomBy(k, px, py) {
    const L = S.L;
    if (!L) return;
    const [a, b] = S.vx, fr = px === undefined ? 0.5 : clamp((px - L.l) / L.w, 0, 1), at = a + (b - a) * fr;
    const span = (b - a) * k;
    setX(at - span * fr, at - span * fr + span);
    if (xyZoom()) {
      const [c, d] = S.vy || L.y1, fy = py === undefined ? 0.5 : clamp((L.t + L.h - py) / L.h, 0, 1), y = c + (d - c) * fy;
      const ys = (d - c) * k;
      S.vy = k >= 1 && !zoomedX() ? null : [y - ys * fy, y - ys * fy + ys];
    }
  }
  function panBy(dxPx, dyPx, from) {
    const L = S.L;
    if (!L) return;
    const [a, b] = from.vx, d = (b - a) * dxPx / L.w;
    setX(a - d, b - d);
    if (xyZoom() && from.vy) { const [c, e] = from.vy, dy = (e - c) * dyPx / L.h; S.vy = [c + dy, e + dy]; }
  }
  function resetView() { S.vx = [...S.home]; S.vy = null; }
  function centreItem() {
    const L = S.L;
    if (!L) return null;
    const hit = nearest(L.l + L.w / 2, L.t + L.h / 2, true);
    return hit ? hit.x : null;
  }

  const self = () => api;
  function broadcast() {
    const set = S.link && LINKS.get(S.link);
    if (!set) return;
    const v = view();
    for (const ref of [...set]) {
      const o = ref.deref ? ref.deref() : ref;
      if (!o || o._dead()) { set.delete(ref); continue; }
      if (o !== self()) o._linked(v);
    }
  }
  function joinLink(name) {
    S.link = name || null;
    if (!S.link) return;
    let set = LINKS.get(S.link);
    if (!set) LINKS.set(S.link, set = new Set());
    for (const ref of set) {
      const o = ref.deref ? ref.deref() : ref;
      if (o && !o._dead() && o !== api) { const v = o.view(); if (v.zoomed) { setX(tX(v.x0), tX(v.x1)); break; } }
    }
    S.ref = typeof WeakRef === "function" ? new WeakRef(api) : api;
    set.add(S.ref);
  }
  function leaveLink() {
    const set = S.link && LINKS.get(S.link);
    if (set) { set.delete(S.ref); if (!set.size) LINKS.delete(S.link); }
    S.link = null;
  }

  const hintText = () => S.c.hint === false || !zoomOn() ? "" : (S.c.hint || HINT);
  function chrome() {
    const c = S.c, list = entries().filter(e => e.legend);
    legendEl.setAttribute("aria-label", "Series shown");
    legendEl.replaceChildren(...(c.legend !== false && list.length >= 2 ? list.map(e => h("button", {
      type: "button", class: "chip plt-chip", "aria-pressed": shown(e) ? "true" : "false", "data-key": e.key,
      tip: e.src.tip || `Show or hide “${e.label}” on the plot`,
      onclick: ev => {
        if (S.hidden.has(e.key)) S.hidden.delete(e.key); else S.hidden.add(e.key);
        ev.currentTarget.setAttribute("aria-pressed", shown(e) ? "true" : "false");
        S.tipKey = null;
        draw();
      } }, swatch(e), e.label)) : []),
      ...(c.legend === false ? [] : bandsShown()).filter(o => o.b.label).map(o => {
        const key = h("i", { class: "plt-key plt-hatch" + (o.b.hatch ? "" : " plain") });
        key.style.setProperty("--plt-band", cssColor(o.b.color || "--ink3"));
        return h("span", { class: "chip plt-chip plt-band-key", "data-band": "1", tip: o.b.tip || o.b.label }, key, String(o.b.label));
      }));
    legendEl.hidden = !legendEl.childElementCount;
    rangeEl = resetBtn = logBtn = shareBtn = null;
    const tools = [];
    if (c.tools !== false) {
      rangeEl = h("span", { class: "plt-range", tip: "The horizontal range in view" });
      tools.push(rangeEl);
      if (zoomOn()) {
        tools.push(
          h("button", { type: "button", class: "btn sm plt-btn", "aria-label": "Zoom out", onclick: () => { zoomBy(2); changed(); },
            tip: "Zoom out: twice the range in view (or press −)" }, "−"),
          h("button", { type: "button", class: "btn sm plt-btn", "aria-label": "Zoom in", onclick: () => { zoomBy(0.5); changed(); },
            tip: "Zoom in on the middle of the view (or press +; drag across the plot to zoom to a range)" }, "+"),
          resetBtn = h("button", { type: "button", class: "btn sm plt-btn", onclick: () => { resetView(); changed(); },
            tip: "Show the whole range again (or double-click the plot, or press 0)" }, "Reset"));
      }
      if (c.y && c.y.allowLog) {
        tools.push(logBtn = h("button", { type: "button", class: "btn sm plt-btn", "aria-pressed": S.ylog ? "true" : "false",
          "aria-label": "Logarithmic vertical axis",
          tip: "Switch the vertical (y) axis between a linear and a logarithmic scale (zero and negative values are left out on the log scale)",
          onclick: () => {
            S.userLog = S.ylog = !S.ylog; S.vy = null; S.tipKey = null;
            logBtn.setAttribute("aria-pressed", S.ylog ? "true" : "false");
            draw();
          } }, "Log y"));
      }
      if (S.K && c.stack.allowShare) {
        tools.push(shareBtn = h("button", { type: "button", class: "btn sm plt-btn", "aria-pressed": S.share ? "true" : "false",
          tip: "Show each bar's parts as shares of its total (100%) instead of counts",
          onclick: () => {
            S.userShare = S.share = !S.share; S.tipKey = null;
            shareBtn.setAttribute("aria-pressed", S.share ? "true" : "false");
            draw();
          } }, "100%"));
      }
      tools.push(
        h("button", { type: "button", class: "btn sm plt-btn", onclick: () => png(), tip: "Download this plot as a PNG picture" }, "PNG"),
        h("button", { type: "button", class: "btn sm plt-btn", onclick: () => saveFile(`${stemOf(c.label)}.csv`, csv()),
          tip: "Download the plotted data as a CSV file" }, "CSV"));
    }
    toolsEl.replaceChildren(...tools);
    toolsEl.hidden = !tools.length;
    toolsEl.setAttribute("aria-label", `${c.label || "Plot"}: tools`);
    hint.textContent = hintText();
    hint.hidden = !hintText() || empty();
    box.setAttribute("aria-label", `${c.label || "Plot"}` + (zoomOn() ? ". Arrow keys pan, plus and minus zoom, 0 resets" : ". Arrow keys step through the items")
      + (c.onPick ? ", Enter opens the item at the cursor" : ""));
    box.style.touchAction = "pan-y";
    syncAttrs();
  }
  function summary() {
    const c = S.c, v = view(), xl = c.x && c.x.label ? ` (${c.x.label})` : "", yl = c.y && c.y.label ? ` (${c.y.label})` : "";
    if (empty()) { sum.textContent = `${c.label || "Plot"}. ${c.empty || "No data to plot"}.`; return; }
    const list = entries().filter(shown).map(e => {
      const n = e.kind === "stack" ? (e.src.data || []).length : e.n;
      const unit = e.kind === "points" ? "points" : e.kind === "bars" || e.kind === "stack" ? "bars" : "values";
      return `${e.label} (${KIND_WORD[e.kind]}, ${n} ${unit})`;
    });
    const [h0, h1] = S.home;
    sum.textContent = `${c.label || "Plot"}. ${c.summary ? c.summary + " " : ""}${list.length} series shown: ${list.join("; ")}. `
      + `Horizontal axis${xl} from ${span(iX(h0), iX(h1), " to ")}` + (v.zoomed ? `, showing ${span(v.x0, v.x1, " to ")}` : "")
      + `. Vertical axis${yl} from ${yText(1, v.y0)} to ${yText(1, v.y1)}.`
      + (zeroBand(1) ? ` Positive values use a logarithmic scale from ${yText(1, v.positiveY0)} to ${yText(1, v.y1)}; zero has a separate baseline.` : "")
      + bandsShown().map(o => ` Hatched band from ${xShort(o.a)} to ${xShort(o.z)}: ${o.b.tip || o.b.label || ""}.`).join("");
  }

  function csv() {
    const c = S.c;
    if (typeof c.csv === "function") return c.csv();
    const xh = (c.x && c.x.label) || "x", yh = c.y2 ? "value" : (c.y && c.y.label) || "y";
    const out = v => S.xt === "time" ? (isNum(v) ? new Date(v * 1000).toISOString().replace(".000Z", "Z") : "")
      : S.xt === "cat" ? (S.cats[v] ?? v) : v;
    const vis = entries().filter(shown);
    const edges = vis.some(e => (e.kind === "bars" && e.edges) || (e.kind === "stack" && S.K.edges));
    const band = vis.some(e => e.kind === "band"), plain = vis.some(e => e.kind !== "band");
    const rows = [["series", edges ? `${xh} from` : xh, edges ? `${xh} to` : null, plain ? yh : null, band ? "low" : null,
      band ? "high" : null].filter(v => v !== null)];
    for (const e of vis) {
      for (const r of e.src.data || []) {
        if (!Array.isArray(r)) continue;
        const x = xval(r[0]);
        if (x !== x) continue;
        const three = r.length >= 3 && (e.kind === "bars" || e.kind === "stack");
        const row = [e.label, out(x)];
        if (edges) row.push(three ? out(xval(r[1])) : "");
        if (plain) row.push(e.kind === "band" ? "" : toNum(r[three ? 2 : 1]));
        if (band) row.push(...(e.kind === "band" ? [toNum(r[1]), toNum(r[2])] : ["", ""]));
        rows.push(row);
      }
    }
    return csvText(rows);
  }
  function png() {
    const L = S.L;
    if (!L) return;
    const T = theme(), dpr = S.dpr || 1, bands = bandsShown().filter(o => o.b.label);
    const list = [...entries().filter(e => e.legend && shown(e)),
      ...bands.map(o => ({ label: String(o.b.label), color: o.b.color || "--ink3", kind: "band" }))];
    const headH = list.length >= 2 || bands.length ? 44 : 26;
    const out = document.createElement("canvas");
    out.width = Math.round(L.W * dpr); out.height = Math.round((L.H + headH + 6) * dpr);
    const o = out.getContext("2d");
    o.scale(dpr, dpr);
    o.fillStyle = T.bg; o.fillRect(0, 0, L.W, L.H + headH + 6);
    o.fillStyle = T.ink; o.font = `600 13px ${T.sans}`; o.textBaseline = "middle"; o.textAlign = "left";
    o.fillText(String(S.c.label || "Plot"), 8, 13);
    if (list.length >= 2 || bands.length) {
      o.font = `11px ${T.sans}`;
      let x = 8;
      for (const e of list) {
        const w = o.measureText(e.label).width;
        if (x + w + 16 > L.W - 8) { o.fillStyle = T.ink3; o.fillText("…", x, 33); break; }
        o.fillStyle = T.col(e.color);
        if (["line", "step"].includes(e.kind)) o.fillRect(x, 32, 12, 2.5);
        else if (e.kind === "band") {
          o.globalAlpha = 0.3; o.fillRect(x, 28, 10, 10); o.globalAlpha = 1;
          o.strokeStyle = T.col(e.color); o.lineWidth = 1;
          o.beginPath(); o.moveTo(x, 38); o.lineTo(x + 10, 28); o.moveTo(x, 33); o.lineTo(x + 5, 28);
          o.moveTo(x + 5, 38); o.lineTo(x + 10, 33); o.stroke();
        } else o.fillRect(x, 28, 10, 10);
        o.fillStyle = T.ink2; o.fillText(e.label, x + 15, 33);
        x += w + 30;
      }
    }
    o.drawImage(cv, 0, headH, L.W, L.H);
    out.toBlob(b => { if (b) saveFile(`${stemOf(S.c.label)}.png`, b); }, "image/png");
  }

  const rel = e => { const r = box.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const inPlot = (px, py) => { const L = S.L; return !!L && px >= L.l && px <= L.l + L.w && py >= L.t && py <= L.t + L.h; };
  const inStrip = (px, py) => { const L = S.L; return !!L && px >= L.l && px <= L.l + L.w && py > L.t + L.h && py <= L.H; };
  function startDrag(e, px, py, mode) {
    S.drag = { id: e.pointerId, kind: e.pointerType || "mouse", mode, sx: px, sy: py, vx: [...S.vx],
      vy: xyZoom() ? [...(S.vy || (S.L ? S.L.y1 : [0, 1]))] : null, moved: false };
  }
  box.addEventListener("pointerdown", e => {
    if (S.dead || !S.L) return;
    const [px, py] = rel(e);
    if (e.pointerType === "touch") {
      S.touch.set(e.pointerId, { x: px, y: py });
      if (S.touch.size === 2 && zoomOn()) {
        const [a, b] = [...S.touch.values()];
        S.drag = { mode: "pinch", kind: "touch", d0: Math.max(20, Math.hypot(b.x - a.x, b.y - a.y)), cx0: (a.x + b.x) / 2,
          cy0: (a.y + b.y) / 2, vx: [...S.vx], vy: xyZoom() ? [...(S.vy || S.L.y1)] : null, moved: true };
        S.sel = null;
      } else if (S.touch.size === 1) startDrag(e, px, py, !zoomOn() ? null : zoomedX() ? "pan" : "sel");
      return;
    }
    if (e.button !== 0) return;
    if (!inPlot(px, py) && !inStrip(px, py)) return;
    startDrag(e, px, py, !zoomOn() ? null : e.shiftKey || inStrip(px, py) ? "pan" : "sel");
    try { box.setPointerCapture(e.pointerId); } catch {  }
  });
  box.addEventListener("pointermove", e => {
    if (S.dead) return;
    const [px, py] = rel(e);
    if (e.pointerType === "touch" && S.touch.has(e.pointerId)) {
      S.touch.set(e.pointerId, { x: px, y: py });
      const d = S.drag;
      if (d && d.mode === "pinch" && S.touch.size >= 2) {
        const [a, b] = [...S.touch.values()], L = S.L, k = d.d0 / Math.max(20, Math.hypot(b.x - a.x, b.y - a.y));
        const cx = (a.x + b.x) / 2, cy = (a.y + b.y) / 2, [v0, v1] = d.vx, at = v0 + (v1 - v0) * (d.cx0 - L.l) / L.w;
        const span = (v1 - v0) * k, f = (cx - L.l) / L.w;
        setX(at - span * f, at - span * f + span);
        if (d.vy) {
          const [c0, c1] = d.vy, yat = c0 + (c1 - c0) * (L.t + L.h - d.cy0) / L.h, ys = (c1 - c0) * k, fy = (L.t + L.h - cy) / L.h;
          S.vy = [yat - ys * fy, yat - ys * fy + ys];
        }
        clearHover(); request(); syncAttrs(); broadcast();
        return;
      }
      if (d && d.id === e.pointerId) dragMove(d, px, py);
      return;
    }
    if (S.drag && S.drag.id === e.pointerId) { dragMove(S.drag, px, py); return; }
    if (e.pointerType === "mouse" || e.pointerType === "pen" || !e.pointerType) {
      box.style.cursor = inStrip(px, py) && zoomedX() ? "ew-resize" : inPlot(px, py) && zoomOn() ? "crosshair" : "default";
      if (!S.sticky) hoverAt(px, py, "mouse");
    }
  });
  function dragMove(d, px, py) {
    if (!d.moved && Math.hypot(px - d.sx, py - d.sy) < (d.kind === "touch" ? 8 : 4)) return;
    d.moved = true;
    const L = S.L;
    if (!L || !d.mode) return;
    S.hover = null; S.hit = null; hideTip();
    if (d.mode === "pan") {
      box.style.cursor = "grabbing";
      panBy(px - d.sx, py - d.sy, d);
      request(); syncAttrs(); broadcast();
      return;
    }
    const x0 = clamp(Math.min(d.sx, px), L.l, L.l + L.w), x1 = clamp(Math.max(d.sx, px), L.l, L.l + L.w);
    const y0 = clamp(Math.min(d.sy, py), L.t, L.t + L.h), y1 = clamp(Math.max(d.sy, py), L.t, L.t + L.h);
    S.sel = { x0, x1, y0, y1 };
    drawOverlay();
  }
  function endDrag(e, cancel) {
    flush();
    const [px, py] = rel(e);
    if (e.pointerType === "touch") {
      S.touch.delete(e.pointerId);
      const d = S.drag;
      if (!d) return;
      if (d.mode === "pinch") { if (S.touch.size < 2) { S.drag = null; changed(); } return; }
      if (d.id !== e.pointerId) return;
      S.drag = null;
      if (cancel) { S.sel = null; drawOverlay(); if (d.moved && d.mode === "pan") changed(); return; }
      if (!d.moved) { tap(px, py); return; }
      finish(d, px, py);
      return;
    }
    const d = S.drag;
    if (!d || d.id !== e.pointerId) return;
    S.drag = null;
    box.style.cursor = "";
    if (cancel) { S.sel = null; drawOverlay(); return; }
    if (!d.moved) {
      const hit = nearest(px, py);
      clearTimeout(S.clickT);
      if (hit && S.c.onPick) S.clickT = setTimeout(() => pick(hit), PICK_MS);
      return;
    }
    finish(d, px, py);
    hoverAt(px, py, "mouse");
  }
  function finish(d, px, py) {
    const L = S.L, sel = S.sel;
    S.sel = null;
    if (d.mode === "pan") { changed(); return; }
    if (d.mode !== "sel" || !sel || !L) { drawOverlay(); return; }
    if (sel.x1 - sel.x0 < 5) { drawOverlay(); return; }
    const t = px2t(sel.x0), u = px2t(sel.x1);
    setX(t, u);
    if (xyZoom() && sel.y1 - sel.y0 >= 5) {
      const [c, e] = S.vy || L.y1, k = (e - c) / L.h;
      S.vy = [e - (sel.y1 - L.t) * k, e - (sel.y0 - L.t) * k];
    }
    changed();
  }
  const px2t = px => { const L = S.L, [a, b] = S.vx; return a + (px - L.l) / L.w * (b - a); };
  function tap(px, py) {
    const hit = nearest(px, py), key = hit ? hit.items.map(it => `${it._p.key}:${it.i}`).join("|") : null;
    if (hit && S.sticky && key === S.tipKey) { pick(hit); return; }
    S.sticky = !!hit;
    S.hover = { px, py, kind: "touch" };
    S.hit = hit;
    drawOverlay();
    if (hit) { placeTip(); document.addEventListener("pointerdown", outside, true); } else { hideTip(); S.hover = null; }
  }
  box.addEventListener("pointerup", e => endDrag(e, false));
  box.addEventListener("pointercancel", e => endDrag(e, true));
  box.addEventListener("pointerleave", e => {
    if (e.pointerType === "mouse" && !S.drag && !S.sticky) { box.style.cursor = ""; clearHover(); }
  });
  box.addEventListener("dblclick", e => {
    clearTimeout(S.clickT);
    if (!zoomOn()) return;
    e.preventDefault();
    if (zoomed()) { resetView(); changed(); }
  });
  box.addEventListener("wheel", e => {
    if (!(e.ctrlKey || e.metaKey) || !zoomOn() || !S.L) return;
    e.preventDefault();
    const [px, py] = rel(e), dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * 400 : e.deltaY;
    zoomBy(Math.exp(clamp(dy, -300, 300) * 0.002), px, py);
    changed();
    if (!S.sticky) S.hover = { px, py, kind: "mouse" };
  }, { passive: false });
  box.addEventListener("keydown", e => {
    if (S.dead || e.altKey || e.ctrlKey || e.metaKey) return;
    flush();
    if (!S.L) return;
    const k = e.key;
    if (k === "ArrowLeft" || k === "ArrowRight") {
      e.preventDefault();
      const dir = k === "ArrowRight" ? 1 : -1;
      if (!e.shiftKey && zoomOn() && zoomedX()) {
        const [a, b] = S.vx, d = (b - a) * 0.1 * dir;
        setX(a + d, b + d);
        S.kbMid = true;
        changed();
      } else step(dir);
    } else if ((k === "+" || k === "=") && zoomOn()) { e.preventDefault(); zoomBy(0.5, S.kb !== null && S.L ? S.L.XP(S.kb) : undefined); changed(); }
    else if ((k === "-" || k === "_") && zoomOn()) { e.preventDefault(); zoomBy(2, S.kb !== null && S.L ? S.L.XP(S.kb) : undefined); changed(); }
    else if (k === "0" && zoomOn()) { e.preventDefault(); resetView(); changed(); }
    else if (k === "Enter") {
      e.preventDefault();
      if (S.kb === null) S.kb = centreItem();
      const hit = kbHit();
      S.hit = hit; drawOverlay(); if (hit) placeTip();
      pick(hit);
    } else if (k === "Escape") {
      if (S.kb !== null || S.hit || !tip.hidden) { e.preventDefault(); S.kb = null; clearHover(); }
    }
  });
  box.addEventListener("blur", () => { if (S.kb !== null) { S.kb = null; clearHover(); } });
  function step(dir) {
    const lo = iX(S.vx[0]), hi = iX(S.vx[1]);
    let cur = S.kb;
    if (cur === null) cur = dir > 0 ? lo - 1e-12 - Math.abs(lo) * 1e-12 : hi + Math.abs(hi) * 1e-12 + 1e-12;
    let best = null;
    const consider = (xs, n) => {
      if (!n) return;
      const i = dir > 0 ? upper(xs, cur, n) : lower(xs, cur, n) - 1;
      if (i >= 0 && i < n && (best === null || (dir > 0 ? xs[i] < best : xs[i] > best))) best = xs[i];
    };
    for (const p of S.P) if (p.kind !== "points" && shown(p)) consider(p.xs, p.n);
    if (S.K && S.K.parts.some(shown)) consider(S.K.xs, S.K.m);
    if (best === null) { if (S.kb === null) { S.kb = centreItem(); S.hit = kbHit(); drawOverlay(); if (S.hit) placeTip(); } return; }
    S.kb = best;
    const t = tX(best);
    if (zoomOn() && (t < S.vx[0] || t > S.vx[1])) {
      const span = S.vx[1] - S.vx[0];
      setX(t - span / 2, t + span / 2);
      request(); syncAttrs(); fire(); broadcast();
      return;
    }
    S.hover = null;
    S.hit = kbHit();
    drawOverlay();
    if (S.hit) placeTip(); else hideTip();
  }

  const api = {
    el: root,
    update(nc, o = {}) {
      if (S.dead) return api;
      const oldHome = S.home, oldType = S.xt, oldV = S.vx, oldY = S.vy, oldLink = S.link;
      prep(nc);
      const span = Math.max(1e-300, oldHome[1] - oldHome[0]), e = span * 1e-9;
      const same = oldType === S.xt && Math.abs(oldHome[0] - S.home[0]) <= e && Math.abs(oldHome[1] - S.home[1]) <= e;
      if (o.keepView === true || (o.keepView !== false && same)) { S.vx = clampX(oldV[0], oldV[1]); S.vy = xyZoom() ? oldY : null; }
      else resetView();
      if (!zoomOn()) resetView();
      if ((nc && nc.link || null) !== oldLink) { leaveLink(); joinLink(nc && nc.link); }
      S.tipKey = null;
      chrome();
      draw();
      return api;
    },
    reset() { if (!S.dead) { resetView(); changed(); } return api; },
    view,
    setView(v = {}) {
      if (S.dead) return api;
      if (isNum(v.x0) && isNum(v.x1) && v.x1 > v.x0) setX(tX(v.x0), tX(v.x1));
      if (xyZoom()) {
        const y0 = zeroBand(1) && !(v.y0 > 0) ? v.positiveY0 : v.y0;
        S.vy = isNum(y0) && isNum(v.y1) && v.y1 > y0 && (!S.ylog || y0 > 0)
          ? (S.ylog ? [Math.log10(y0), Math.log10(v.y1)] : [y0, v.y1]) : null;
      }
      draw();
      return api;
    },
    redraw() { draw(); return api; },
    png() { png(); },
    csv,
    destroy() {
      if (S.dead) return;
      S.dead = true;
      if (S.ro) S.ro.disconnect();
      if (S.raf) cancelAnimationFrame(S.raf);
      clearTimeout(S.clickT);
      document.removeEventListener("pointerdown", outside, true);
      leaveLink();
      for (const c of [cv, ov]) { c.width = 0; c.height = 0; }
      root.replaceChildren();
      root.classList.remove("plt");
      delete root.dataset.view; delete root.dataset.zoomed; delete root.dataset.yview;
      if (root._pl === api) root._pl = null;
    },
    _dead: () => S.dead,
    _linked(v) {
      if (S.dead) return;
      if (!v.zoomed) resetView(); else setX(tX(v.x0), tX(v.x1));
      changed(false);
    },
  };
  root._pl = api;
  prep(cfg);
  resetView();
  joinLink(S.c.link);
  chrome();
  if (typeof ResizeObserver === "function") {
    S.ro = new ResizeObserver(() => {
      if (S.dead) return;
      const w = Math.floor(box.getBoundingClientRect().width);
      if (w >= 40 && (!S.L || Math.abs(w - S.L.W) >= 1)) draw();
    });
    S.ro.observe(box);
  }
  draw();
  return api;
}
