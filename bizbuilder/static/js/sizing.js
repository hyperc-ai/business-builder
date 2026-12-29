import { h, svg, api, busy, toast, confirmAction, debounce, compact, usd, num, isNum, setTip } from "./core.js";
import { niceTicks } from "./orderbook.js";

const ST = new Map();
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
const phone = () => typeof matchMedia === "function" && matchMedia("(max-width: 760px)").matches;
const NEAR = 24;

function st(tid) {
  let s = ST.get(tid);
  if (!s) ST.set(tid, s = { open: null, why: "", sel: null, focus: null, data: null, previews: new Map(), loading: new Map(), preview: null, tableOpen: false, two: false });
  return s;
}

const axisUsd = v => v >= 1 ? "$" + compact(v) : "$" + (+v.toPrecision(2));

function tickUsd(ticks) {
  const step = ticks.length > 1 ? Math.abs(ticks[1].v - ticks[0].v) : 0;
  let d = 0;
  while (d < 4 && step && Math.abs(step * 10 ** d - Math.round(step * 10 ** d)) > 1e-6) d++;
  return v => d ? usd(v, Math.max(2, d)) : axisUsd(v);
}

function geom(spec) {
  const sub = !!spec.sub, H1 = spec.strategy === "confidence" ? (phone() ? 180 : 200) : 160;
  const g = { L: 58, R: 14, T: 24, B: 26, H1, H2: sub ? 70 : 0, GAP: sub ? 26 : 0 };
  g.Ht = g.T + g.H1 + g.GAP + g.H2 + g.B;
  return g;
}

function logTicks(lo, hi, width) {
  const out = [];
  for (let e = Math.floor(Math.log10(lo)) - 1; e <= Math.ceil(Math.log10(hi)) + 1; e++)
    for (const m of [1, 2, 5]) { const v = m * Math.pow(10, e); if (v >= lo * 0.999 && v <= hi * 1.001) out.push({ v, major: m === 1 }); }
  let shown = out;
  if (out.length * 46 > width) shown = out.filter(t => t.major);
  if (shown.length * 46 > width) shown = shown.filter((t, i) => i % 2 === 0);
  const keep = new Set(shown.map(t => t.v));
  return out.map(t => ({ ...t, label: keep.has(t.v) }));
}

function scale(kind, lo, hi, a, b, width) {
  if (kind === "log") {
    const l0 = Math.log10(lo), l1 = Math.log10(hi), f = v => a + (b - a) * (Math.log10(Math.max(v, lo)) - l0) / ((l1 - l0) || 1);
    return { f, lo, hi, ticks: logTicks(lo, hi, width) };
  }
  const f = v => a + (b - a) * (v - lo) / ((hi - lo) || 1);
  return { f, lo, hi, ticks: niceTicks(lo, hi, Math.max(2, Math.min(6, Math.floor(width / 70)))).map(v => ({ v, label: true, major: true })) };
}

export function sizeBlock(t, b, opts = {}) {
  const sz = t.size || {}, s = st(t.id), params = opts.params || new URLSearchParams();
  if (!sz.editable || !sz.offered)
    return h("div", { class: "cy-pblock sz sz-static" },
      sz.editable && sz.cart && (sz.cart.actions || []).length ? cartBanner(t, sz.cart, opts) : null,
      h("div", { class: "small" }, sz.summary || ""), sz.editable && sz.why ? h("div", { class: "small dim" }, sz.why) : null);
  const det = h("details", { class: "cy-pblock sz", "data-tid": String(t.id) });
  const cartBox = cartBanner(t, sz.cart, opts);
  const body = h("div", { class: "sz-body" }, cartBox, h("div", { class: "small muted sz-wait" }, "…"));
  det.append(h("summary", { class: "small" }, sz.summary || sz.title || ""), body);
  const why = sz.open ? `${(sz.cart && sz.cart.state) || ""}:${sz.cart && sz.cart.held ? 1 : 0}` : "";
  det.open = s.open !== null && s.why === why ? s.open : !!(sz.open || (s.open !== null ? s.open : opts.selected && params.has("size")));
  let shown = det.open;
  det.addEventListener("toggle", () => { if (det.open === shown) return; shown = det.open; s.open = det.open; s.why = why; if (det.open) load(); });
  let plots = [], prevBox = null, useBtn = null, tableBox = null, resizeObs = null, drawnW = 0;

  async function load(force = false) {
    if (!force && s.data && s.data.version === sz.version) { render(); return; }
    let d;
    try { d = await api(`portfolios/${t.id}/sizing`); }
    catch (e) { if (det.isConnected) put(body, cartBox, h("div", { class: "small neg" }, String((e && e.message) || e))); return; }
    if (s.data && s.data.version !== d.version) {
      s.previews.clear(); s.preview = null;
      const was = s.sel ? find(s.data, s.sel) : null, now = was ? find(d, s.sel) : null;
      if (was && !(now && now.sig === was.sig)) { const same = d.points.find(p => p.sig === was.sig); s.sel = same ? same.id : null; }
    }
    s.data = d;
    render();
  }

  const find = (d, id) => d && (d.points.find(p => p.id === id) || d.points.find(p => (p.also || []).includes(id)));
  const byId = id => find(s.data, id);

  function initialSel(d) {
    if (s.sel && byId(s.sel)) return byId(s.sel).id;
    const q = opts.selected ? params.get("size") : null;
    if (q && byId(q)) return byId(q).id;
    return (byId(d.preselect) || d.points[0] || {}).id;
  }

  function render() {
    const d = s.data;
    if (!d) return;
    if (!d.offered) { put(body, cartBox, h("div", { class: "small dim" }, d.why || "")); return; }
    s.sel = initialSel(d);
    const line = (text, cls = "small dim") => text ? h("div", { class: cls }, text) : null;
    const texts = h("div", { class: "sz-texts" },
      d.budget && d.budget.value !== null ? line(d.budget.text, "small " + (d.budget.over ? "sz-warn" : "dim")) : null,
      line(d.recommended_text, "small"), line(d.empty, "small sz-warn"),
      line(d.basis && d.basis.text), line(d.sweep && d.sweep.note),
      d.gated ? h("div", { class: "banner warn sz-gated small" }, h("b", null, d.gated.label), " ", d.gated.text) : null,
      line(d.fees && d.fees.text), (d.caveats || []).map(c => line(c, "small muted")), line(d.estimate_note, "small muted"));
    const box = h("div", { class: "sz-plots" + (s.two ? " two" : "") });
    plots = ["volume", "variety"].map(k => ({ k, spec: d.plots[k], wrap: h("div", { class: "sz-plot", "data-plot": k, style: { minHeight: `${geom(d.plots[k]).Ht}px` } }) }));
    plots.forEach(P => box.append(h("div", { class: "sz-pcol" }, h("div", { class: "sz-ptitle small", tip: P.spec.tip }, P.spec.title), P.wrap)));
    prevBox = h("div", { class: "sz-prev", "aria-live": "polite" });
    useBtn = h("button", { class: "btn sm primary", disabled: true, tip: d.action.tip, onclick: busy(useSize) }, d.action.label);
    const undo = d.undo ? h("button", { class: "btn sm ghost", tip: d.undo.tip, onclick: busy(undoSize) }, d.undo.label) : null;
    tableBox = allSizes(d);
    put(body, cartBox, texts, box, legend(d), prevBox, h("div", { class: "row sz-acts" }, useBtn, undo), tableBox);
    const cached = s.previews.get(`${d.version}:${s.sel}`);
    if (cached) { s.preview = cached; drawPreview(cached); updateButtons(); }
    requestAnimationFrame(() => { drawPlots(); select(s.sel, { quiet: true }); restoreFocus(); });
    if (resizeObs) resizeObs.disconnect();
    if (typeof ResizeObserver === "function") {
      resizeObs = new ResizeObserver(debounce(() => {
        if (!box.isConnected) { resizeObs.disconnect(); return; }
        if (Math.abs(box.clientWidth - drawnW) > 2) { drawnW = box.clientWidth; drawPlots(); select(s.sel, { quiet: true }); }
      }, 120));
      resizeObs.observe(box);
    }
  }

  function drawPlots() {
    const d = s.data;
    if (!d || !plots.length) return;
    const host = plots[0].wrap.closest(".sz-plots");
    const a = document.activeElement, dot = a && a.closest && host.contains(a) ? a.closest(".sz-pt") : null;
    const keep = dot ? { plot: dot.closest(".sz-plot").dataset.plot, id: dot.dataset.pt } : null;
    drawnW = host.clientWidth;
    s.two = host.clientWidth >= 760;
    host.classList.toggle("two", s.two);
    plots.forEach(P => drawPlot(P, d));
    const P = keep && plots.find(x => x.k === keep.plot), dt = P && P.dots && P.dots.find(x => x.p.id === keep.id);
    if (dt) focusDot(P, dt);
  }

  function drawPlot(P, d) {
    const spec = P.spec, pts = d.points.filter(p => p.strategy === spec.strategy || p.strategy === "both");
    const W = Math.max(260, P.wrap.clientWidth || 600), sub = spec.sub;
    const { L, R, T, H1, H2, GAP, Ht } = geom(spec);
    const sv = svg("svg", { width: W, height: Ht, viewBox: `0 0 ${W} ${Ht}`, class: "sz-svg", role: "radiogroup", "aria-label": spec.title });
    const xv = p => spec.x.field === "total" ? p.total : p.n_lines;
    let xs;
    if (spec.x.scale === "log") {
      const pos = pts.map(xv).filter(v => v > 0), lo = Math.min(...pos), hi = Math.max(...pos);
      xs = scale("log", lo / 1.4, hi * 1.4, L, W - R, W - L - R);
      xs.zero = lo / 2;
    } else {
      const vals = pts.map(xv), lo = Math.min(...vals), hi = Math.max(...vals), pad = spec.x.field === "n_lines" ? 0.5 : (hi - lo) * 0.05 || 1;
      xs = scale("linear", Math.max(0, lo - pad), hi + pad, L, W - R, W - L - R);
      if (spec.x.field === "n_lines") xs.ticks = xs.ticks.filter(tk => Number.isInteger(tk.v) && tk.v >= 1);
    }
    const X = p => xs.f(xv(p) > 0 || spec.x.scale !== "log" ? xv(p) : xs.zero);
    const ys = pts.map(p => p.expected_profit), y0 = Math.min(0, ...ys), y1 = Math.max(0, ...ys), yp = (y1 - y0) * 0.08 || 1;
    const yS = scale("linear", y0 - (y0 < 0 ? yp : 0), y1 + yp, T + H1, T, H1);
    yS.ticks = niceTicks(y0 - (y0 < 0 ? yp : 0), y1 + yp, 4).map(v => ({ v, label: true }));
    const Y = p => yS.f(p.expected_profit);
    const grid = svg("g", { class: "sz-grid", "aria-hidden": "true" }, sv);
    const yl = tickUsd(yS.ticks);
    yS.ticks.forEach(tk => {
      const y = yS.f(tk.v);
      svg("line", { x1: L, x2: W - R, y1: y, y2: y, class: tk.v === 0 ? "sz-zero" : "sz-gl" }, grid);
      svg("text", { x: L - 6, y: y + 3.5, "text-anchor": "end", class: "sz-ax" }, grid).textContent = (tk.v < 0 ? "−" : "") + yl(Math.abs(tk.v));
    });
    const xAxisY = T + H1 + GAP + H2, xl = spec.x.scale === "log" ? axisUsd : tickUsd(xs.ticks);
    xs.ticks.forEach(tk => {
      const x = xs.f(tk.v);
      svg("line", { x1: x, x2: x, y1: T, y2: xAxisY, class: tk.major ? "sz-gl" : "sz-gl minor" }, grid);
      if (tk.label) svg("text", { x, y: xAxisY + 15, "text-anchor": "middle", class: "sz-ax" }, grid).textContent =
        spec.x.field === "total" ? xl(tk.v) : num(tk.v, 0);
    });
    svg("text", { x: W - R, y: Ht - 2, "text-anchor": "end", class: "sz-axl" }, grid).textContent = spec.x.label;
    svg("text", { x: 4, y: T - 12, class: "sz-axl" }, grid).textContent = spec.y.label;
    const budget = d.budget && d.budget.value;
    if (isNum(budget) && spec.x.field === "total" && budget >= xs.lo && budget <= xs.hi) {
      const x = xs.f(budget);
      if (x >= L && x <= W - R) svg("line", { x1: x, x2: x, y1: T, y2: T + H1, class: "sz-bud", "aria-hidden": "true" }, sv);
    }
    if (sub) {
      const top = T + H1 + GAP, tot = pts.map(p => p.total).filter(v => v > 0);
      const lo = Math.min(...tot, isNum(budget) ? budget : Infinity), hi = Math.max(...tot, isNum(budget) ? budget : 0);
      const sS = sub.scale === "log" ? scale("log", lo / 1.4, hi * 1.4, top + H2, top, H2) : scale("linear", 0, hi * 1.1, top + H2, top, H2);
      const g = svg("g", { class: "sz-sub", "aria-hidden": "true" }, sv);
      svg("rect", { x: L, y: top, width: W - L - R, height: H2, class: "sz-subbg" }, g);
      svg("text", { x: 4, y: top - 9, class: "sz-axl" }, g).textContent = sub.label;
      const ends = sS.ticks.filter(tk => tk.label), sl = sub.scale === "log" ? axisUsd : tickUsd(sS.ticks);
      [ends[0], ends[ends.length - 1]].filter(Boolean).forEach(tk => {
        svg("text", { x: L - 6, y: sS.f(tk.v) + 3.5, "text-anchor": "end", class: "sz-ax" }, g).textContent = sl(tk.v);
      });
      if (isNum(budget)) { const y = sS.f(budget); if (y >= top && y <= top + H2) svg("line", { x1: L, x2: W - R, y1: y, y2: y, class: "sz-bud" }, g); }
      pts.forEach(p => svg("circle", { cx: X(p), cy: sS.f(Math.max(p.total, lo / 1.4)), r: 2.6,
        class: `sz-sd ${p.strategy === "variety" ? "sz-v" : "sz-c"}${p.in_budget ? "" : " sz-dim"}` }, g));
    }
    const full = pts.find(p => p.id === "full");
    spec.lines.forEach(ln => {
      const on = pts.filter(p => p.id === "full" || (p.on_curve && (p.in || []).some(x => ln.series.includes(x))));
      if (on.length < 2 || (on.length === 2 && !full)) return;
      on.sort((a, c) => X(a) - X(c) || Y(a) - Y(c));
      svg("polyline", { points: on.map(p => `${X(p).toFixed(1)},${Y(p).toFixed(1)}`).join(" "),
        class: `sz-ln ${ln.style === "dashed" ? "sz-l2" : "sz-l1"} ${spec.strategy === "variety" ? "sz-v" : "sz-c"}`, "aria-hidden": "true" }, sv);
    });
    const ring = svg("circle", { r: 0, class: "sz-ring", "aria-hidden": "true", visibility: "hidden" }, sv);
    const dots = [];
    const order = [...pts].sort((a, c) => (xv(a) - xv(c)) || (a.expected_profit - c.expected_profit));
    order.forEach(p => {
      const x = X(p), y = Y(p), only = (p.in || []).every(v => (spec.marks || []).includes(v)) && p.id !== "full";
      const cloud = !p.on_curve && (p.in || []).some(v => (spec.cloud || []).includes(v)) && !only;
      const cls = ["sz-pt", p.strategy === "variety" ? "sz-v" : "sz-c", p.exact ? "" : "sz-est", p.in_budget ? "" : "sz-dim",
        p.id === "full" ? "sz-full" : "", cloud ? "sz-cloud" : "", only ? "sz-mark" : ""].filter(Boolean).join(" ");
      const g = svg("g", { class: cls, role: "radio", "aria-checked": "false", "aria-label": `${p.label} — ${p.line}`, "data-pt": p.id, "data-sig": p.sig, tabindex: "-1" }, sv);
      const r = cloud ? 3 : 4.5;
      if (only) svg("rect", { x: x - r, y: y - r, width: 2 * r, height: 2 * r, class: "sz-shape" }, g);
      else if (p.strategy === "variety") svg("path", { d: `M${x},${y - r - 1} L${x + r + 1},${y} L${x},${y + r + 1} L${x - r - 1},${y} Z`, class: "sz-shape" }, g);
      else svg("circle", { cx: x, cy: y, r: p.id === "full" ? 5.5 : r, class: "sz-shape" }, g);
      if (p.recommended) svg("text", { x: x + 6, y: y - 6, class: "sz-star", "aria-hidden": "true" }, g).textContent = "★";
      dots.push({ el: g, p, x, y, xv: xv(p), r });
    });
    P.dots = dots; P.ring = ring; P.svg = sv;
    const tip = h("div", { class: "cy-tip sz-tip", "aria-live": "polite", hidden: true });
    P.tip = tip;
    const near = e => {
      const rc = sv.getBoundingClientRect(), px = e.clientX - rc.left, py = e.clientY - rc.top;
      let best = null, bd = NEAR * NEAR;
      dots.forEach(dt => { const dd = (dt.x - px) ** 2 + (dt.y - py) ** 2; if (dd <= bd) { bd = dd; best = dt; } });
      return best;
    };
    sv.addEventListener("pointermove", e => { const dt = near(e); if (dt) showTip(P, dt); else if (!P.wrap.contains(document.activeElement)) hideTip(P); });
    sv.addEventListener("pointerleave", () => { if (!P.wrap.contains(document.activeElement)) hideTip(P); });
    sv.addEventListener("click", e => { const dt = near(e); if (dt) { select(dt.p.id); showTip(P, dt); } });
    sv.addEventListener("focusin", e => {
      const dt = dots.find(x => x.el === e.target);
      if (!dt) return;
      dots.forEach(x => x.el.setAttribute("tabindex", x === dt ? "0" : "-1"));
      s.focus = { plot: P.k, id: dt.p.id };
      showTip(P, dt);
    });
    sv.addEventListener("focusout", e => {
      hideTip(P);
      const el = e.target;
      if (!(e.relatedTarget && sv.contains(e.relatedTarget))) setTimeout(() => { if (el.isConnected && s.focus && s.focus.id === (el.dataset && el.dataset.pt)) s.focus = null; }, 0);
    });
    sv.addEventListener("keydown", e => {
      const i = dots.findIndex(x => x.el === document.activeElement);
      if (i < 0) return;
      const cur = dots[i];
      let to = null;
      if (e.key === "ArrowRight") to = i + 1;
      else if (e.key === "ArrowLeft") to = i - 1;
      else if (e.key === "Home") to = 0;
      else if (e.key === "End") to = dots.length - 1;
      else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        const up = e.key === "ArrowUp";
        const same = dots.filter(x => x.xv === cur.xv && (up ? x.p.expected_profit > cur.p.expected_profit : x.p.expected_profit < cur.p.expected_profit));
        e.preventDefault();
        if (!same.length) return;
        same.sort((a, c) => up ? a.p.expected_profit - c.p.expected_profit : c.p.expected_profit - a.p.expected_profit);
        focusDot(P, same[0]);
        return;
      } else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(cur.p.id); showTip(P, cur); return; }
      else if (e.key === "Escape") { hideTip(P); return; }
      if (to === null) return;
      e.preventDefault();
      focusDot(P, dots[Math.max(0, Math.min(dots.length - 1, to))]);
    });
    put(P.wrap, sv, tip);
  }

  function focusDot(P, dt) {
    P.dots.forEach(x => x.el.setAttribute("tabindex", x === dt ? "0" : "-1"));
    s.focus = { plot: P.k, id: dt.p.id };
    dt.el.focus({ preventScroll: true });
  }
  function restoreFocus() {
    const a = document.activeElement;
    if (!s.focus || (a && a !== document.body)) return;
    const P = plots.find(x => x.k === s.focus.plot), dt = P && P.dots && P.dots.find(x => x.p.id === s.focus.id);
    if (dt) focusDot(P, dt);
  }
  function showTip(P, dt) {
    put(P.tip, h("div", { class: "cy-tipl" }, dt.p.label), h("div", { class: "cy-tips" }, dt.p.line));
    P.tip.hidden = false;
    const wr = P.wrap.getBoundingClientRect(), tw = P.tip.offsetWidth, th = P.tip.offsetHeight;
    let left = dt.x - tw / 2, top = dt.y - th - 10;
    if (top < 0) top = dt.y + 12;
    P.tip.style.left = `${Math.max(2, Math.min(left, wr.width - tw - 2))}px`;
    P.tip.style.top = `${top}px`;
  }
  function hideTip(P) { if (P.tip) P.tip.hidden = true; }

  function select(id, { quiet = false } = {}) {
    const p = byId(id);
    if (!p) return;
    s.sel = p.id;
    plots.forEach(P => {
      if (!P.dots) return;
      let hit = null;
      P.dots.forEach(dt => {
        const on = dt.p.sig === p.sig;
        dt.el.classList.toggle("sz-sel", on);
        dt.el.setAttribute("aria-checked", on ? "true" : "false");
        if (on && !hit) hit = dt;
      });
      const stop = P.dots.find(x => x.el === document.activeElement) || hit || P.dots[0];
      P.dots.forEach(x => x.el.setAttribute("tabindex", x === stop ? "0" : "-1"));
      if (hit) { P.ring.setAttribute("cx", hit.x); P.ring.setAttribute("cy", hit.y); P.ring.setAttribute("r", hit.r + 2.5); P.ring.setAttribute("visibility", "visible"); }
      else P.ring.setAttribute("visibility", "hidden");
    });
    if (tableBox) tableBox.querySelectorAll("input[type=radio]").forEach(r => { r.checked = r.value === p.id; });
    if (!quiet) {
      params.set("p", String(t.id));
      params.set("size", p.id);
      if (opts.syncUrl) opts.syncUrl();
    }
    loadPreview(p.id);
    updateButtons();
  }

  async function loadPreview(id) {
    const d = s.data, key = `${d.version}:${id}`;
    let pv = s.previews.get(key);
    if (!pv) {
      s.preview = null;
      updateButtons();
      if (prevBox) put(prevBox, h("div", { class: "small muted" }, "…"));
      let req = s.loading.get(key);
      if (!req) {
        req = api(`portfolios/${t.id}/sizing/points/${encodeURIComponent(id)}`).finally(() => s.loading.delete(key));
        s.loading.set(key, req);
      }
      try { pv = await req; }
      catch (e) { if (s.sel === id && prevBox) put(prevBox, h("div", { class: "small neg" }, String((e && e.message) || e))); return; }
      s.previews.set(key, pv);
    }
    if (s.sel !== id || !det.isConnected || !s.data || s.data.version !== d.version) return;
    s.preview = pv;
    drawPreview(pv);
    updateButtons();
  }

  function drawPreview(pv) {
    if (!prevBox) return;
    const H = pv.headers || {};
    const rows = (pv.lines || []).map(l => h("tr", null, h("td", { class: "k" }, l.key), h("td", { class: "small" }, l.title || ""),
      h("td", { class: "num" }, l.qty_label), h("td", { class: "num" }, usd(l.cost)), h("td", { class: "num" }, l.profit_label),
      h("td", { class: "small muted" }, l.held_label || "")));
    const left = pv.left_out && pv.left_out.n ? h("details", { class: "small" }, h("summary", null, pv.left_out.label),
      h("ul", { class: "cy-changes" }, pv.left_out.lines.map(l => h("li", null, h("span", { class: "mono" }, l.key), l.title ? ` — ${l.title}` : "", ` × ${num(l.qty)}`)))) : null;
    put(prevBox, h("div", { class: "sz-psum" }, h("b", null, pv.point.label)), h("div", { class: "small" }, pv.summary), h("div", { class: "small dim" }, pv.compare),
      h("div", { class: "tablewrap", style: { maxHeight: "260px", marginTop: ".4rem" } }, h("table", { class: "t cy-lines" },
        h("thead", null, h("tr", null, h("th", null, H.key || ""), h("th", null, H.title || ""), h("th", { class: "num" }, H.qty || ""),
          h("th", { class: "num" }, H.cost || ""), h("th", { class: "num" }, H.profit || ""), h("th", null, ""))), h("tbody", null, rows))), left);
  }

  function updateButtons() {
    const d = s.data;
    if (!useBtn || !d) return;
    const p = byId(s.sel), pv = s.preview, chosen = d.chosen ? d.chosen.sig : d.full.sig;
    const fresh = !!(pv && p && pv.point.id === p.id && pv.version === d.version);
    const same = !!(p && p.sig === chosen);
    useBtn.disabled = !fresh || same || !d.can_choose.ok;
    setTip(useBtn, same ? d.action.same_tip : d.can_choose.ok ? d.action.tip : d.can_choose.why);
  }

  async function post(body) {
    try {
      const r = await api(`portfolios/${t.id}/size`, { body });
      toast(r && r.said ? r.said : "", "success");
      s.data = null; s.preview = null; s.previews.clear();
      if (opts.reload) await opts.reload();
    } catch (e) {
      if (e && e.status === 409) { s.data = null; s.preview = null; s.previews.clear(); load(true); }
      throw e;
    }
  }
  async function useSize() {
    const d = s.data, pv = s.preview;
    if (!d || !pv) return;
    const ok = await confirmAction({ title: d.action.label, text: pv.confirm, okText: d.action.label, okTip: d.action.tip, steer: false });
    if (ok) await post({ point: s.sel, version: d.version });
  }
  async function undoSize() {
    const d = s.data;
    if (!d || !d.undo) return;
    const ok = await confirmAction({ title: d.undo.label, text: d.undo.confirm, okText: d.undo.label, okTip: d.undo.tip, steer: false });
    if (ok) await post({ ...d.undo.body, version: d.version });
  }

  function legend(d) {
    const sw = { confidence: "sz-sw c", variety: "sz-sw v", ladder: "sz-sw l2", random: "sz-sw cloud", estimate: "sz-sw est",
      full: "sz-sw full", budget: "sz-sw mark", risk: "sz-sw mark", available: "sz-sw mark", recommended: "sz-sw star" };
    return h("div", { class: "cy-legend small sz-legend" }, (d.legend || []).map(it =>
      h("span", { class: "cy-key" }, h("i", { class: sw[it.id] || "sz-sw", "aria-hidden": "true" }, it.id === "recommended" ? "★" : ""), it.label.replace(/^★ /, ""))));
  }

  function allSizes(d) {
    const T = d.table, Hd = T.headers;
    const rows = d.points.map(p => h("tr", { class: p.in_budget ? "" : "np" },
      h("td", null, h("input", { type: "radio", name: `sz-${t.id}`, value: p.id, "aria-label": p.label, onchange: () => select(p.id) })),
      h("td", { class: "small" }, p.label), h("td", { class: "num" }, num(p.n_lines, 0)), h("td", { class: "num" }, num(p.n_units)),
      h("td", { class: "num" }, usd(p.total)), h("td", { class: "num" }, (p.exact ? "" : "≈ ") + usd(p.expected_profit)),
      h("td", { class: "small" }, d.budget && d.budget.value !== null ? (p.in_budget ? T.yes : T.no) : "")));
    const dt = h("details", { class: "sz-table" }, h("summary", { class: "small" }, `${T.title} (${d.points.length})`),
      h("div", { class: "tablewrap", style: { maxHeight: "320px", marginTop: ".4rem" } }, h("table", { class: "t" },
        h("thead", null, h("tr", null, h("th", null, ""), h("th", null, Hd.size), h("th", { class: "num" }, Hd.items), h("th", { class: "num" }, Hd.units),
          h("th", { class: "num" }, Hd.total), h("th", { class: "num" }, Hd.profit), h("th", null, Hd.budget))), h("tbody", null, rows))));
    dt.open = s.tableOpen;
    dt.addEventListener("toggle", () => { s.tableOpen = dt.open; });
    return dt;
  }

  if (det.open) load();
  return det;
}

function cartBanner(t, c, opts) {
  if (!c || !(c.label || (c.actions || []).length)) return null;
  const act = a => h("button", { class: "btn sm", tip: a.tip, onclick: busy(async () => {
    const ok = await confirmAction({ title: a.label, text: a.confirm || "", okText: a.label, okTip: a.tip, steer: false });
    if (!ok) return;
    const r = await api(`portfolios/${t.id}/size_cart`, { body: a.body || {} });
    toast(r && r.said ? r.said : "", "success");
    if (opts.reload) await opts.reload();
  }) }, a.label);
  return h("div", { class: `banner ${c.in_sync ? "" : "warn"} sz-cart small`, "data-state": c.state },
    h("div", { class: "grow" }, h("b", null, c.label), c.text ? h("div", null, c.text) : null,
      (c.actions || []).length ? h("div", { class: "row", style: { marginTop: ".4rem" } }, c.actions.map(act)) : null));
}
