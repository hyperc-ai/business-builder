import { h } from "./core.js";
import { sheet } from "./sheet.js";

const NS = "http://www.w3.org/2000/svg";
const U = { s: 1, min: 60, h: 3600, d: 86400, w: 604800, mo: 2592000, y: 31536000 };
const STEPS = { s: [0.5, 1, 2, 5, 10, 15, 30], min: [1, 2, 5, 10, 15, 30], h: [1, 2, 3, 6, 12], d: [1, 2, 7, 14, 30],
  mo: [1, 2, 3, 6], y: [1, 2, 5, 10] };
const LOG_TICKS = [[1, "s"], [10, "s"], [60, "min"], [600, "min"], [3600, "h"], [21600, "h"], [86400, "d"],
  [604800, "w"], [2592000, "mo"], [15552000, "mo"], [31536000, "y"], [157680000, "y"]];
const MIN_SPAN = 2;
const CW = 6.2;
const VIEWS = new Map();
let UID = 0;

const CSS_V = "2";
export function stylesheet() {
  sheet("timeline", CSS_V);
}

function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs || {}) if (attrs[k] !== null && attrs[k] !== undefined) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}

const fwd = t => Math.sign(t) * Math.log10(1 + Math.abs(t));
const back = f => Math.sign(f) * (10 ** Math.abs(f) - 1);

function unitOf(span) {
  return span <= 180 ? "s" : span <= 3 * 3600 ? "min" : span <= 4 * 86400 ? "h" : span <= 120 * 86400 ? "d"
    : span <= 3 * 365 * 86400 ? "mo" : "y";
}

function fmt(t, unit, w) {
  if (Math.abs(t) < 1e-9) return "0";
  const v = Math.abs(t) / U[unit];
  const n = Math.abs(v - Math.round(v)) < 1e-6 ? String(Math.round(v)) : String(+v.toFixed(1));
  return `${t < 0 ? "−" : ""}${n} ${(w.units || {})[unit] || unit}`;
}

function linTicks(d0, d1, pw, w) {
  const span = d1 - d0, unit = unitOf(span), u = U[unit], most = Math.max(2, Math.floor(pw / 64));
  let step = STEPS[unit].map(k => k * u).find(s => span / s <= most);
  if (!step) { const top = STEPS[unit][STEPS[unit].length - 1] * u; step = top * Math.ceil(span / (top * most)); }
  const list = [];
  for (let k = Math.ceil(d0 / step - 1e-9); k * step <= d1 + 1e-9; k++) list.push({ t: k * step, label: fmt(k * step, unit, w) });
  return { unit, list };
}

function logTicks(fa, fb, X, w) {
  const all = [{ t: 0, label: "0" }];
  for (const [t, unit] of LOG_TICKS) all.push({ t, label: fmt(t, unit, w) }, { t: -t, label: fmt(-t, unit, w) });
  const list = [];
  for (const tk of all.filter(x => fwd(x.t) >= fa && fwd(x.t) <= fb)) {
    const x = X(tk.t);
    if (list.every(k => Math.abs(X(k.t) - x) >= 44)) list.push(tk);
  }
  return { unit: null, list: list.sort((a, b) => a.t - b.t) };
}

const clipText = (s, n) => (n >= s.length ? s : n < 4 ? "" : s.slice(0, Math.max(1, Math.floor(n) - 1)).trimEnd() + "…");

function routeStrip(r) {
  if (!r || !(r.steps || []).length) return null;
  return h("div", { class: "tlp-route", "data-route": r.route || null, "data-base": r.base || null },
    h("span", { class: "tlp-route-l", tip: r.tip || null }, r.label),
    h("ol", { class: "tlp-route-steps" }, r.steps.map(s => h("li", { class: "tlp-rs", "data-key": s.key, tip: s.tip || null }, s.label))),
    r.close ? h("span", { class: "tlp-chip tlp-route-close", tip: r.close.tip || null }, r.close.label) : null,
    r.h ? h("span", { class: "tlp-chip tlp-route-h" + (r.h.none ? " none" : ""), tip: r.h.tip || null }, r.h.label) : null);
}

export function renderTimeline(box, v, key, opts = {}) {
  stylesheet();
  if (!v || v.state === "none" || !(v.phases || []).length) {
    box.replaceChildren(h("div", { class: "tlp tlp-none", "data-state": "none" },
      h("div", { class: "tlp-head" }, h("h4", null, (v && v.title) || "")),
      routeStrip(v && v.route),
      v && v.empty ? h("p", { class: "small muted tlp-empty" }, v.empty) : null));
    return { highlight() {} };
  }
  const w = v.words || {};
  const st = VIEWS.get(key) || { scale: v.scale_default === "log" ? "log" : "linear", zoom: null, pick: null };
  VIEWS.set(key, st);
  const plot = h("div", { class: "tlp-plot", role: "group", "aria-label": v.aria });
  const cap = h("p", { class: "small tlp-cap", "aria-live": "polite" }, w.hint);
  const reset = h("button", { type: "button", class: "btn sm ghost tlp-reset", tip: w.reset_tip, onclick: () => { st.zoom = null; st.pick = null; paint(); } }, w.reset);
  const scales = ["linear", "log"].map(k => h("button", { type: "button", class: "tlp-scale", "data-scale": k, tip: w[`${k}_tip`],
    onclick: () => { st.scale = k; st.zoom = null; paint(); } }, w[k]));
  const root = h("div", { class: `tlp tlp-${v.cycle}`, "data-state": v.state, "data-class": v.klass, "data-cycle": v.cycle },
    h("div", { class: "tlp-head" }, h("h4", null, v.title),
      h("span", { class: `tlp-chip tlp-class tlp-c-${v.klass}`, tip: v.class_tip }, v.class_label),
      h("span", { class: "tlp-chip tlp-cycle", tip: v.cycle_tip }, v.cycle_label)),
    routeStrip(v.route),
    v.class_line ? h("p", { class: "small tlp-line" }, v.class_line) : null,
    v.draft_line ? h("p", { class: "small muted tlp-draft" }, v.draft_line) : null,
    (v.figures || []).length ? h("div", { class: "tlp-figs" }, v.figures.map(f => h("span", { class: "tlp-fig", "data-key": f.key },
      h("b", null, f.label), f.value))) : null,
    h("div", { class: "tlp-tools" }, h("span", { class: "tiny muted" }, w.scale),
      h("div", { class: "tlp-seg", role: "group", "aria-label": w.scale }, scales), reset),
    plot, cap,
    (v.legend || []).length ? h("ul", { class: "tlp-legend" }, v.legend.map(l => h("li", { tip: l.tip, "data-key": l.key },
      h("span", { class: `tlp-sw s-${l.shape} t-${l.tone}${l.dashed ? " dashed" : ""}${l.hatch ? " hatch" : ""}`, "aria-hidden": "true" }),
      l.label))) : null);
  box.replaceChildren(root);

  let marks = [], hover = null, lit = null, drawnW = 0;
  const byI = new Map(v.phases.map(p => [p.i, p]));

  function home() {
    let [lo, hi] = v.span || [0, 0];
    if (hi - lo < 10) { const c = (lo + hi) / 2; lo = Math.min(lo, c - 5); hi = Math.max(hi, c + 5); }
    return [lo, hi];
  }

  function say() {
    const p = hover || (st.pick !== null ? byI.get(st.pick) : null);
    cap.textContent = p ? p.tip : w.hint;
    for (const m of marks) m.el.classList.toggle("on", p ? m.p === p : (lit !== null && m.p.step === lit));
    if (opts.onStep) opts.onStep(p ? p.step || null : null);
  }

  function zoomTo(p) {
    const [s0, s1] = home();
    let a, b;
    if (p.point) {
      const edges = [0, ...v.phases.flatMap(q => [q.start, q.end])].filter(e => Math.abs(e - p.start) > 1e-9);
      let d = Math.min(...edges.map(e => Math.abs(e - p.start)));
      if (!isFinite(d) || d <= 0) d = (s1 - s0) / 20;
      a = p.start - d * 1.25; b = p.start + d * 1.25;
    } else {
      const d = p.end - p.start;
      a = p.start - d * 0.15; b = p.end + d * 0.15;
    }
    if (b - a < MIN_SPAN) { const c = (a + b) / 2; a = c - MIN_SPAN / 2; b = c + MIN_SPAN / 2; }
    const same = st.zoom && st.pick === p.i && st.scale === "linear";
    st.scale = "linear";
    st.zoom = same ? null : [a, b];
    st.pick = same ? null : p.i;
    paint();
    const again = plot.querySelector(`.tlp-m[data-i="${p.i}"]`);
    if (again && document.activeElement !== again && opts.keepFocus !== false) again.focus({ preventScroll: true });
  }

  function paint() {
    hover = null;
    const W = Math.max(260, Math.floor(plot.clientWidth || 640));
    drawnW = plot.clientWidth ? W : 0;
    const narrow = W < 520;
    const G = narrow ? 88 : 104, R = 14, LH = narrow ? 30 : 32, AX = 36;
    const lanes = v.lanes || [];
    const log = st.scale === "log";
    const [lo, hi] = home();
    const px0 = G, px1 = W - R, pw = px1 - px0;
    let fa, fb, F;
    if (log) {
      F = fwd;
      const pad = (fwd(hi) - fwd(lo)) * 0.04;
      fa = fwd(lo) - pad; fb = fwd(hi) + pad;
    } else {
      F = t => t;
      const pad = (hi - lo) * 0.04;
      [fa, fb] = st.zoom || [lo - pad, hi + pad];
    }
    const X = t => px0 + (F(t) - fa) / (fb - fa) * pw;
    const T = x => { const f = fa + (x - px0) / pw * (fb - fa); return log ? back(f) : f; };
    const zx = X(0);
    const cut = v.cutoff && v.cutoff.at !== null && v.cutoff.at !== undefined ? X(v.cutoff.at) : null;
    const lim = v.freeze_limit && v.freeze_limit.at !== null && v.freeze_limit.at !== undefined ? X(v.freeze_limit.at) : null;
    const limIn = lim !== null && lim >= px0 - 0.5 && lim <= px1 + 0.5;
    const tops = [];
    if (cut !== null && cut >= px0 - 0.5 && cut <= px1 + 0.5) tops.push({ x: cut, text: v.cutoff.label, cls: "tlp-cutl" });
    if (limIn) tops.push({ x: lim, text: v.freeze_limit.label || "", cls: "tlp-freezel" });
    if (zx >= px0 - 0.5 && zx <= px1 + 0.5) tops.push({ x: zx, text: (v.zero || {}).label || "0", cls: "tlp-zerol" });
    const rows = tops.map(() => []);
    for (const tp of tops) {
      const want = tp.text.length * CW, right = W - 8 - tp.x, left = tp.x - 8;
      const at = (side, room) => side === "r" ? { side, room, a: tp.x + 4, b: tp.x + 4 + Math.min(want, room) }
        : { side, room, a: tp.x - 4 - Math.min(want, room), b: tp.x - 4 };
      const cands = [right >= want ? at("r", right) : null, left >= want ? at("l", left) : null].filter(Boolean);
      if (!cands.length) cands.push(right >= left ? at("r", right) : at("l", left));
      let placed = false;
      for (let r = 0; r < rows.length && !placed; r++) {
        for (const c of cands) {
          if (rows[r].some(([a, b]) => !(c.b + 8 <= a || c.a >= b + 8))) continue;
          rows[r].push([c.a, c.b]); tp.row = r; tp.c = c; placed = true; break;
        }
      }
      if (!placed) { tp.row = rows.length - 1; tp.c = cands[0]; }
    }
    const nRows = Math.max(1, ...tops.map(tp => tp.row + 1));
    const TOP = 26 + (nRows - 1) * 14;
    const LB = TOP + lanes.length * LH;
    const H = LB + AX;
    for (const b of scales) b.setAttribute("aria-pressed", String(b.dataset.scale === st.scale));
    reset.hidden = !st.zoom;
    root.dataset.scale = st.scale;
    root.dataset.zoomed = st.zoom ? "1" : "";

    const id = `tl${++UID}`;
    const s = el("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "tlp-svg" });
    const defs = el("defs", null, s);
    const clip = el("clipPath", { id: `${id}-c` }, defs);
    el("rect", { x: px0, y: TOP - 10, width: pw, height: LB - TOP + 10 }, clip);
    const pat = el("pattern", { id: `${id}-h`, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
    el("line", { x1: 0, y1: 0, x2: 0, y2: 6, class: "tlp-hatchline" }, pat);

    lanes.forEach((ln, i) => {
      const y = TOP + i * LH;
      el("rect", { x: 0, y, width: W, height: LH, class: `tlp-lanebg${i % 2 ? " odd" : ""}` }, s);
      const t = el("text", { x: 8, y: y + LH / 2, class: "tlp-lanel", "dominant-baseline": "central" }, s);
      t.textContent = clipText(ln.label, (G - 14) / CW);
    });
    const ticks = log ? logTicks(fa, fb, X, w) : linTicks(fa, fb, pw, w);
    for (const tk of ticks.list) {
      const x = X(tk.t);
      if (x < px0 - 0.5 || x > px1 + 0.5) continue;
      el("line", { x1: x, x2: x, y1: TOP, y2: LB, class: "tlp-grid" }, s);
      const anchor = x > W - 26 ? "end" : x < px0 + 12 ? "start" : "middle";
      const t = el("text", { x, y: LB + 14, class: "tlp-tick", "text-anchor": anchor }, s);
      t.textContent = tk.label;
    }
    const axis = el("text", { x: px1, y: H - 4, class: "tlp-axis", "text-anchor": "end" }, s);
    axis.textContent = log ? w.axis_log : String(w.axis || "").replace("{unit}", (w.unit_names || {})[ticks.unit] || ticks.unit);
    root.dataset.unit = log ? "log" : ticks.unit;

    if (zx >= px0 - 0.5 && zx <= px1 + 0.5) el("line", { x1: zx, x2: zx, y1: TOP - 6, y2: LB, class: "tlp-zero" }, s);
    if (limIn) {
      const g = el("g", { class: "tlp-flim", "data-key": "freeze" }, s);
      el("title", null, g).textContent = v.freeze_limit.tip || v.freeze_limit.label || "";
      el("line", { x1: lim, x2: lim, y1: TOP - 6, y2: LB, class: "tlp-freeze" }, g);
      el("line", { x1: lim, x2: lim, y1: TOP - 6, y2: LB, class: "tlp-hit" }, g);
      g.addEventListener("pointerenter", () => { if (!hover) cap.textContent = v.freeze_limit.tip || v.freeze_limit.label || ""; });
      g.addEventListener("pointerleave", () => say());
    }
    for (const tp of tops) {
      const r = tp.c.side === "r";
      const t = el("text", { x: r ? tp.x + 4 : tp.x - 4, y: 16 + tp.row * 14, class: tp.cls, "text-anchor": r ? "start" : "end" }, s);
      t.textContent = clipText(tp.text, tp.c.room / CW);
    }

    const layer = el("g", { "clip-path": `url(#${id}-c)` }, s);
    const labels = el("g", { class: "tlp-labels" }, s);
    marks = [];
    const taken = lanes.map(() => []);
    const placed = [];
    for (const p of v.phases) {
      const g = el("g", { class: `tlp-m st-${p.style} t-${p.tone}${p.style === "one_off" ? " dashed" : ""}`, tabindex: "0", role: "button",
        "aria-label": p.tip, "data-i": p.i, "data-kind": p.kind, "data-lane": p.lane, "data-step": p.step || null });
      el("title", null, g).textContent = p.tip;
      if (p.shape === "line") {
        const x = X(p.start);
        if (x < px0 - 1 || x > px1 + 1) continue;
        el("line", { x1: x, x2: x, y1: TOP - 6, y2: LB, class: "tlp-shape tlp-cut" }, g);
        el("line", { x1: x, x2: x, y1: TOP - 6, y2: LB, class: "tlp-hit" }, g);
        layer.insertBefore(g, layer.firstChild);
        marks.push({ p, el: g });
        continue;
      }
      const li = lanes.findIndex(l => l.key === p.lane);
      if (li < 0) continue;
      const y = TOP + li * LH, bh = LH - 12, by = y + 6, cy = by + bh / 2;
      let xa, xb;
      if (p.point) {
        const x = X(p.start), r = 6;
        if (x < px0 - r || x > px1 + r) continue;
        el("path", { d: `M${x} ${cy - r}L${x + r} ${cy}L${x} ${cy + r}L${x - r} ${cy}Z`, class: "tlp-shape" }, g);
        xa = x - r; xb = x + r;
      } else {
        xa = X(p.start); xb = X(p.end);
        if (xb < px0 || xa > px1) continue;
        xa = Math.max(xa, px0 - 2); xb = Math.min(xb, px1 + 2);
        if (xb - xa < 3) { const c = (xa + xb) / 2; xa = c - 1.5; xb = c + 1.5; }
        if (p.shape === "down" || p.shape === "up") {
          const rest = p.share !== null && p.share !== undefined ? Math.max(0.08, 1 - p.share) : 0.15;
          const lowY = by + bh - bh * rest;
          const pts = p.shape === "down" ? [[xa, by], [xb, lowY], [xb, by + bh], [xa, by + bh]] : [[xa, lowY], [xb, by], [xb, by + bh], [xa, by + bh]];
          el("polygon", { points: pts.map(q => q.join(",")).join(" "), class: "tlp-shape" }, g);
        } else {
          el("rect", { x: xa, y: by, width: xb - xa, height: bh, rx: 3, class: "tlp-shape" }, g);
          if (p.style === "auction") el("rect", { x: xa, y: by, width: xb - xa, height: bh, rx: 3, class: "tlp-hatch", fill: `url(#${id}-h)` }, g);
        }
      }
      layer.appendChild(g);
      marks.push({ p, el: g, li, xa, xb, cy });
      taken[li].push([xa, xb]);
    }
    for (const m of marks) {
      if (m.li === undefined) continue;
      const p = m.p, text = p.badge ? `${p.label} · ${p.badge}` : p.label;
      const free = (a, b) => ![...taken[m.li], ...placed.filter(q => q.li === m.li).map(q => q.r)]
        .some(([c, d]) => !(b <= c || a >= d) && !(c === m.xa && d === m.xb));
      const inside = m.xb - m.xa - 10;
      let x = null, anchor = "start", room = 0, cls = "tlp-mlabel";
      if (!p.point && inside >= Math.min(text.length, 12) * CW) { x = m.xa + 5; room = inside; cls += " in"; }
      else {
        const after = px1 - m.xb - 6, before = m.xa - px0 - 6;
        const want = Math.min(text.length, 12) * CW;
        if (after >= want && free(m.xb + 1, m.xb + 6 + Math.min(text.length * CW, after))) { x = m.xb + 5; room = after; }
        else if (before >= want && free(m.xa - 6 - Math.min(text.length * CW, before), m.xa - 1)) { x = m.xa - 5; anchor = "end"; room = before; }
      }
      if (x === null) continue;
      const str = clipText(text, room / CW);
      if (!str) continue;
      const t = el("text", { x, y: m.cy, class: cls, "text-anchor": anchor, "dominant-baseline": "central" }, labels);
      t.textContent = str;
      const wd = str.length * CW;
      placed.push({ li: m.li, r: anchor === "start" ? [x, x + wd] : [x - wd, x] });
    }
    for (const m of marks) {
      const g = m.el;
      g.addEventListener("pointerenter", () => { hover = m.p; say(); });
      g.addEventListener("pointerleave", () => { if (hover === m.p) { hover = null; say(); } });
      g.addEventListener("focus", () => { hover = m.p; say(); });
      g.addEventListener("blur", () => { if (hover === m.p) { hover = null; say(); } });
      g.addEventListener("click", e => { e.stopPropagation(); zoomTo(m.p); });
      g.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); zoomTo(m.p); } });
    }

    let drag = null, band = null;
    const sx = e => { const r = s.getBoundingClientRect(); return (e.clientX - r.left) * (W / (r.width || W)); };
    s.addEventListener("pointerdown", e => {
      if (e.pointerType === "touch" || e.button !== 0 || e.target.closest(".tlp-m")) return;
      const x = sx(e);
      if (x < px0 || x > px1) return;
      drag = { x0: x, id: e.pointerId };
      try { s.setPointerCapture(e.pointerId); } catch {  }
    });
    s.addEventListener("pointermove", e => {
      if (!drag || e.pointerId !== drag.id) return;
      const x = Math.min(px1, Math.max(px0, sx(e)));
      if (!band) band = el("rect", { y: TOP, height: LB - TOP, class: "tlp-band" }, s);
      band.setAttribute("x", Math.min(drag.x0, x)); band.setAttribute("width", Math.abs(x - drag.x0));
    });
    const end = e => {
      if (!drag || e.pointerId !== drag.id) return;
      const x = Math.min(px1, Math.max(px0, sx(e))), x0 = drag.x0;
      drag = null;
      if (band) { band.remove(); band = null; }
      if (Math.abs(x - x0) < 8) return;
      let a = T(Math.min(x, x0)), b = T(Math.max(x, x0));
      if (b - a < MIN_SPAN) { const c = (a + b) / 2; a = c - MIN_SPAN / 2; b = c + MIN_SPAN / 2; }
      st.scale = "linear"; st.zoom = [a, b]; st.pick = null;
      paint();
    };
    s.addEventListener("pointerup", end);
    s.addEventListener("pointercancel", () => { drag = null; if (band) { band.remove(); band = null; } });

    plot.replaceChildren(s);
    plot.dataset.view = `${Math.round(fa * 1000) / 1000},${Math.round(fb * 1000) / 1000}`;
    say();
  }

  paint();
  const fit = () => {
    if (!plot.isConnected) return false;
    const wNow = plot.clientWidth;
    if (wNow && Math.abs(wNow - drawnW) >= 1) paint();
    return true;
  };
  if (!plot.isConnected && typeof requestAnimationFrame === "function") {
    let tries = 0;
    const look = () => { if (!fit() && ++tries < 1200) requestAnimationFrame(look); };
    requestAnimationFrame(look);
  }
  if (typeof ResizeObserver === "function") {
    let shown = plot.isConnected;
    const ro = new ResizeObserver(() => {
      if (!plot.isConnected) { if (shown) ro.disconnect(); return; }
      shown = true;
      fit();
    });
    ro.observe(plot);
  }
  return {
    highlight(n) {
      lit = n === null || n === undefined ? null : n;
      if (!hover) for (const m of marks) m.el.classList.toggle("on", lit !== null && m.p.step === lit);
    },
  };
}
