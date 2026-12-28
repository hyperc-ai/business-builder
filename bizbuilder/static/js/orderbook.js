import { h, svg, isNum, num, int, usd, TOUCH, debounce } from "./core.js";

const METHOD = { roll: "Roll", corwin_schultz: "Corwin–Schultz", floor: "floor" };

function cssVar(name, fallback) {
  const v = typeof getComputedStyle === "function" ? getComputedStyle(document.documentElement).getPropertyValue(name).trim() : "";
  return v || fallback;
}
export function palette() {
  return { up: cssVar("--green", "#6FCB82"), down: cssVar("--red", "#EE765F"), gold: cssVar("--gold", "#E9AF45"),
    blue: cssVar("--blue", "#8FB6EA"), muted: cssVar("--ink3", "#828b9c"), violet: cssVar("--violet", "#B79CF0"),
    cyan: cssVar("--cyan", "#77D2D8"), ink2: cssVar("--ink2", "#B9BFCC") };
}

export function niceTicks(min, max, n) {
  const span = max - min || 1, raw = span / n, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const s = [1, 2, 2.5, 5, 10].map(m => m * p).find(m => m >= raw) || p;
  const out = [];
  for (let v = Math.ceil(min / s) * s; v <= max + 1e-9; v += s) out.push(+v.toFixed(10));
  return out;
}
export const fmt = (v, d) => !isNum(v) ? "—" : d !== undefined ? v.toFixed(d)
  : Math.abs(v) >= 10000 ? v.toFixed(0) : Math.abs(v) >= 100 ? v.toFixed(1) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toFixed(3);
export const pct = v => isNum(v) ? `${Math.round(100 * v)}%` : "—";
export const sgn = (v, d) => isNum(v) ? (v >= 0 ? "+" : "−") + fmt(Math.abs(v), d) : "—";
export function tlabel(ts, interval) {
  if (!isNum(ts)) return "";
  const iso = new Date(ts * 1000).toISOString();
  return interval >= 7200 ? iso.slice(5, 10) + " " + iso.slice(11, 16) : iso.slice(11, 16);
}

export function linfit(pts) {
  const n = pts.length;
  if (!n) return { a: 0, b: 0, r2: 0, n: 0 };
  let mx = 0, my = 0; pts.forEach(p => { mx += p[0]; my += p[1]; }); mx /= n; my /= n;
  let sxx = 0, sxy = 0; pts.forEach(p => { sxx += (p[0] - mx) ** 2; sxy += (p[0] - mx) * (p[1] - my); });
  const b = sxx > 0 ? sxy / sxx : 0, a = my - b * mx;
  let st = 0, sr = 0; pts.forEach(p => { st += (p[1] - my) ** 2; sr += (p[1] - a - b * p[0]) ** 2; });
  return { a, b, r2: st > 0 ? Math.max(0, 1 - sr / st) : 0, n };
}
export function ma(ys, w) {
  return ys.map((_, i) => {
    if (i < w - 1) return null;
    let s = 0, k = 0;
    for (let j = i - w + 1; j <= i; j++) if (isNum(ys[j])) { s += ys[j]; k++; }
    return k >= w / 2 ? s / k : null;
  });
}

export function chart(root, cfg) {
  const C = palette();
  if (root._xc) root._xc.disconnect();
  root.replaceChildren();
  root.classList.add("xc");
  root.classList.toggle("xc-axl", !!cfg.axisLine);
  const n = cfg.n, N = n + (cfg.future || 0);
  const boxW = Math.max(240, Math.floor((cfg.snug && root.getBoundingClientRect().width) || root.clientWidth
    || (root.parentNode && root.parentNode.clientWidth) || 640));
  const AX = boxW < 480 ? 50 : 60;
  const minSlot = cfg.minSlot ?? (boxW < 600 ? 6 : 1.4);
  const plotW = Math.max(boxW - AX, Math.ceil(N * minSlot) + 10);
  const sw = (plotW - 10) / Math.max(N, 1), X = i => 5 + (i + 0.5) * sw;
  const scroller = h("div", { class: "xc-scroll", tabindex: "0", role: "group",
    "aria-label": `${cfg.label || "Chart"} — arrow keys step through it, Enter opens one` });
  const tip = h("div", { class: "xc-tip", hidden: true, "aria-live": "polite" });
  root.append(scroller, tip);
  const step = Math.max(1, Math.round(84 / sw));
  const xts = [];
  const panes = cfg.panes.map((p, k) => pane(p, k === cfg.panes.length - 1, k));

  function linePath(ys, Y, connect) {
    let d = "", on = false;
    ys.forEach((v, i) => {
      if (!isNum(v)) { if (!connect) on = false; return; }
      d += `${on ? "L" : "M"}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`;
      on = true;
    });
    return d;
  }

  function draw(s, sr, Y, top, bottom) {
    const base = Math.min(Math.max(0, Y.inv(bottom)), Y.inv(top));
    if (sr.type === "candle") {
      const bw = Math.max(1, sw * 0.62);
      sr.ohlc.forEach((c, i) => {
        if (!c) return;
        const col = c.c >= c.o ? (sr.up || C.up) : (sr.down || C.down);
        svg("line", { x1: X(i), x2: X(i), y1: Y(c.h), y2: Y(c.l), stroke: col, "stroke-width": 1 }, s);
        if (sw >= 2.2) {
          const y0 = Y(Math.max(c.o, c.c)), y1 = Y(Math.min(c.o, c.c));
          svg("rect", { x: X(i) - bw / 2, y: y0, width: bw, height: Math.max(1, y1 - y0), fill: col }, s);
        }
      });
    } else if (sr.type === "stack") {
      const bw = Math.max(1, sw * ((typeof sr.w === "function" ? sr.w(sw) : sr.w) || 0.62));
      const crisp = bw >= sw - 0.01 ? { "shape-rendering": "crispEdges" } : {};
      for (let i = 0; i < n; i++) {
        let run = 0;
        for (const p of sr.parts) {
          const v = p.y[i];
          if (!isNum(v) || v <= 0) continue;
          const y0 = Y(run + v), y1 = Y(run);
          svg("rect", { x: X(i) - bw / 2, y: y0, width: bw, height: Math.max(0.5, y1 - y0), fill: p.color, opacity: sr.opacity ?? 1, ...crisp }, s);
          run += v;
        }
      }
    } else if (sr.type === "bar") {
      const bw = Math.max(1, sw * (sr.w || 0.62));
      sr.y.forEach((v, i) => {
        if (!isNum(v)) return;
        const y0 = Y(Math.max(v, base)), y1 = Y(Math.min(v, base));
        svg("rect", { x: X(i) - bw / 2, y: y0, width: bw, height: Math.max(1, y1 - y0), rx: bw > 5 ? 1.5 : 0,
          fill: sr.colorOf ? sr.colorOf(i, v) : (sr.color || (v >= 0 ? C.up : C.down)), opacity: sr.opacity ?? 0.85 }, s);
      });
    } else {
      const d = linePath(sr.y, Y, sr.connect);
      if (!d) return;
      if (sr.area) {
        let a = "", run = [];
        const flush = () => {
          if (run.length > 1) a += `M${X(run[0]).toFixed(1)} ${Y(base).toFixed(1)}` + run.map(i => `L${X(i).toFixed(1)} ${Y(sr.y[i]).toFixed(1)}`).join("")
            + `L${X(run[run.length - 1]).toFixed(1)} ${Y(base).toFixed(1)}Z`;
          run = [];
        };
        sr.y.forEach((v, i) => { if (isNum(v)) run.push(i); else flush(); });
        flush();
        if (a) svg("path", { d: a, fill: sr.color || C.blue, opacity: 0.1 }, s);
      }
      svg("path", { d, fill: "none", stroke: sr.color || C.blue, "stroke-width": sr.width || 1.5, "stroke-dasharray": sr.dash || "",
        "stroke-linejoin": "round", opacity: sr.opacity ?? 1 }, s);
      if (sr.dots && sw > 6) sr.y.forEach((v, i) => {
        if (isNum(v)) svg("circle", { cx: X(i), cy: Y(v), r: sr.dotR || 2, fill: sr.dotColorOf ? sr.dotColorOf(i, v) : (sr.color || C.blue) }, s);
      });
    }
  }

  function pane(p, last, k) {
    const H = p.h, top = 10, bottom = H - (last ? 34 : 6), ih = bottom - top;
    const vals = [];
    for (const s of p.series) {
      if (s.type === "candle") s.ohlc.forEach(c => { if (c) vals.push(c.h, c.l); });
      else if (s.type === "stack") {
        vals.push(0);
        for (let i = 0; i < n; i++) vals.push(s.parts.reduce((t, p) => t + (isNum(p.y[i]) && p.y[i] > 0 ? p.y[i] : 0), 0));
      } else s.y.forEach(v => { if (isNum(v)) vals.push(v); });
    }
    if (p.ref && isNum(p.ref.value)) vals.push(p.ref.value);
    if (p.zero) vals.push(0);
    let lo = vals.length ? Math.min(...vals) : 0, hi = vals.length ? Math.max(...vals) : 1;
    if (lo === hi) { lo -= 1; hi += 1; }
    const pad = (hi - lo) * 0.08;
    if (!(p.floor0 && lo >= 0)) lo -= pad;
    hi += pad;
    const Y = v => top + (hi - v) / (hi - lo) * ih;
    Y.inv = py => hi - (py - top) / ih * (hi - lo);
    const yfmt = p.yfmt || fmt;
    const row = h("div", { class: "xc-pane" + (k ? " sub" : "") });
    const s = svg("svg", { width: plotW, height: H, viewBox: `0 0 ${plotW} ${H}`, class: "xc-plot" });
    const axs = svg("svg", { width: AX, height: H, viewBox: `0 0 ${AX} ${H}`, class: "xc-ax" });
    row.append(s, h("div", { class: "xc-axis", style: { width: `${AX}px` } }, axs));
    scroller.appendChild(row);
    niceTicks(lo, hi, p.ticks || (H >= 200 ? 6 : 3)).forEach(v => {
      svg("line", { x1: 0, x2: plotW, y1: Y(v), y2: Y(v), class: "xc-grid" }, s);
      svg("text", { x: 7, y: Y(v) + 3.5, class: "xc-yt" }, axs).textContent = yfmt(v);
    });
    if (cfg.axisLine) svg("line", { x1: 0.5, x2: 0.5, y1: 0, y2: last ? bottom : H, class: "xc-axline" }, axs);
    for (let i = n - 1; i >= 0; i -= step) svg("line", { x1: X(i), x2: X(i), y1: top, y2: bottom, class: "xc-grid" }, s);
    if (cfg.future) {
      svg("rect", { x: X(n) - sw / 2, y: top, width: sw * cfg.future, height: ih, class: "xc-future" }, s);
      if (k === 0) svg("text", { x: plotW - 6, y: top + 12, class: "xc-yt fut", "text-anchor": "end" }, s).textContent = `next ${cfg.future} · projection`;
    }
    const band = svg("rect", { class: "xc-band", y: top, height: ih, width: Math.max(sw, 3), visibility: "hidden" }, s);
    if (lo < 0 && hi > 0) svg("line", { x1: 0, x2: plotW, y1: Y(0), y2: Y(0), class: "xc-zero" }, s);
    if (p.ref && isNum(p.ref.value)) {
      svg("line", { x1: 0, x2: plotW, y1: Y(p.ref.value), y2: Y(p.ref.value), class: "xc-ref" }, s);
      svg("text", { x: 6, y: Y(p.ref.value) - 4, class: "xc-yt" }, s).textContent = p.ref.name;
    }
    for (const sr of p.series) draw(s, sr, Y, top, bottom);
    if (k === 0) for (const m of cfg.marks || []) {
      if (!(m.i >= 0 && m.i < n)) continue;
      const x = X(m.i);
      if (m.cls) {
        const xb = x - sw / 2;
        svg("line", { x1: xb, x2: xb, y1: top, y2: bottom, class: `xc-mark-c xc-mark-h ${m.cls}` }, s);
        svg("line", { x1: xb, x2: xb, y1: top, y2: bottom, class: `xc-mark-c ${m.cls}` }, s);
        const tag = svg("path", { d: `M${xb} ${top + 1}L${xb + 6} ${top + 4}L${xb} ${top + 7}Z`, class: `xc-mark-c xc-mark-f ${m.cls}` }, s);
        svg("title", {}, tag).textContent = m.title || "";
        continue;
      }
      svg("line", { x1: x, x2: x, y1: top, y2: bottom, class: "xc-mark-l" }, s);
      const tri = svg("path", { d: `M${x - 5} ${bottom - 1}L${x + 5} ${bottom - 1}L${x} ${bottom - 9}Z`, class: "xc-mark" + (m.placed ? " placed" : "") }, s);
      svg("title", {}, tri).textContent = m.title || "our robot's trade";
    }
    if (last && cfg.xlab) {
      let edge = Infinity;
      for (let i = n - 1; i >= 0; i -= step) {
        const [a, b] = cfg.xlab(i), w = 6.3 * Math.max(a.length, (b || "").length);
        const at = X(i) + w / 2 > plotW - 2 ? ["end", plotW - 2, plotW - 2 - w] : X(i) - w / 2 < 2 ? ["start", 2, 2] : ["middle", X(i), X(i) - w / 2];
        if (at[2] + w > edge - 10) continue;
        edge = at[2];
        const ta = svg("text", { x: at[1], y: H - 20, class: "xc-xt", "text-anchor": at[0] }, s);
        ta.textContent = a;
        const tb = b ? svg("text", { x: at[1], y: H - 7, class: "xc-xt dim", "text-anchor": at[0] }, s) : null;
        if (tb) tb.textContent = b;
        xts.push({ els: [ta, tb].filter(Boolean), x0: at[2], x1: at[2] + w });
      }
    }
    const vl = svg("line", { class: "xc-x", y1: top, y2: bottom, visibility: "hidden" }, s);
    const hl = svg("line", { class: "xc-x", x1: 0, x2: plotW, visibility: "hidden" }, s);
    const bub = svg("g", { visibility: "hidden" }, axs);
    svg("rect", { class: "xc-bub", x: 2, y: -8, width: AX - 4, height: 16, rx: 3 }, bub);
    const bt = svg("text", { class: "xc-bubt", x: 6, y: 4 }, bub);
    return { row, s, Y, top, bottom, band, vl, hl, bub, bt, yfmt };
  }

  let cur = -1, sticky = false, kind = "mouse";
  const slotAt = clientX => Math.max(0, Math.min(N - 1, Math.floor((clientX - panes[0].s.getBoundingClientRect().left - 5) / sw)));
  const paneAt = target => panes.findIndex(P => P.row.contains(target));
  let shown = -1;
  function show(i, ev, pk) {
    const fresh = i !== shown;
    cur = shown = i;
    panes.forEach((P, k) => {
      const x = X(i);
      P.band.setAttribute("x", x - Math.max(sw, 3) / 2); P.band.setAttribute("visibility", "visible");
      P.vl.setAttribute("x1", x); P.vl.setAttribute("x2", x); P.vl.setAttribute("visibility", "visible");
      let on = false;
      if (ev && k === pk) {
        const py = ev.clientY - P.s.getBoundingClientRect().top;
        if (py >= P.top && py <= P.bottom) {
          on = true;
          P.hl.setAttribute("y1", py); P.hl.setAttribute("y2", py);
          P.bub.setAttribute("transform", `translate(0 ${py})`);
          P.bt.textContent = P.yfmt(P.Y.inv(py));
        }
      }
      P.hl.setAttribute("visibility", on ? "visible" : "hidden");
      P.bub.setAttribute("visibility", on ? "visible" : "hidden");
    });
    if (fresh) {
      const content = i < n ? (cfg.tip && cfg.tip(i)) : (cfg.tipFuture && cfg.tipFuture(i - n));
      if (content) tip.replaceChildren(content);
      tip.hidden = !content;
    }
    if (tip.hidden) return;
    const rr = root.getBoundingClientRect(), xIn = panes[0].s.getBoundingClientRect().left + X(i) - rr.left;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let left = xIn + 16;
    if (left + tw > rr.width - 4) left = xIn - tw - 16;
    const top = ev ? ev.clientY - rr.top - th / 2 : 8;
    tip.style.left = `${Math.max(4, Math.min(left, rr.width - tw - 4))}px`;
    tip.style.top = `${Math.max(4, Math.min(top, rr.height - th - 4))}px`;
  }
  function hide() {
    cur = shown = -1; sticky = false;
    panes.forEach(P => [P.band, P.vl, P.hl, P.bub].forEach(e => e.setAttribute("visibility", "hidden")));
    tip.hidden = true;
    document.removeEventListener("pointerdown", outside, true);
  }
  function outside(e) { if (!root.contains(e.target)) hide(); }
  scroller.addEventListener("pointerdown", e => { kind = e.pointerType || "mouse"; });
  scroller.addEventListener("pointermove", e => { if (e.pointerType === "mouse" && !sticky) show(slotAt(e.clientX), e, paneAt(e.target)); });
  scroller.addEventListener("pointerleave", e => { if (e.pointerType === "mouse" && !sticky) hide(); });
  scroller.addEventListener("click", e => {
    const i = slotAt(e.clientX);
    if (kind === "mouse" && !TOUCH) { if (i < n && cfg.onPick) cfg.onPick(i); return; }
    if (sticky && cur === i) { if (i < n && cfg.onPick) cfg.onPick(i); return; }
    sticky = true;
    document.addEventListener("pointerdown", outside, true);
    show(i, e, paneAt(e.target));
  });
  scroller.addEventListener("keydown", e => {
    kind = "keyboard";
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const i = cur < 0 ? n - 1 : Math.max(0, Math.min(n - 1, cur + (e.key === "ArrowRight" ? 1 : -1)));
      sticky = true;
      show(i);
      const x = X(i);
      if (x < scroller.scrollLeft + 20 || x > scroller.scrollLeft + scroller.clientWidth - AX - 20) scroller.scrollLeft = x - scroller.clientWidth / 2;
    } else if (e.key === "Enter" && cur >= 0 && cur < n && cfg.onPick) cfg.onPick(cur);
    else if (e.key === "Escape") hide();
  });
  scroller.addEventListener("blur", () => { if (kind === "keyboard") hide(); });
  const toEnd = () => { scroller.scrollLeft = scroller.scrollWidth; };
  toEnd();
  requestAnimationFrame(toEnd);
  if (cfg.onView) {
    const view = () => {
      if (!root.isConnected) return;
      const sl = scroller.scrollLeft, visR = sl + scroller.clientWidth - AX;
      const scrolls = scroller.scrollWidth > scroller.clientWidth + 1;
      for (const t of xts) {
        const cut = scrolls && (t.x0 < sl - 1 || t.x1 > visR + 1);
        for (const e of t.els) e.setAttribute("visibility", cut ? "hidden" : "visible");
      }
      const i0 = Math.max(0, Math.min(n - 1, Math.ceil((sl - 5) / sw - 0.5)));
      const i1 = Math.max(i0, Math.min(n - 1, Math.floor((visR - 5) / sw - 0.5)));
      cfg.onView({ i0, i1, n, scrolls, atStart: !scrolls || i0 <= 0, atEnd: !scrolls || i1 >= n - 1 });
    };
    scroller.addEventListener("scroll", view, { passive: true });
    requestAnimationFrame(() => requestAnimationFrame(view));
  }
  if (typeof ResizeObserver === "function") {
    const obs = new ResizeObserver(debounce(() => {
      if (!root.isConnected) return obs.disconnect();
      if (root.clientWidth > 0 && Math.abs(root.clientWidth - boxW) > 2) chart(root, cfg);
    }, 120));
    obs.observe(root);
    root._xc = obs;
  }
  return { show, hide, X, n };
}

export const MODES = [["price", "Price"], ["cost", "Entry cost"], ["margin", "Margin"], ["turnover", "Turnover"],
  ["oi", "Open interest"], ["breadth", "Breadth"], ["demand", "Demand"], ["pnl", "Desk P&L"], ["rates", "Rates"]];

function modeSeries(mode, rows, C) {
  const pc = r => isNum(r.price_close) ? r.price_close : null;
  switch (mode) {
    case "price": return { kind: "candle", label: "Market price — resale price of all listings, open → close through the session",
      ohlc: rows.map(r => isNum(r.price_open) ? { o: r.price_open, h: r.price_high, l: r.price_low, c: r.price_close } : null),
      y: rows.map(pc), lines: [] };
    case "cost": return { kind: "candle", label: "Entry cost — landed unit cost of the session's executions",
      ohlc: rows.map(r => isNum(r.open) ? { o: r.open, h: r.high, l: r.low, c: r.close } : null), y: rows.map(r => isNum(r.close) ? r.close : null),
      lines: [{ name: "lowest listed cost", y: rows.map(r => isNum(r.cost_floor) ? r.cost_floor : null), color: C.muted, dash: "4 3" },
        { name: "VWAP of executions", y: rows.map(r => isNum(r.vwap) ? r.vwap : null), color: C.violet }] };
    case "margin": return { kind: "candle", label: "Margin — resale price minus the landed cost of executions",
      ohlc: rows.map(r => isNum(r.open) && isNum(pc(r)) ? { o: pc(r) - r.open, h: pc(r) - r.low, l: pc(r) - r.high, c: pc(r) - r.close } : null),
      y: rows.map(r => isNum(r.close) && isNum(pc(r)) ? pc(r) - r.close : null), zero: true,
      lines: [{ name: "best listed margin", y: rows.map(r => isNum(r.cost_floor) && isNum(pc(r)) ? pc(r) - r.cost_floor : null), color: C.muted, dash: "4 3" }] };
    case "turnover": return { kind: "bar", name: "turnover: value bought at close", label: "Turnover — value bought at close (units × landed cost)", money: true, zero: true, floor0: true,
      y: rows.map(r => isNum(r.notional) ? r.notional : null),
      lines: [{ name: "revenue — value sold in the session", y: rows.map(r => isNum(r.revenue) ? r.revenue : null), color: C.gold, width: 1.5 }] };
    case "oi": return { kind: "line", name: "open interest", label: "Open interest — value at resale price of the units held by open positions", money: true, zero: true, floor0: true,
      y: rows.map(r => isNum(r.inventory_value) ? r.inventory_value : null), color: C.blue, area: true };
    case "breadth": return { kind: "bar", name: "net families up (green) or down (red)", label: "Breadth — families closing above the previous session minus those closing below", int: true, zero: true,
      y: rows.map(r => isNum(r.advancers) && isNum(r.decliners) ? r.advancers - r.decliners : null) };
    case "demand": return { kind: "line", name: "demand index", label: "Demand index — units sold ÷ quoted velocity of the deals that had stock", zero: true, floor0: true,
      y: rows.map(r => isNum(r.demand_index) ? r.demand_index : null), color: C.cyan, ref: { value: 1, name: "sold exactly the quoted velocity" } };
    case "pnl": return { kind: "bar", name: "desk P&L: gain / loss", label: "Desk P&L — realised per session, settled sessions only", money: true, zero: true,
      y: rows.map(r => isNum(r.desk_pnl) ? r.desk_pnl : null),
      lines: [{ name: "account holders' P&L", y: rows.map(r => isNum(r.holder_pnl) ? r.holder_pnl : null), color: C.gold }] };
    default: return { kind: "line", name: "profitable share of executed deals", label: "Rates — share of executed deals that ended in profit (settled sessions)", pct: true, zero: true, floor0: true,
      y: rows.map(r => isNum(r.profitable_rate) ? r.profitable_rate : null), color: C.up,
      lines: [{ name: "share of the menu executed", y: rows.map(r => isNum(r.exec_rate) ? r.exec_rate : null), color: C.gold },
        { name: "downside events (share of executed)", y: rows.map(r => isNum(r.downside_rate) ? r.downside_rate : null), color: C.down }] };
  }
}

const kv = (label, value, cls) => [h("span", null, label), h("b", { class: cls || null }, value)];

function describe(mode, rows, i) {
  const r = rows[i], lp = isNum(r.price_close) ? r.price_close : null;
  let prev = null;
  for (let j = i - 1; j >= 0; j--) if (isNum(rows[j].price_close)) { prev = rows[j].price_close; break; }
  const chg = isNum(lp) && isNum(prev) && prev ? lp - prev : null;
  const ohlc = (o, hi, lo, c) => [...kv("Open", fmt(o)), ...kv("High", fmt(hi)), ...kv("Low", fmt(lo)), ...kv("Close", fmt(c))];
  const ex = isNum(r.open);
  switch (mode) {
    case "price": return isNum(r.price_open) ? [...ohlc(r.price_open, r.price_high, r.price_low, r.price_close),
      ...kv("Change", isNum(chg) ? `${sgn(chg)} (${sgn(100 * chg / prev, 2)}%)` : "—", isNum(chg) ? (chg >= 0 ? "pos" : "neg") : ""),
      ...kv("Turnover", usd(r.notional, 0))] : kv("Price", "not recorded");
    case "cost": return [...(ex ? ohlc(r.open, r.high, r.low, r.close) : kv("Executions", "none")), ...kv("VWAP", fmt(r.vwap)),
      ...kv("Lowest listed", fmt(r.cost_floor)), ...kv("Deals listed", int(r.menu_n)), ...kv("Executed", int(r.exec_n))];
    case "margin": return [...(ex && isNum(lp) ? ohlc(lp - r.open, lp - r.low, lp - r.high, lp - r.close) : kv("Executions", "none")),
      ...kv("Resale price", fmt(lp)), ...kv("Best listed", fmt(isNum(r.cost_floor) && isNum(lp) ? lp - r.cost_floor : null))];
    case "turnover": return [...kv("Bought", `${usd(r.notional, 0)} · ${int(r.units)} u`), ...kv("Sold", `${usd(r.revenue, 0)} · ${int(r.sold)} u`),
      ...kv("Deals executed", int(r.exec_n)), ...kv("Price", fmt(lp))];
    case "oi": return [...kv("Open interest", usd(r.inventory_value, 0)), ...kv("Units on hand", int(r.inventory)),
      ...kv("Open positions", int(r.active)), ...kv("Listed supply", `${int(r.supply_units)} u · ${usd(r.supply_value, 0)}`)];
    case "breadth": return [...kv("Families up", int(r.advancers), "pos"), ...kv("Families down", int(r.decliners), "neg"),
      ...kv("Net", isNum(r.advancers) && isNum(r.decliners) ? sgn(r.advancers - r.decliners, 0) : "—"), ...kv("Price", fmt(lp))];
    case "demand": return [...kv("Demand index", fmt(r.demand_index)), ...kv("Sold", `${int(r.sold)} vs ${fmt(r.quoted, 1)} quoted`),
      ...kv("Deals with stock", `${int(r.active)} (${int(r.inventory)} u)`), ...kv("Sell-through", pct(r.sell_through))];
    case "pnl": return [...kv("Desk P&L", isNum(r.desk_pnl) ? usd(r.desk_pnl) : "settling", isNum(r.desk_pnl) ? (r.desk_pnl >= 0 ? "pos" : "neg") : ""),
      ...kv("Holders' P&L", isNum(r.holder_pnl) ? usd(r.holder_pnl) : "—"), ...kv("Profitable", pct(r.profitable_rate)), ...kv("Downside", pct(r.downside_rate))];
    default: return [...kv("Profitable", pct(r.profitable_rate)), ...kv("Executed", `${pct(r.exec_rate)} of ${int(r.menu_n)}`),
      ...kv("Downside", pct(r.downside_rate))];
  }
}

export function terminalChart(root, D, o) {
  const C = palette();
  const rows = D.rows || [], n = rows.length, Hz = (D.status && D.status.settlement_horizon_ticks) || 8, interval = D.interval_seconds || 900;
  const S = modeSeries(o.mode, rows, C);
  const yfmt = v => S.pct ? pct(v) : S.money || S.int ? int(v) : fmt(v);
  const fitOn = o.trend && S.kind !== "bar" && o.mode !== "rates";
  let fit = null, fi = [], proj = [];
  if (fitOn) {
    const pts = [];
    for (let i = Math.max(0, n - 40); i < n; i++) if (isNum(S.y[i])) pts.push([i, S.y[i]]);
    if (pts.length >= 3) {
      fit = linfit(pts); fi = pts.map(p => p[0]);
      for (let j = 0; j < Hz; j++) { const v = fit.a + fit.b * (n + j); proj.push(S.floor0 ? Math.max(0, v) : v); }
    }
  }
  const nf = fit ? Hz : 0, N = n + nf;
  const pad = ys => ys.concat(new Array(nf).fill(null));
  const main = { h: o.mainH || 320, yfmt, zero: S.zero, floor0: S.floor0, ref: S.ref, series: [] };
  (S.lines || []).forEach(L => main.series.push({ type: "line", y: pad(L.y), color: L.color, width: L.width || 1.2, dash: L.dash }));
  if (S.kind === "candle") main.series.push({ type: "candle", ohlc: S.ohlc.concat(new Array(nf).fill(null)) });
  else if (S.kind === "bar") main.series.push({ type: "bar", y: pad(S.y), colorOf: (i, v) => v >= 0 ? C.up : C.down });
  else main.series.push({ type: "line", y: pad(S.y), color: S.color, width: 1.7, dots: true, area: S.area });
  const maY = o.ma && S.kind !== "bar" ? ma(S.y, 20) : null;
  if (maY) main.series.push({ type: "line", y: pad(maY), color: C.gold, width: 1.2, opacity: 0.9 });
  if (fit) {
    const fy = new Array(N).fill(null), py = new Array(N).fill(null), i0 = fi[0], i1 = fi[fi.length - 1];
    for (let i = i0; i <= i1; i++) fy[i] = fit.a + fit.b * i;
    py[i1] = fy[i1];
    proj.forEach((v, j) => { py[n + j] = v; });
    main.series.push({ type: "line", y: fy, color: C.gold, width: 2.4 }, { type: "line", y: py, color: C.gold, width: 2, dash: "6 4", connect: true, dots: true, dotR: 2.4 });
  }
  const dir = i => {
    if (S.kind === "candle") { const c = S.ohlc[i]; return !c ? 0 : c.c >= c.o ? 1 : -1; }
    const v = S.y[i]; let j = i - 1;
    while (j >= 0 && !isNum(S.y[j])) j--;
    return !isNum(v) || j < 0 ? 0 : v >= S.y[j] ? 1 : -1;
  };
  const vol = { h: o.volH || 110, yfmt: int, zero: true, floor0: true, ticks: 2, series: [
    { type: "bar", y: pad(rows.map(r => r.units || null)), opacity: 0.55, colorOf: i => dir(i) > 0 ? C.up : dir(i) < 0 ? C.down : C.muted },
    { type: "line", y: pad(rows.map(r => isNum(r.sold) ? r.sold : null)), color: C.gold, width: 1.2 }] };
  const ours = o.ours || new Map(), marks = [];
  rows.forEach((r, i) => { const e = ours.get(r.tick); if (e) marks.push({ i, placed: e.placed, title: o.ourText ? o.ourText(e) : "" }); });
  chart(root, {
    n, future: nf, panes: [main, vol], marks, label: S.label,
    xlab: i => [`#${rows[i].tick}`, tlabel(rows[i].closes_at, interval)],
    onPick: o.onPick ? i => o.onPick(rows[i].tick) : null,
    tip: i => {
      const r = rows[i], e = ours.get(r.tick);
      const state = !r.recorded ? ["not loaded yet", "warn"] : r.settled ? ["settled", "ok"] : ["settling", "info"];
      return h("div", null,
        h("div", { class: "xc-th" }, h("b", null, `#${r.tick}`), h("span", null, `${tlabel(r.closes_at, interval)} UTC`), h("i", { class: `xc-pill ${state[1]}` }, state[0])),
        h("div", { class: "xc-kv" }, describe(o.mode, rows, i), kv("Volume", `${int(r.units)} bought · ${int(r.sold)} sold`)),
        e ? h("div", { class: "xc-our" }, "▲ ", o.ourText ? o.ourText(e) : "our robot traded here") : null,
        o.onPick ? h("div", { class: "xc-hint" }, TOUCH ? "Tap again to open this session" : "Click to open this session") : null);
    },
    tipFuture: j => h("div", null, h("div", { class: "xc-th" }, h("b", null, `#${rows[n - 1].tick + 1 + j}`), h("span", null, "not a session yet")),
      h("div", { class: "xc-kv" }, kv("Projection", yfmt(proj[j]))), h("div", { class: "xc-hint" }, "The trend line extended — arithmetic, not P34")),
  });
  const swatch = (color, label, cls) => h("span", null, h("i", { class: cls || null, style: { background: color } }), label);
  const legend = [S.kind === "candle" ? h("span", null, h("i", { class: "cdl" }), "candles: up / down session")
    : swatch(S.color || C.up, S.name, S.kind === "bar" ? "cdl" : "thin"),
    ...(S.lines || []).map(L => swatch(L.color, L.name, L.dash ? "dash" : "thin")),
    maY ? swatch(C.gold, "MA 20", "thin") : null, fit ? swatch(C.gold, "trend fit → projection", "dash") : null,
    swatch(C.muted, "volume: units bought at close"), swatch(C.gold, "units sold in the session", "thin"),
    marks.length ? h("span", null, h("i", { class: "tri" }), "our robot's trades") : null].filter(Boolean);
  let note = null;
  if (fit) note = h("span", null, h("b", null, "Trend fit"), ` over the last ${fi.length} sessions — a least-squares line through the points on screen: slope ${sgn(fit.b)} per session, R² ${fit.r2.toFixed(2)}. Extended, it gives ${yfmt(proj[0])} next session and ${yfmt(proj[nf - 1])} in ${nf}. Nothing but these points enters it; it is not a P34 prediction.`);
  else if (o.trend) note = h("span", null, S.kind === "bar" || o.mode === "rates" ? "Realised figures of settled sessions — no projection is drawn for them." : "Fewer than 3 points in the window — no fit.");
  return { label: S.label, legend, note };
}

export function renderBook(root, B, { height = 170, rows = 10 } = {}) {
  const C = palette();
  root.innerHTML = "";
  root.classList.add("ob");
  const bids = B.bids || [], asks = B.asks || [];
  if (!bids.length || !asks.length || !isNum(B.mid)) {
    root.appendChild(h("p", { class: "muted small" }, "Not enough tape to reconstruct a book yet."));
    return;
  }
  const W = Math.max(240, root.clientWidth || 320), H = height, pad = { l: 6, r: 44, t: 14, b: 22 };
  const tick = B.tick_size || 0.01;
  const xmin = bids[bids.length - 1].price - tick, xmax = asks[asks.length - 1].price + tick;
  const X = p => pad.l + (p - xmin) / (xmax - xmin) * (W - pad.l - pad.r);
  const ymax = Math.max(bids[bids.length - 1].cum, asks[asks.length - 1].cum, 1);
  const Y = v => pad.t + (1 - v / ymax) * (H - pad.t - pad.b);
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", height: H, role: "img", "aria-label": "Depth chart: cumulative bids and asks around the mid price" });
  root.appendChild(s);
  niceTicks(0, ymax, 3).forEach(v => {
    svg("line", { x1: pad.l, x2: W - pad.r, y1: Y(v), y2: Y(v), class: "xc-grid" }, s);
    svg("text", { x: W - pad.r + 5, y: Y(v) + 4 }, s).textContent = int(v);
  });
  const side = (levels, dir, color) => {
    let d = `M${X(levels[0].price + dir * tick / 2)} ${Y(0)}`;
    levels.forEach((l, i) => {
      const edge = l.price + dir * tick / 2, far = l.price - dir * tick / 2;
      d += `L${X(edge)} ${Y(l.cum)}L${X(far)} ${Y(l.cum)}`;
      if (i === levels.length - 1) d += `L${X(far)} ${Y(0)}`;
    });
    svg("path", { d: d + "Z", fill: color, opacity: .2 }, s);
    svg("path", { d, fill: "none", stroke: color, "stroke-width": 1.5 }, s);
  };
  side(bids, 1, C.up); side(asks, -1, C.down);
  svg("line", { x1: X(B.mid), x2: X(B.mid), y1: pad.t, y2: H - pad.b, stroke: C.muted, "stroke-dasharray": "3 3" }, s);
  svg("text", { x: X(B.mid) + 4, y: pad.t + 10 }, s).textContent = "mid " + num(B.mid);
  niceTicks(xmin, xmax, 5).forEach(p => {
    if (p < xmin || p > xmax) return;
    const at = X(p) < 22 ? "start" : X(p) > W - pad.r - 22 ? "end" : "middle";
    svg("text", { x: X(p), y: H - 6, "text-anchor": at }, s).textContent = num(p);
  });
  root.appendChild(h("div", { class: "legend" },
    h("span", null, h("i", { style: { background: C.up } }), "bids (cumulative)"),
    h("span", null, h("i", { style: { background: C.down } }), "asks (cumulative)")));
  const n = Math.min(rows, bids.length, asks.length);
  const big = Math.max(1, ...bids.slice(0, n).map(l => l.size), ...asks.slice(0, n).map(l => l.size));
  const t = h("table", { class: "ladder" }, h("tr", null, ["Bid size", "Bid", "Ask", "Ask size"].map(x => h("th", null, x))));
  const depth = (cls, size) => {
    const td = h("td", { class: cls }, int(size));
    td.style.setProperty("--w", `${(100 * size / big).toFixed(0)}%`);
    return td;
  };
  for (let i = 0; i < n; i++) {
    t.appendChild(h("tr", null, depth("pos sz bid", bids[i].size), h("td", null, num(bids[i].price)), h("td", null, num(asks[i].price)),
      depth("neg sz ask", asks[i].size)));
  }
  root.appendChild(t);
  const imb = isNum(B.imbalance) ? B.imbalance : 0;
  root.appendChild(h("div", { class: "imb", title: "Order-flow imbalance of the window (tick-rule signed volume): green is buying pressure, red selling" },
    h("i", { style: { width: `${(50 * (1 + imb)).toFixed(1)}%` } })));
  root.appendChild(h("div", { class: "small muted" },
    `spread ${num(B.spread)} (${METHOD[B.spread_method] || B.spread_method}) · imbalance ${(imb >= 0 ? "+" : "") + (100 * imb).toFixed(0)}% · depth ${int(B.depth && B.depth.bid)} / ${int(B.depth && B.depth.ask)} units`
    + (isNum(B.price_impact) ? ` · impact ${B.price_impact.toExponential(1)} per unit` : "") + ` · ${B.sessions_priced || B.window} sessions of tape`));
  root.appendChild(h("details", { class: "obhow" }, h("summary", { tip: "How this book is rebuilt from the session tape, and what it cannot tell" }, "How it is reconstructed"),
    h("p", { class: "tiny muted" },
      `This market has no limit order book. Spread from the serial covariance of session closes (Roll), else from high–low ranges (Corwin–Schultz); depth sized to units sold per holding period (bids) and inventory on hand (asks) on a hump-shaped profile; sides tilted by tick-rule order flow. Biased by construction; listed range this session ${num(B.listed_low)}–${num(B.listed_high)}.`)));
}

export function renderTape(root, rows, { ours = new Set(), limit = 60, pnl = false, margin = false, capital = false } = {}) {
  root.replaceChildren();
  if (!rows || !rows.length) { root.appendChild(h("p", { class: "muted small" }, "No executions recorded for this session yet.")); return; }
  const th = (label, title) => h("th", { class: "num", title }, label);
  const t = h("table", { class: "t tape" }, h("tr", null, h("th", null, "Deal"), th("Qty", "Units bought"), th("Cost", "Landed cost per unit"),
    margin ? th("Margin", "Resale price minus landed cost, per unit") : null, capital ? th("Capital", "Units × landed cost") : null,
    pnl ? th("P&L", "Realised after settlement (≈ so far, while it settles)") : null, h("th", null, "Side")));
  for (const r of rows.slice(0, limit)) {
    const mine = ours.has(r.key);
    const v = isNum(r.pnl) ? r.pnl : r.pnl_so_far;
    t.appendChild(h("tr", { class: mine ? "ours" : null },
      h("td", null, h("div", { class: "fam" }, r.family, mine ? h("span", { class: "oursb", title: "Our robot proposed or placed this deal" }, "ours") : null),
        h("div", { class: "mono tiny muted" }, r.key)),
      h("td", { class: "num" }, int(r.qty)), h("td", { class: "num mono" }, fmt(r.unit_cost, 2)),
      margin ? h("td", { class: "num mono " + (isNum(r.margin) ? (r.margin >= 0 ? "pos" : "neg") : "muted") }, isNum(r.margin) ? sgn(r.margin, 2) : "—") : null,
      capital ? h("td", { class: "num" }, usd(r.capital, 0)) : null,
      pnl ? h("td", { class: "num " + (isNum(v) ? (v >= 0 ? "pos" : "neg") : "muted"), title: isNum(r.pnl) ? "realised after settlement" : "so far — still settling" },
        isNum(v) ? (isNum(r.pnl) ? "" : "≈ ") + sgn(v, 2) : "—") : null,
      h("td", null, h("span", { class: "side " + r.actor }, r.actor))));
  }
  root.appendChild(t);
}
