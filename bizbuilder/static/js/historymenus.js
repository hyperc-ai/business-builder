import { h, svg, api, busy, guard, modal, PAGE, stale, isNum, num, int, safeUrl, debounce, lifecycle, failed } from "./core.js";
import { openItemInvestigation } from "./item-investigations.js";
import { lineChip, lineItemsTable, lineSalesTable } from "./lineitems.js";
import { sheet } from "./sheet.js";
import { banner, chip, hatchClass } from "./unsettled.js";

const CSS_V = "2";

const STATE = new Map();
const PREPARE_POLL_MS = 5000;
const HIST_SCALE = new Map();
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
const money = (v, u) => isNum(v) ? `${v < 0 ? "−" : ""}${(u && u.prefix) || ""}${Math.abs(v).toLocaleString("en-US",
  Math.abs(v) >= 1000 ? { maximumFractionDigits: 0 } : { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${(u && u.suffix) || ""}` : null;
const qty = v => isNum(v) ? (Number.isInteger(v) ? int(v) : num(v)) : "";
const range = (P, off, lim, n) => P.replace("{a}", int(off + 1)).replace("{b}", int(Math.min(off + lim, n))).replace("{n}", int(n));

function syncUrl(bid, st) {
  const q = [st.menu ? `hmenu=${encodeURIComponent(st.menu)}` : "",
    st.menu && st.T != null ? `hT=${encodeURIComponent(String(st.T))}` : "",
    st.view === "next" && !st.fit && !st.rid ? "view=next" : ""].filter(Boolean).join("&");
  const hash = `#/b/${bid}/history_menus${q ? `?${q}` : ""}`;
  if (location.hash !== hash) window.history.replaceState(null, "", hash);
}
const bannerBlock = (U, words) => (words ? { ...(U || {}), words: { ...((U && U.words) || {}), banner: words } } : U);

const inScroller = t => { const w = t && t.closest ? t.closest(".tablewrap") : null; return !!w && w.scrollWidth > w.clientWidth + 1; };

function miniBar(parts, P, tip, hatch = "") {
  if (!parts) return null;
  const total = P.reduce((t, p) => t + (parts[p.id] || 0), 0);
  if (!total) return null;
  return h("div", { class: "mv-mini" + (hatch ? ` ${hatch}` : ""), title: tip || null, "aria-hidden": "true" },
    P.filter(p => parts[p.id]).map(p => h("i", { class: hatch || null, style: { width: `${(100 * parts[p.id] / total).toFixed(2)}%`, background: `var(${p.var})` } })));
}

function histogramBounds(lo, hi) {
  const label = (v, digits) => {
    if (v === 0) return "0";
    const value = +v.toPrecision(digits), a = Math.abs(value);
    return a >= 1e6 || a < .001 ? value.toExponential().replace("e+", "e")
      : value.toLocaleString("en-US", { maximumSignificantDigits: digits });
  };
  let digits = 3, labels = [label(lo, digits), label(hi, digits)];
  while (lo !== hi && labels[0] === labels[1] && digits < 17) labels = [label(lo, ++digits), label(hi, digits)];
  return labels;
}

function columnHistogram(d, scaleKey, asSent = null) {
  if (!d) return null;
  const W = 88, H = 46, left = 3, top = 2, width = W - 6, height = 30;
  const bins = d.bins || [], count = b => b.profitable + b.negative + b.zero + b.missing;
  const occupied = bins.map(count).filter(n => n > 0), max = Math.max(1, ...occupied);
  const small = occupied.filter(n => height * n / max < 2).length;
  const autoLog = occupied.length > 0 && small / occupied.length >= .7;
  let log = HIST_SCALE.has(scaleKey) ? HIST_SCALE.get(scaleKey) : autoLog;
  const plotSlot = h("div", { class: "mv-hplot" });
  const limits = h("div", { class: "mv-hlimits" });
  if (d.n > 0 && isNum(d.lo) && isNum(d.hi)) {
    const labels = histogramBounds(d.lo, d.hi);
    limits.append(h("span", { class: "mv-hmin" + (d.zero !== null && d.zero !== undefined && d.lo === 0 ? " mv-hzero-label" : ""), "data-value": d.lo,
      title: `Displayed minimum: ${String(d.lo)}; full-data minimum: ${String(d.full_lo ?? d.lo)}` }, labels[0]),
    h("span", { class: "mv-hmax" + (d.zero !== null && d.zero !== undefined && d.hi === 0 ? " mv-hzero-label" : ""), "data-value": d.hi,
      title: `Displayed maximum: ${String(d.hi)}; full-data maximum: ${String(d.full_hi ?? d.hi)}` }, labels[1]));
  }
  const scaleTip = (`Logarithmic Y axis for ${d.label || "this histogram"}. `
    + "Positive total bin counts use log height from a 0.1-count display baseline; empty bins stay empty. "
    + "Colours retain their proportions within each bar. "
    + `Automatic when at least 70% of occupied bars are under 2px on the linear scale (${small} of ${occupied.length} here). `
    + "Uncheck for linear Y height.");
  const check = h("input", { type: "checkbox", class: "mv-hlog", checked: log || null,
    disabled: occupied.length ? null : true, "aria-label": `Logarithmic Y axis for ${d.label || "histogram"}`,
    title: scaleTip, onchange: () => { log = check.checked; HIST_SCALE.set(scaleKey, log); draw(); } });
  const el = h("div", { class: "mv-hist-widget", "data-auto-log": autoLog ? "true" : "false",
    "data-small-bars": small, "data-occupied": occupied.length, "data-as-sent": asSent ? "1" : null }, plotSlot, limits,
    h("label", { class: "mv-hlog-control", title: scaleTip }, check, "log"));
  function draw() {
    el.dataset.scale = log ? "log" : "linear";
    plotSlot.replaceChildren(histogramSvg(d, { W, H, left, top, width, height, bins, count, max, log, asSent }));
  }
  draw();
  return el;
}

function histogramSvg(d, { W, H, left, top, width, height, bins, count, max, log, asSent = null }) {
  const s = svg("svg", { class: "mv-histogram", viewBox: `0 0 ${W} ${H}`, width: 56, height: H,
    preserveAspectRatio: "none", role: "img", "aria-label": d.tip, "data-count": d.n,
    "data-bins": bins.length, "data-occupied": bins.filter(b => count(b) > 0).length,
    "data-scale": log ? "log" : "linear" });
  const scaleTip = log ? " Logarithmic total bar heights, with colour shares proportional to the original counts."
    : " Linear total bar heights.";
  const lead = asSent ? `${asSent}: ` : "";
  s.setAttribute("aria-label", lead + (d.tip || d.label || "Histogram") + scaleTip);
  svg("title", {}, s).textContent = lead + (d.tip || "") + scaleTip;
  const parts = asSent
    ? [["missing", "var(--ink3)", .3], ["zero", "var(--ink3)", .5], ["negative", "var(--ink3)", .75], ["profitable", "var(--ink2)", .9]]
    : [["missing", "var(--ink3)"], ["zero", "var(--blue)"], ["negative", "var(--red, #e47b79)"], ["profitable", "var(--green)"]];
  for (let i = 0; i < bins.length; i++) {
    const b = bins[i], bw = width / bins.length, n = count(b), inset = Math.min(.5, bw / 8);
    const x = left + i * bw + inset, w = Math.max(.5, bw - 2 * inset);
    let y = top + height;
    const totalHeight = n > 0 ? height * (log ? Math.log(10 * n) / Math.log(10 * max) : n / max) : 0;
    const g = svg("g", { class: "mv-hbin", "data-count": n, "data-height": totalHeight }, s);
    const tiny = n > 0 && totalHeight < .8;
    svg("title", {}, g).textContent = `${lead}${String(b.lo)} to ${String(b.hi)}: ${int(b.profitable)} profitable, ${int(b.negative)} negative, ${int(b.zero)} zero, ${int(b.missing)} without a finite outcome`
      + (b.below ? `; includes ${int(b.below)} below this range` : "")
      + (b.above ? `; includes ${int(b.above)} above this range` : "")
      + scaleTip + (tiny ? "; thin baseline mark denotes a nonempty bin below one pixel at this scale" : "");
    for (const [key, color, shade] of parts) {
      const bh = n > 0 ? totalHeight * b[key] / n : 0;
      y -= bh;
      if (bh) svg("rect", { x, y, width: w, height: bh, fill: color, ...(shade ? { "fill-opacity": shade } : {}) }, g);
    }
    if (tiny) svg("line", { class: "mv-hsmall", x1: x, x2: x + w, y1: top + height - .5, y2: top + height - .5,
      stroke: "currentColor", "stroke-width": 1, "vector-effect": "non-scaling-stroke" }, g);
  }
  if (d.n > 0 && isNum(d.zero) && d.zero >= 0 && d.zero <= 1) {
    const zx = left + width * d.zero;
    svg("line", { class: "mv-hzero", x1: zx, x2: zx, y1: top, y2: top + height + 2, stroke: "currentColor", "stroke-width": 1.5,
      "vector-effect": "non-scaling-stroke" }, s);
    if (d.zero > 0 && d.zero < 1) svg("text", { class: "mv-hzero-label", x: Math.min(W - 7, Math.max(7, zx)), y: H - 2,
      "text-anchor": "middle", fill: "currentColor", "font-size": 10 }, s).textContent = "0";
  }
  for (const [side, n, end, edge] of [["low", d.below, d.full_lo, d.lo], ["high", d.above, d.full_hi, d.hi]]) {
    if (!(n > 0)) continue;
    const low = side === "low", x = low ? left : left + width;
    const marker = svg("g", { class: `mv-htail mv-htail-${side}`, "data-count": n }, s);
    svg("title", {}, marker).textContent = `${int(n)} values ${low ? "below" : "above"} displayed ${low ? "minimum" : "maximum"} ${String(edge)} (${low ? "down" : "up"} to ${String(end)}), included in the ${low ? "first" : "last"} bar`;
    svg("path", { d: low ? `M ${x + 4} 3 L ${x} 6 L ${x + 4} 9` : `M ${x - 4} 3 L ${x} 6 L ${x - 4} 9`,
      fill: "none", stroke: "var(--gold)", "stroke-width": 1.3, "vector-effect": "non-scaling-stroke" }, marker);
  }
  return s;
}

export async function renderHistoryMenus(box, b, V) {
  const nav = PAGE.nav;
  if (!document.querySelector('link[href$="css/menuview.css"]')) {
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/menuview.css" }));
  }
  sheet("menuview", CSS_V);
  sheet("history", "1");
  box.classList.add("cy", "mv-hist");
  const params = (V && V.params) || new URLSearchParams();
  const st = STATE.get(b.id) || { loff: 0, view: "in_use", fit: "", rid: "", menu: null, T: null, off: 0, q: "", sort: "profit", lscroll: null };
  STATE.set(b.id, st);
  const isOn = m => m.menu === st.menu && (m.pick_T ?? null) === (st.T ?? null);
  const want = params.get("hmenu"), wantT = params.get("hT"), wantView = params.get("view");
  const linked = !!want && (want !== st.menu || (wantT ?? "") !== (st.T == null ? "" : String(st.T)));
  if (linked) { st.menu = want; st.T = wantT === null || wantT === "" ? null : Number.isFinite(Number(wantT)) ? Number(wantT) : wantT; st.off = 0; st.q = ""; }
  if (wantView === "next" && (st.view !== "next" || st.fit || st.rid)) { st.view = "next"; st.fit = ""; st.rid = ""; st.loff = 0; }
  let L = await list();
  if (stale(nav)) return;
  if (!linked && (!L.total || !L.folder || (st.from && st.from !== L.rid && !L.menus.some(m => m.menu === st.menu)))) {
    st.menu = null; st.T = null; st.off = 0;
  }
  if (!st.menu && L.menus.length) { st.menu = L.menus[0].menu; st.T = L.menus[0].pick_T ?? null; }
  let D = st.menu ? await detail(st.menu, linked) : null;
  if (stale(nav)) return;
  if (await follow()) { if (stale(nav)) return; }

  const head = h("div"), listEl = h("div", { class: "card mv-hlist" }), main = h("div", { class: "mv-hmain" });
  const life = lifecycle(box);
  const onKey = e => {
    if (!box.isConnected || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    const t = e.target;
    if (t && t.closest && (t.closest("input, textarea, select, [contenteditable]") || t.closest(".modal"))) return;
    if (document.querySelector(".modal")) return;
    if (inScroller(t)) return;
    if (e.key === "ArrowLeft" && D && D.prev) { e.preventDefault(); select(D.prev, D.prev_T); }
    else if (e.key === "ArrowRight" && D && D.next) { e.preventDefault(); select(D.next, D.next_T); }
  };
  document.addEventListener("keydown", onKey);
  life.on(() => document.removeEventListener("keydown", onKey));
  let poll = null;
  life.on(() => clearTimeout(poll));

  async function list() {
    const qs = new URLSearchParams({ offset: String(st.loff), limit: "50" });
    if (st.fit) qs.set("fit", st.fit);
    else if (st.rid) qs.set("rid", st.rid);
    else if (st.view === "next") qs.set("view", "next");
    try { return await api(`businesses/${b.id}/history/menus?${qs}`); }
    catch (e) {
      if (e.status === 404 && st.fit) { st.fit = ""; return list(); }
      throw e;
    }
  }
  async function detail(menu, link = false) {
    const qs = new URLSearchParams({ menu, offset: String(st.off), limit: "50", q: st.q, sort: st.sort });
    if (L && L.folder && L.rid && !(link && st.view === "in_use" && !st.fit && !st.rid)) qs.set("rid", L.rid);
    else if (st.fit) qs.set("fit", st.fit);
    else if (st.rid) qs.set("rid", st.rid);
    else if (st.view === "next") qs.set("view", "next");
    if (st.T != null) qs.set("T", String(st.T));
    try {
      const d = await api(`businesses/${b.id}/history/menu?${qs}`);
      if (d && st.menu === menu) {
        if (typeof d.offset === "number") st.off = d.offset;
        st.T = d.pick_T ?? null; st.from = d.rid || "";
      }
      return d;
    }
    catch (e) { if (e.status === 404 || e.status === 409) return { gone: String(e.message || e) }; throw e; }
  }
  async function follow() {
    if (!D || D.gone || !D.rid || (L && L.rid === D.rid)) return false;
    if (D.moved_label) {
      st.fit = ""; st.loff = 0;
      if (D.view === "next") { st.view = "next"; st.rid = ""; } else st.rid = D.rid;
    }
    L = await list();
    return true;
  }
  async function select(menu, T = null) {
    if (!menu) return;
    st.menu = menu; st.T = T ?? null; st.off = 0; st.q = "";
    syncUrl(b.id, st);
    const d = await detail(menu);
    if (stale(nav) || st.menu !== menu || !box.isConnected) return;
    D = d;
    syncUrl(b.id, st);
    drawHead(); drawList(); drawMain();
    showChosen();
  }
  async function reloadList() {
    const l = await list();
    if (stale(nav) || !box.isConnected) return;
    const moved = !L || l.rid !== L.rid || !!l.folder !== !!L.folder || (l.menus.length > 0 && (!st.menu || !D || !!D.gone));
    L = l;
    if (moved) {
      if (!L.folder || !L.menus.some(isOn)) {
        st.menu = L.menus.length ? L.menus[0].menu : null; st.T = L.menus.length ? L.menus[0].pick_T ?? null : null; st.off = 0;
      }
      D = st.menu ? await detail(st.menu) : null;
      if (stale(nav) || !box.isConnected) return;
      drawMain();
    }
    syncUrl(b.id, st);
    drawHead(); drawList();
  }
  function watchPrepare() {
    clearTimeout(poll);
    if (L && (L.poll || (L.prepare && L.prepare.busy))) poll = setTimeout(() => { if (box.isConnected) reloadList().then(watchPrepare, failed); }, PREPARE_POLL_MS);
  }
  async function reloadMain() {
    const menu = st.menu, d = await detail(menu);
    if (stale(nav) || st.menu !== menu || !box.isConnected) return;
    D = d;
    drawMain();
  }

  const menusEl = () => listEl.querySelector(".mv-hmis");
  function keepListScroll() {
    const m = menusEl();
    if (m && m.isConnected && st.lscroll) m.scrollTop = st.lscroll;
  }
  function showChosen() {
    const m = menusEl(), on = m && m.querySelector(".mv-hmi.on");
    if (!on || !m.isConnected || !m.clientHeight) return;
    const box = m.getBoundingClientRect(), r = on.getBoundingClientRect();
    const top = r.top - box.top - m.clientTop + m.scrollTop;
    if (top < m.scrollTop) m.scrollTop = Math.round(top);
    else if (top + r.height > m.scrollTop + m.clientHeight) m.scrollTop = Math.round(top + r.height - m.clientHeight);
    st.lscroll = m.scrollTop;
  }

  function cleanupControls() {
    const c = L.cleanup;
    const link = h("a", { class: "btn sm ghost", href: "#/maintenance?past=" + encodeURIComponent(b.id) }, "Manage disk space");
    if (!c?.version || !L.menus.length) return link;
    const has = c.ids.includes(st.menu);
    const toggle = (action, label) => h("button", { type: "button", class: "btn sm ghost",
      onclick: busy(async () => {
        const updated = await api("maintenance/history/" + b.id + "/mark",
          { body: { action, version: c.version, menu: st.menu } });
        if (stale(nav) || !box.isConnected) return;
        L.cleanup = updated;
        drawHead(); drawList();
      }) }, label);
    return h("div", { class: "row mv-cleanup" }, link,
      !c.all && st.menu && D && !D.gone ? toggle(has ? "remove" : "add", has ? "Unmark this menu" : "Mark this menu for cleanup") : null,
      !c.all ? toggle("all", "Mark all past menus") : null,
      c.all || c.ids.length ? [toggle("clear", "Clear marks"),
        h("span", { class: "small gold" }, c.all ? "All past menus marked" : int(c.ids.length) + " marked")] : null,
      h("span", { class: "tiny muted" }, "Review in Maintenance before deletion."));
  }

  function drawHead() {
    const analytics = (L.views || []).find(v => v.id === "analyst");
    const W = L.words || {};
    const sw = (L.switch || []).length ? h("div", { class: "hx-seg mv-switch", role: "group" },
      L.switch.map(s => h("button", { type: "button", class: s.on ? "on" : null, "aria-pressed": s.on ? "true" : "false", tip: s.tip,
        onclick: guard(async () => { st.view = s.id; st.fit = ""; st.rid = ""; st.loff = 0; await reloadList(); watchPrepare(); }) }, s.label))) : null;
    const fits = (L.fits || []).length ? h("label", { class: "mv-f mv-fit" }, h("span", { class: "mv-fl" }, W.fits_label),
      h("select", { onchange: guard(async e => { st.fit = e.target.value; st.rid = ""; st.loff = 0; await reloadList(); }) },
        h("option", { value: "", selected: !st.fit || null }, W.fits_pick),
        L.fits.map(f => h("option", { value: f.id, selected: f.id === st.fit || null }, f.label)))) : null;
    const P = L.prepare;
    const prep = P ? h("span", { class: "row mv-prepare" },
      h("button", { type: "button", class: "btn sm", tip: P.tip, disabled: P.busy || null,
        onclick: busy(async () => {
          await api(`businesses/${b.id}/history/prepare`, { method: "POST", body: {} });
          if (P.view && (st.view !== P.view || st.fit || st.rid)) { st.view = P.view; st.fit = ""; st.rid = ""; st.loff = 0; }
          await reloadList(); watchPrepare();
        }) }, P.label),
      P.busy && P.since_label ? h("span", { class: "small dim", "data-preparing": "1" }, P.since_label) : null) : null;
    const K = L.confirm;
    const state = K ? ({ confirmed: "ok", unsettled_learned: "ok", mismatch: "bad" }[K.state] || "grey") : "";
    put(head, h("div", { class: "pagehead mv-hhead" },
      h("h3", { style: { margin: 0 } }, L.title),
      analytics ? h("a", { class: "btn mv-analytics", href: `#/b/${b.id}/analyst`, tip: analytics.tip }, analytics.label) : null),
      h("div", { class: "row mv-hctl" }, sw, fits, prep),
      P && P.error ? h("p", { class: "small mv-confirm bad" }, P.error) : null,
      K ? h("p", { class: `small mv-confirm ${state}`, "data-confirm": K.state, title: K.tip || null }, K.label) : null,
      L.totals_label ? h("p", { class: "small mv-totals" }, L.totals_label) : null,
      L.left_out_label ? h("p", { class: "small dim" }, L.left_out_label) : null,
      L.before_label ? h("p", { class: "small dim" }, L.before_label) : null,
      h("p", { class: "small dim mv-htext" }, L.text), cleanupControls());
  }

  function drawList() {
    const W = L.words || {};
    const U = L.unsettled;
    const marked = m => L.cleanup?.all || L.cleanup?.ids?.includes(m.menu);
    const items = L.menus.map(m => {
      const on = isOn(m);
      return h("button", { type: "button", class: "mv-hmi" + (on ? " on" : ""), "aria-current": on ? "true" : null, tip: m.outcome_label || m.sub, onclick: guard(() => select(m.menu, m.pick_T)) },
        h("div", { class: "t" }, h("span", null, m.label, marked(m) ? " · Marked" : "", chip(m, U, { small: true }))),
        h("div", { class: "s" }, m.sub, m.value_text ? ` · ${m.value_text}` : "", m.profit_label ? [" · ",
          h("span", { class: "mv-profit-share", title: m.profit_tip || null }, m.profit_label)] : null,
          m.unsettled && m.unsettled_label ? [" · ", h("span", { class: "unsettled-muted", "data-unsettled-until": "1" }, m.unsettled_label)] : null),
        miniBar(m.parts, L.parts || [], m.outcome_label, hatchClass(m)));
    });
    const pick = L.menus.length ? h("select", { class: "mv-hpick", "aria-label": W.pick, onchange: guard(e => { const m = L.menus[Number(e.target.value)]; if (m) select(m.menu, m.pick_T); }) },
      L.menus.some(isOn) ? null : h("option", { value: "-1", selected: true }, (D && D.label) || W.pick),
      L.menus.map((m, i) => h("option", { value: String(i), selected: isOn(m) || null },
        [m.label, marked(m) ? "Marked" : "", m.unsettled ? m.unsettled_label : "", m.profit_label].filter(Boolean).join(" — ")))) : null;
    const page = async loff => { st.loff = loff; await reloadList(); const m = menusEl(); if (m) m.scrollTop = st.lscroll = 0; };
    const pager = L.total > L.limit ? h("div", { class: "row mv-pager" },
      h("button", { class: "btn sm ghost", disabled: L.offset === 0 || null, onclick: busy(() => page(Math.max(0, L.offset - L.limit))) }, W.list_prev),
      h("span", { class: "small muted" }, range(W.list_range, L.offset, L.limit, L.total)),
      h("button", { class: "btn sm ghost", disabled: L.offset + L.limit >= L.total || null, onclick: busy(() => page(L.offset + L.limit)) }, W.list_next)) : null;
    const some = L.menus.length > 0;
    const was = menusEl();
    if (was && was.isConnected) st.lscroll = was.scrollTop;
    put(listEl,
      some && L.unsettled_split ? h("p", { class: "small dim", "data-unsettled-split": "1" }, L.unsettled_split) : null,
      some ? h("p", { class: "small dim mv-pline" }, L.policy_label) : null,
      L.source_label ? h("p", { class: "tiny muted" }, L.source_label) : null,
      L.menus.length ? [h("div", { class: "mv-hmis", onscroll: e => { st.lscroll = e.currentTarget.scrollTop; } }, items), pick]
        : L.empty ? h("div", { class: "mv-empty" }, h("b", null, L.empty.label), h("p", { class: "small dim" }, L.empty.text)) : null,
      pager);
    keepListScroll();
  }

  function drawMain() {
    if (!D) { put(main); return; }
    if (D.gone) { put(main, h("div", { class: "card mv-hmenu" }, h("div", { class: "banner warn" }, D.gone))); return; }
    const X = D, Wd = X.words, C = Wd.columns, T = Wd.column_tips;
    const U = X.unsettled, mk = X.mark, asSent = X.as_sent || null;
    const q = h("input", { type: "search", class: "mv-q", placeholder: Wd.search.placeholder, value: st.q, "aria-label": Wd.search.placeholder, tip: Wd.search.tip });
    q.addEventListener("input", debounce(() => { st.q = q.value.trim(); st.off = 0; reloadMain(); }, 300));
    const sort = h("label", { class: "mv-f" }, h("span", { class: "mv-fl" }, Wd.sort_label),
      h("select", { class: "mv-sort", onchange: e => { st.sort = e.target.value; st.off = 0; reloadMain(); } },
        Wd.sorts.map(o => h("option", { value: o.id, selected: o.id === X.sort || null }, o.label))));
    const P = Wd.pager;
    const pager = X.total > X.limit ? h("div", { class: "row mv-pager" },
      h("button", { class: "btn sm ghost", tip: P.prev_tip, disabled: X.offset === 0 || null, onclick: () => { st.off = Math.max(0, X.offset - X.limit); reloadMain(); } }, P.prev),
      h("span", { class: "small muted" }, range(P.range, X.offset, X.limit, X.total)),
      h("button", { class: "btn sm ghost", tip: P.next_tip, disabled: X.offset + X.limit >= X.total || null, onclick: () => { st.off = X.offset + X.limit; reloadMain(); } }, P.next)) : null;
    const none = () => h("span", { class: "muted" }, Wd.none);
    const rows = X.deals.map(d => {
      const url = safeUrl(d.url), o = d.outcome;
      return h("tr", null,
        h("td", { class: "mv-offer" }, h("button", { type: "button", class: "mv-deal", tip: Wd.deal_tip, onclick: guard(() => openDeal(b, X, d)) },
          d.title ? h("span", { class: "mv-title" }, d.title) : null, h("span", { class: "mono small mv-key" }, d.key)),
          d.line && X.lines ? lineChip(d.line, X.lines.words, guard(() => openDeal(b, X, d))) : null),
        h("td", { class: "small" }, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", tip: Wd.link_tip }, Wd.link) : none()),
        h("td", { class: "num" }, int(d.options), d.qty_range ? h("div", { class: "tiny muted" }, d.qty_range) : null),
        h("td", { class: "num", title: X.lines ? X.lines.words.cost_tip : null }, money(d.unit_cost, X.unit) || none(), isNum(d.unit_cost_max) ? `–${money(d.unit_cost_max, X.unit)}` : ""),
        h("td", { class: "num" }, money(d.unit_price, X.unit) || none(), isNum(d.unit_price_max) ? `–${money(d.unit_price_max, X.unit)}` : ""),
        h("td", { class: "num small" }, d.chosen_label),
        h("td", { class: "small mv-out" + (o.as_sent ? " unsettled-muted" : ""), title: o.as_sent ? asSent : null, "data-as-sent": o.as_sent ? "1" : null },
          h("div", { class: o.class === "none" || o.as_sent || o.learned === false ? "muted" : (o.profit < 0 ? "neg" : "") }, o.label),
          h("span", { class: o.as_sent ? "mv-cls" : `mv-cls c-${o.class}`, title: [o.class_tip, o.method].filter(Boolean).join(" — ") || null }, o.class_label),
          o.code_label ? [" ", h("span", { class: "mv-unsent", "data-code": o.p34 ?? "" }, o.code_label)] : null,
          d.best_text ? h("div", { class: "tiny muted mv-bw" }, d.best_text, d.worst_text ? [h("br"), d.worst_text] : null) : null),
        h("td", { class: "small mv-wrap" }, d.sold ? h("span", { title: d.sold.source_label }, h("span", { class: "mv-nw" }, d.sold.units_label || d.sold.label),
          d.sold.units_label && d.sold.revenue_text ? h("span", { class: "tiny muted mv-rev" }, d.sold.revenue_text) : null,
          d.sold.late_label ? h("span", { class: "mv-unsent mv-unsent-b" }, d.sold.late_label) : null) : none()),
        h("td", { class: "small mv-wrap" }, d.prediction ? h("span", { title: d.prediction.tip, class: d.prediction.other ? "muted" : null }, d.prediction.label) : none()),
        h("td", { class: "small mv-wrap" }, d.ours ? h("a", { href: `#/b/${b.id}/portfolios?p=${d.ours.tid}`, tip: d.ours.tip, class: d.ours.other ? "muted" : null }, d.ours.label) : ""));
    });
    const cols = ["deal", "link", "options", "cost", "price", "chosen", "outcome", "sold", "predicted", "ours"];
    const numeric = new Set(["options", "cost", "price", "chosen"]);
    put(main, h("div", { class: "card mv-hmenu" },
      h("div", { class: "row spread mv-hmhead" },
        h("h3", { style: { margin: 0 } }, X.label, chip(mk, U)),
        h("div", { class: "row mv-nav" },
          h("button", { class: "btn sm ghost", tip: Wd.prev_tip, disabled: !X.prev || null, onclick: guard(() => select(X.prev, X.prev_T)) }, Wd.prev),
          h("button", { class: "btn sm ghost", tip: Wd.next_tip, disabled: !X.next || null, onclick: guard(() => select(X.next, X.next_T)) }, Wd.next))),
      X.moved_label ? h("p", { class: "small dim", "data-moved": "1" }, X.moved_label) : null,
      mk && mk.unsettled ? (asSent ? banner(mk, bannerBlock(U, X.unsettled_banner))
        : (X.unsettled_label ? h("p", { class: "small dim", "data-unsettled-note": "1" }, X.unsettled_label) : null)) : null,
      h("p", { class: "small mv-hsub" }, X.sub, " · ", h("span", { class: "dim", title: X.header.tip || null }, X.header.label)),
      X.learned_label ? h("p", { class: "small mv-totals" }, X.learned_label) : null,
      X.left_out_label ? h("p", { class: "small dim" }, X.left_out_label) : null,
      h("p", { class: "small dim mv-pline" }, X.policy_label),
      X.lines ? h("p", { class: "small dim li-trace", title: X.lines.tip || null }, X.lines.label) : null,
      X.note ? h("p", { class: "small muted" }, X.note) : null,
      X.histogram_note ? h("p", { class: "tiny muted mv-hist-note" },
        asSent ? [h("b", { "data-as-sent": "1" }, asSent), " · "] : null, X.histogram_note) : null,
      h("div", { class: "row mv-tools" }, q, sort, pager),
      X.found_label ? h("p", { class: "small muted mv-found" }, X.found_label) : null,
      rows.length ? h("div", { class: "tablewrap mv-hwrap" }, h("table", { class: "t mv-htab" },
        h("thead", null, h("tr", null, cols.map(k => h("th", { class: numeric.has(k) ? "num" : null, title: T[k] || null },
          columnHistogram((X.histograms || {})[k], `${b.id}:${k}`, asSent),
          k === "predicted" && X.histograms ? h("span", { class: "mv-hist-na tiny muted", title: "Predictions are looked up for this page only; no whole-menu distribution is available." }, "Page only") : null,
          asSent && k === "outcome" && (X.histograms || {})[k] ? h("span", { class: "mv-hist-na tiny muted", "data-as-sent": "1" }, asSent) : null,
          h("span", { class: "mv-col-label" }, C[k]))))),
        h("tbody", null, rows))) : null,
      X.empty ? h("div", { class: "mv-empty" }, h("b", null, X.empty.label), h("p", { class: "small dim" }, X.empty.text)) : null));
  }

  drawHead(); drawList(); drawMain();
  watchPrepare();
  syncUrl(b.id, st);
  box.append(head, h("div", { class: "mv-hgrid" }, listEl, main));
  requestAnimationFrame(() => { keepListScroll(); if (linked || st.lscroll == null) showChosen(); });
}

async function openDeal(b, X, d) {
  const qs = new URLSearchParams({ menu: X.menu, key: d.key });
  if (X.rid) qs.set("rid", X.rid);
  if (X.pick_T != null) qs.set("T", String(X.pick_T));
  const r = await api(`businesses/${b.id}/history/deal?${qs}`);
  const C = r.columns, S = r.sale_columns, url = safeUrl(r.url);
  const asSent = r.as_sent || null;
  let close = null;
  close = modal(h("div", { class: "mv-dealbox" },
    h("h2", null, r.label),
    r.mark && r.mark.unsettled ? (asSent ? banner(r.mark, bannerBlock(r.unsettled, r.unsettled_banner))
      : (r.unsettled_label ? h("p", { class: "small dim", "data-unsettled-note": "1" }, r.unsettled_label) : null)) : null,
    r.title || url ? h("p", { class: "small", tip: r.title_tip || null, "data-title-tip": r.title_tip ? "1" : null }, r.title || "", r.title && url ? " · " : "", url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", tip: r.link_tip }, r.link) : null) : null,
    h("button", { type: "button", class: "btn ii-launch", tip: "Ask the default robot for a full item report in a movable window", onclick: () => {
      if (close) close();
      openItemInvestigation(b, X.menu, { key: d.key, title: r.title || d.title });
    } }, "Investigate this item", (() => {
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "aria-hidden": "true" })) icon.setAttribute(k, v);
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", "M14 4h6v6M20 4 10 14M10 5H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5");
      icon.appendChild(path); return icon;
    })()),
    h("h4", null, r.options_label),
    h("div", { class: "tablewrap mv-dwrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, ["qty", "cost", "price", "profit", "class", "method", "chosen", "available", "p34"].filter(k => C[k]).map(k =>
        h("th", { class: ["qty", "cost", "price", "profit"].includes(k) ? "num" : null }, C[k])))),
      h("tbody", null, r.options.map(o => h("tr", null,
        h("td", { class: "num" }, qty(o.qty)), h("td", { class: "num" }, money(o.unit_cost, r.unit) || ""),
        h("td", { class: "num" }, money(o.unit_price, r.unit) || ""),
        h("td", { class: "num" + (o.as_sent ? " unsettled-muted" : (o.profit < 0 ? " neg" : "")), title: o.as_sent ? asSent : null, "data-as-sent": o.as_sent ? "1" : null }, o.profit_text),
        h("td", { class: "small" }, h("span", { class: o.as_sent ? "mv-cls" : `mv-cls c-${o.class}`, title: o.class_tip || null }, o.class_label)),
        h("td", { class: "small mono" }, o.method || ""), h("td", { class: "small" }, o.chosen), h("td", { class: "small" }, o.available),
        C.p34 ? h("td", { class: "small" + (o.learned ? "" : " mv-unsent-t"), "data-code": o.p34 ?? "" }, o.code_label || "") : null))))),
    r.note ? h("p", { class: "small muted" }, r.note) : null,
    r.line && r.lines ? [h("h4", null, r.lines.words.items_label),
      r.line_source ? h("p", { class: "small dim", "data-line-source": "1" }, r.line_source) : null,
      lineItemsTable(r.line, r.lines.words, money, r.unit),
      h("h4", null, r.lines.words.sales_label), lineSalesTable(r.line_sales, r.lines.words, money, r.unit)] : null,
    h("h4", null, r.sales_label),
    r.sales.length ? h("div", { class: "tablewrap mv-dwrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, ["T", "qty", "price", "revenue", "source", "method", "p34"].filter(k => S[k]).map(k => h("th", { class: ["T", "qty", "price", "revenue"].includes(k) ? "num" : null }, S[k])))),
      h("tbody", null, r.sales.map(s => h("tr", null, h("td", { class: "num" }, qty(s.T)), h("td", { class: "num" }, qty(s.qty)),
        h("td", { class: "num" }, money(s.price, r.unit) || ""), h("td", { class: "num" }, s.revenue_text), h("td", { class: "small" }, s.source),
        h("td", { class: "small mono" }, s.method || ""),
        S.p34 ? h("td", { class: "small" + (s.p34 ? " mv-unsent-t" : ""), "data-code": s.p34 ?? "" }, s.code_label || "") : null))))) : null,
    h("div", { class: "mfoot" }, h("button", { class: "btn", tip: r.close_tip, onclick: () => close && close() }, r.close))), { wide: true });
}
