import { h, api, toast, modal, busy, failed, liveAgo, stat, miniSpark, debounce, bus, onLeave, redrawWhenFree,
  patchChildren, sw, applyTip, drafts, restoreDrafts } from "./core.js";
import { G } from "./app.js";
import { openRun } from "./console.js";

const OPEN = new Map();
const PENDING = new Set();
const PHONE = typeof matchMedia === "function" ? matchMedia("(max-width: 760px)") : null;
let potSeq = 0;

export async function loadPotential() {
  const seq = ++potSeq;
  let data;
  try { data = await api("projections"); } catch { return; }
  if (seq !== potSeq) return;
  G.potential = { m: { drawPotential, loadPotential }, data };
  if (G.view && G.view.home) G.view.redraw();
}

function details(key, summary, kids, cls = "") {
  const d = h("details", { class: cls, "data-dk": key }, h("summary", null, summary), ...kids);
  d.open = !!OPEN.get(key);
  d.addEventListener("toggle", () => OPEN.set(key, d.open));
  return d;
}

function tile(t) {
  const s = stat(t.label, t.value, t.sub);
  s.classList.add("pj-tile");
  if (t.flag) s.classList.add("pj-flag");
  if (t.tip) applyTip(s, t.tip);
  return s;
}

function bizRow(r) {
  const dim = ["off", "excluded", "not_started", "other_currency"].includes(r.role);
  let pick = null;
  if (r.toggle) {
    pick = h("input", { type: "checkbox", checked: !!r.toggle.on, disabled: !!r.toggle.disabled,
      "aria-label": r.toggle.label, onclick: e => { if (PENDING.has(r.id)) e.preventDefault(); },
      onchange: e => saveToggle(e.currentTarget, r) });
  }
  const run = r.run ? (r.run.status === "running"
    ? h("span", { class: "pj-run" }, h("span", { class: "livedot", title: r.run.label }), " ", r.run.label)
    : h("span", { class: "pj-run tiny muted" }, r.run.label)) : null;
  return h("div", { class: "pj-row" + (dim ? " pj-dim" : ""), role: "listitem" },
    h("label", { class: "pj-tg", tip: (r.toggle && (r.toggle.disabled || r.toggle.tip)) || null }, pick,
      h("a", { href: r.href, class: "pj-nm" }, r.name)),
    h("span", { class: "pj-val" }, r.value || "", r.value_label ? h("span", { class: "tiny muted" }, ` · ${r.value_label}`) : null),
    h("span", { class: "pj-line small dim" }, r.line || ""),
    h("span", { class: "pj-when tiny muted" },
      r.as_of ? h("span", { class: r.stale ? "pj-stale" : "", tip: r.stale || null }, `${r.as_of_label} `, liveAgo(r.as_of, { fine: false })) : null,
      run));
}

async function saveToggle(cb, r) {
  const want = cb.checked;
  PENDING.add(r.id);
  cb.setAttribute("aria-busy", "true");
  try {
    const out = await api(`businesses/${r.id}/projection/settings`, { body: { excluded: !want } });
    toast(out.said, "success");
    await loadPotential();
  } catch (e) {
    cb.checked = !want;
    failed(e);
  } finally {
    PENDING.delete(r.id);
    cb.removeAttribute("aria-busy");
  }
}

function marketLine(m) {
  return h("div", { class: "pj-mline", tip: m.tip || null },
    h("b", { class: "pj-mname" }, m.label),
    h("span", { class: "pj-mval" }, m.value, m.sub ? h("span", { class: "small dim" }, ` ${m.sub}`) : null),
    m.capital ? h("span", { class: "small dim" }, `${m.capital_label} ${m.capital}`) : null,
    m.as_of ? h("span", { class: "tiny muted" }, `${m.as_of_label} `, liveAgo(m.as_of, { fine: false })) : null,
    m.note ? h("span", { class: "tiny muted pj-note" }, m.note) : null);
}

function patchMarket(box, m) {
  const { businesses, unplaced, ...line } = m;
  box.setAttribute("aria-label", m.aria);
  patchChildren(box, [{ key: "line", sig: JSON.stringify(line), make: () => marketLine(m) },
    ...(unplaced ? [{ key: "unplaced", sig: unplaced,
      make: () => h("p", { class: "tiny dim pj-unplaced" }, unplaced) }] : []),
    { key: "list", sig: m.details_label, make: () => details(`m:${m.key}`, m.details_label,
      [h("div", { class: "pj-rows", role: "list" })], "pj-biz") }]);
  const rows = box.querySelector(".pj-rows");
  if (rows) patchChildren(rows, businesses.map(r => ({ key: r.id, sig: JSON.stringify(r), make: () => bizRow(r) })));
}

function moreEl(more) {
  return details("more", more.label, [
    more.rows.length ? h("div", { class: "grid g2 pj-tiles" }, more.rows.map(tile)) : null,
    ...more.lines.map(t => h("p", { class: "small" }, t)),
    ...more.footnotes.map(t => h("p", { class: "tiny muted" }, t)),
    more.cadence_line ? h("p", { class: "tiny muted" }, more.cadence_line) : null], "pj-more");
}

export function drawPotential(el, d) {
  if (!el || !d || d.state === "hidden") return;
  const top = [
    { key: "head", sig: JSON.stringify([d.title, d.badge]), make: () => h("div", { class: "pj-head" },
      h("h3", null, d.title), h("span", { class: "badge pj-badge" }, d.badge)) },
    { key: "headline", sig: d.headline, make: () => h("p", { class: "pj-headline" }, d.headline) }];
  const parts = [];
  if (d.basis) parts.push({ key: "basis", sig: d.basis, make: () => h("p", { class: "small dim pj-basis" }, d.basis) });
  if ((d.tiles || []).length) parts.push({ key: "tiles", sig: JSON.stringify(d.tiles),
    make: () => h("div", { class: "grid g2 pj-tiles" }, d.tiles.map(tile)) });
  if ((d.markets || []).length) parts.push({ key: "mlabel", sig: d.markets_label,
    make: () => h("div", { class: "tiny muted pj-mlabel" }, d.markets_label) });
  for (const m of d.markets || []) parts.push({ key: `m:${m.key}`, sig: "", make: () => h("div", { class: "pj-mkt" }) });
  if (d.more) parts.push({ key: "more", sig: JSON.stringify(d.more), make: () => moreEl(d.more) });
  if (d.evaluate) parts.push({ key: "eval", sig: d.evaluate.label, make: () => h("div", { class: "pj-actions" },
    h("button", { class: "btn sm pj-evalall", onclick: () => evaluateAll(G.potential ? G.potential.data : d) }, d.evaluate.label)) });
  const ph = !!(PHONE && PHONE.matches) && !!d.phone_more && parts.length > 0;
  let host = el;
  if (ph) {
    patchChildren(el, [...top, { key: "phone", sig: d.phone_more,
      make: () => details("phone", d.phone_more, [h("div", { class: "pj-phone" })], "pj-pmore") }]);
    host = el.querySelector(":scope > [data-k=phone] .pj-phone");
    patchChildren(host, parts);
  } else patchChildren(el, [...top, ...parts]);
  for (const m of d.markets || []) {
    const box = [...host.children].find(c => c.dataset.k === `m:${m.key}`);
    if (box) patchMarket(box, m);
  }
}

export function evaluateAll(d) {
  const ev = d && d.evaluate;
  if (!ev) return;
  const fmt = v => `${ev.cost_format.prefix}${v.toFixed(ev.cost_format.digits)}${ev.cost_format.suffix}`;
  const boxes = ev.choices.map(c => h("label", { class: "pj-choice" + (c.disabled ? " pj-dim" : ""), tip: c.disabled || null },
    h("input", { type: "checkbox", checked: c.checked, disabled: !!c.disabled, "data-id": c.id }), " ", c.name,
    c.note ? h("span", { class: "tiny muted" }, ` — ${c.note}`) : null));
  const ta = h("textarea", { rows: 3, placeholder: ev.placeholder, "aria-label": ev.steer_label, "data-draft": "projection:all" });
  const count = h("div", { class: "small dim pj-count", "aria-live": "polite" });
  const ok = h("button", { class: "btn primary pj-ok" });
  const picked = () => boxes.map(b => b.querySelector("input")).filter(i => i.checked && !i.disabled);
  const update = () => {
    const n = picked().length;
    count.textContent = ev.count_line.replace("{n}", n).replace("{cost}", fmt(n * ev.cost_each));
    ok.textContent = ev.ok.replace("{n}", n);
    ok.disabled = !n;
  };
  boxes.forEach(b => b.querySelector("input").addEventListener("change", update));
  update();
  let close = () => {};
  ok.onclick = busy(async () => {
    const out = await api("projections/evaluate", { body: { steer: ta.value.trim() || undefined,
      business_ids: picked().map(i => i.dataset.id) } });
    close();
    if ((out.refused || []).length) toast(out.said, "info", 12000);
    else toast(out.said, "success");
    loadPotential();
  });
  close = modal(h("div", { class: "pj-dialog" }, h("h2", null, ev.title), h("p", { class: "dim" }, ev.text),
    h("div", { class: "pj-choices" }, boxes), ta, count,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, ev.cancel), ok)));
}

const CARD = {};

export function projectionCard(slot, b) {
  const had0 = CARD[b.id];
  if (had0) {
    const had = had0.el.contains(document.activeElement) ? document.activeElement : null;
    const tall = had0.el.isConnected ? had0.el.offsetHeight : 0;
    if (tall) slot.style.minHeight = `${tall}px`;
    requestAnimationFrame(() => {
      if (!slot.isConnected) return;
      slot.replaceChildren(had0.el);
      slot.style.minHeight = "";
      if (had && had.isConnected && document.activeElement !== had) had.focus({ preventScroll: true });
    });
    return;
  }
  const c = CARD[b.id] = { bid: b.id, el: h("section", { class: "card pj-card", "aria-busy": "true" }, h("div", { class: "muted small" }, "…")),
    data: null, start: null, growth: null, growthFor: null, gseq: 0, open: new Map(), chartEl: null, growthSig: null };
  slot.replaceChildren(c.el);
  const soon = debounce(() => refresh(c), 500);
  const off = (() => { const f = e => { const ev = e.detail; if (ev && ev.text === "projections" && ev.business_id === b.id) soon(); };
    bus.addEventListener("state", f); return () => bus.removeEventListener("state", f); })();
  onLeave(() => { off(); if (CARD[b.id] === c) delete CARD[b.id]; });
  refresh(c, true);
}

const liveSig = d => JSON.stringify([d.sig, d.run, d.evaluate, d.cadence, d.include]);

async function refresh(c, first = false) {
  let d;
  try { d = await api(`businesses/${c.bid}/projection`); }
  catch (e) {
    if (CARD[c.bid] !== c) return;
    if (e && e.status === 404) { failed(e); return; }
    c.el.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e)));
    return;
  }
  if (CARD[c.bid] !== c) return;
  if (!first && c.data && liveSig(c.data) === liveSig(d)) return;
  if (c.start != null && c.growthFor !== d.sig) {
    const n = ++c.gseq;
    let g = null;
    try { g = (await api(`businesses/${c.bid}/projection/growth?start=${encodeURIComponent(c.start)}`)).growth; } catch { g = null; }
    if (CARD[c.bid] !== c) return;
    if (n === c.gseq) {
      c.growth = g; c.growthFor = d.sig;
      if (!g) c.start = null;
    }
  }
  c.data = d;
  if (first) { render(c); takeCardParam(c); }
  else redrawWhenFree(c.el, () => render(c))();
}

function takeCardParam(c) {
  const [path, qs] = location.hash.split("?");
  const p = new URLSearchParams(qs || "");
  if (p.get("card") !== "projections") return;
  p.delete("card");
  history.replaceState(history.state, "", path + (p.toString() ? `?${p}` : ""));
  c.el.scrollIntoView({ block: "start" });
  const t = c.el.querySelector("h3");
  if (t) t.focus({ preventScroll: true });
}

function cardDetails(c, key, summary, kids) {
  const d = h("details", { "data-k": key }, h("summary", { "data-fk": `sum:${key}` }, summary), ...kids);
  d.open = !!c.open.get(key);
  d.addEventListener("toggle", () => c.open.set(key, d.open));
  return d;
}

function table(t) {
  return h("div", { class: "pj-tablewrap" }, h("table", { class: "t pj-table" },
    h("thead", null, h("tr", null, t.head.map(x => h("th", null, x)))),
    h("tbody", null, t.rows.map(r => h("tr", null, r.map((x, i) => h(i ? "td" : "th", { class: i ? "num" : "" }, x)))))));
}

function chartBox(c) {
  return c.chartEl || (c.chartEl = h("div", { class: "pj-chart", "data-fk": "chart" }));
}

function growthBody(c, g) {
  return [chartBox(c), h("p", { class: "tiny muted" }, g.note), ...(g.notes || []).map(n => h("p", { class: "tiny muted" }, n)),
    cardDetails(c, "bymonth", g.table.title, [table(g.table)])];
}

async function drawChart(c, g) {
  if (!g) return;
  const sig = JSON.stringify(g);
  if (c.growthSig === sig) return;
  c.growthSig = sig;
  const box = chartBox(c);
  const ob = await import("./orderbook.js");
  if (c.growthSig !== sig) return;
  const C = ob.palette();
  const style = { withdraw_mid: { color: C.blue, width: 2 }, reinvest_mid: { color: C.gold, width: 2, dash: "5 4" },
    reinvest_low: { color: C.down, width: 1 } };
  const money = v => (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 0 });
  ob.chart(box, { n: 13, label: g.aria,
    panes: [{ h: 250, yfmt: money, series: g.series.map(s => ({ type: "line", y: s.y, ...(style[s.id] || {}) })),
      ref: g.cap ? { value: g.cap.value, name: g.cap.label } : undefined }],
    xlab: i => [g.months[i], ""], tip: i => h("div", null, g.tips[i]) });
}

function growthPart(c, d) {
  const g = c.growth || d.growth;
  if (!g) return null;
  const hint = h("span", { class: "tiny muted pj-starthint" });
  const input = h("input", { type: "number", min: "1", step: "any", value: c.start ?? Math.round(g.start), "data-fk": "start",
    "aria-label": g.start_input.label, tip: g.start_input.tip,
    oninput: debounce(async e => {
      const v = e.target.value, n = ++c.gseq;
      try {
        const out = await api(`businesses/${c.bid}/projection/growth?start=${encodeURIComponent(v)}`);
        if (n !== c.gseq || CARD[c.bid] !== c) return;
        c.start = v; c.growth = out.growth; c.growthFor = c.data && c.data.sig;
        const live = c.el.querySelector(".pj-growth");
        if (live && out.growth) {
          live.querySelector(".pj-starthint").textContent = "";
          live.querySelector(".pj-glabel").textContent = out.growth.label;
          const body = live.querySelector(".pj-gbody"), a = document.activeElement;
          const fk = a && body.contains(a) ? (a.closest("[data-fk]") || {}).dataset?.fk : null;
          body.replaceChildren(...growthBody(c, out.growth));
          if (fk) { const t = body.querySelector(`[data-fk="${CSS.escape(fk)}"]`); if (t) t.focus({ preventScroll: true }); }
        }
        await drawChart(c, out.growth);
      } catch (err) {
        if (n !== c.gseq) return;
        const live = c.el.querySelector(".pj-starthint");
        if (live) live.textContent = String((err && err.message) || err);
      }
    }, 600) });
  return h("div", { class: "pj-growth" },
    h("div", { class: "row spread" }, h("b", { class: "pj-glabel" }, g.label),
      h("label", { class: "small dim pj-start" }, g.start_input.label, " ", input, hint)),
    h("div", { class: "pj-gbody" }, ...growthBody(c, g)));
}

function render(c) {
  const d = c.data, el = c.el;
  const a = document.activeElement;
  const fk = a && el.contains(a) ? (a.closest("[data-fk]") || {}).dataset?.fk : null;
  const typed = drafts(el);
  el.removeAttribute("aria-busy");
  el.classList.toggle("pj-dim", !!d.dim);
  const kids = [];
  const title = h("h3", { tabindex: "-1", "data-fk": "title" }, d.title,
    d.run && d.run.status === "running" ? h("span", { class: "livedot", title: d.run.label }) : null);
  let inc = null;
  if (d.include) {
    inc = sw(d.include.label, d.include.on, on => saveCard(c, { excluded: !on }).catch(() => {}), d.include.tip);
    inc.querySelector("input").dataset.fk = "include";
  }
  kids.push(h("div", { class: "pj-chead" }, title, h("span", { class: "badge pj-badge" }, d.badge), inc));
  const parts = String(d.status_line || "").split("{ago}");
  kids.push(h("p", { class: "pj-status small" }, parts[0], parts.length > 1 && d.status_at ? liveAgo(d.status_at, { fine: false }) : null, parts.slice(1).join("")));
  if (d.run) kids.push(d.run.status === "running"
    ? h("p", { class: "small pj-runline" }, h("span", { class: "livedot", title: d.run.label }), " ", d.run.label, " · ", liveAgo(d.run.since, { fine: false }))
    : h("p", { class: "small muted pj-runline" }, d.run.label));
  if (d.include && d.include.by_line) kids.push(h("p", { class: "small dim" }, d.include.by_line));
  if (d.group_line) kids.push(h("p", { class: "small dim" }, d.group_line));
  if (d.error) kids.push(h("div", { class: "banner error" }, h("div", { class: "grow" }, h("b", null, d.error.title), h("pre", { class: "pj-pre" }, d.error.text))));
  else if (d.held) kids.push(h("p", { class: "small pj-held" }, d.held));
  if ((d.tiles || []).length) kids.push(h("div", { class: "grid g4 pj-tiles" }, d.tiles.map(tile)));
  if ((d.lines || []).length) kids.push(h("div", { class: "pj-lines" }, d.lines.map(t => h("p", { class: "small" }, t))));
  if (d.unplaced) kids.push(h("p", { class: "small pj-unplaced" }, d.unplaced));
  if (d.budget_line) kids.push(h("p", { class: "small pj-budget" }, d.budget_line));
  const r = d.robot;
  if (r) {
    kids.push(h("div", { class: "pj-robot" }, h("h4", null, r.title), h("p", null, r.summary),
      h("p", { class: "small dim" }, h("b", null, r.confidence.label), ` — ${r.confidence.why}`),
      h("p", { class: "small dim" }, h("b", null, r.trend.label), ` — ${r.trend.why}`),
      r.fees ? h("p", { class: "small dim" }, r.fees) : null,
      r.flag ? h("div", { class: "banner warn" }, r.flag) : null,
      ...(r.warnings || []).map(w => h("div", { class: "banner warn small" }, w)),
      ...["assumptions", "caveats", "sources"].filter(k => (r[k] || []).length).map(k =>
        cardDetails(c, k, r.lists[k], [h("ul", { class: "small pj-list" }, r[k].map(x => h("li", null, x)))]))));
  }
  const gp = growthPart(c, d);
  if (gp) kids.push(gp);
  if (d.table) kids.push(cardDetails(c, "all", d.table.title, [table(d.table)]));
  if (d.p34) kids.push(cardDetails(c, "p34", d.p34.title, [
    h("p", { class: "tiny muted" }, d.p34.label), d.p34.words ? h("p", { class: "small" }, d.p34.words) : null,
    h("div", { class: "grid g3 pj-tiles" }, d.p34.rows.map(tile)),
    ...d.p34.facts.map(t => h("p", { class: "small dim" }, t)),
    d.p34.spark && d.p34.spark.series.length > 1 ? miniSpark(d.p34.spark.series, { label: d.p34.spark.label, w: 220, h: 36 }) : null]));
  if (d.history && d.history.rows.length) kids.push(cardDetails(c, "history", d.history.title, [
    d.history.spark.series.length > 1 ? miniSpark(d.history.spark.series, { label: d.history.spark.label, w: 220, h: 36 }) : null,
    h("ul", { class: "small pj-list" }, d.history.rows.map(x => h("li", null, liveAgo(x.at, { fine: false }), ` · ${x.by} · ${x.value}`,
      x.steer ? h("span", { class: "dim" }, ` — “${x.steer}”`) : null)))]));
  if (d.cadence || d.evaluate) kids.push(controls(c, d));
  el.replaceChildren(...kids.filter(Boolean));
  restoreDrafts(el, typed);
  if (d.growth || c.growth) drawChart(c, c.growth || d.growth);
  if (fk) {
    const t = el.querySelector(`[data-fk="${CSS.escape(fk)}"]`);
    const to = fk === "chart" && t ? t.querySelector(".xc-scroll") : t;
    if (to) to.focus({ preventScroll: true });
  }
}

function controls(c, d) {
  const out = h("div", { class: "pj-controls" });
  if (d.cadence) {
    const sel = h("select", { "aria-label": d.cadence.label, "data-fk": "cadence", tip: d.cadence.tip },
      d.cadence.options.map(o => h("option", { value: o.value, disabled: !!o.disabled, title: o.disabled || null }, o.label)));
    sel.value = d.cadence.value;
    let saving = false;
    sel.addEventListener("change", async () => {
      sel._typed = false;
      if (saving) { sel.value = d.cadence.value; return; }
      const v = sel.value;
      saving = true;
      sel.setAttribute("aria-busy", "true");
      try { await saveCard(c, { cadence: v }); } catch { sel.value = d.cadence.value; } finally {
        saving = false;
        sel.removeAttribute("aria-busy");
      }
    });
    out.appendChild(h("div", { class: "pj-cadence" }, h("label", { class: "small" }, h("b", null, d.cadence.label), " ", sel),
      h("span", { class: "tiny muted" }, d.cadence.line)));
  }
  if (d.evaluate) {
    const ev = d.evaluate;
    const ta = h("textarea", { rows: 2, placeholder: ev.placeholder, "aria-label": ev.steer_label, "data-draft": ev.draft_key, "data-fk": "steer" });
    const btn = h("button", { class: "btn sm primary pj-eval", disabled: !!ev.disabled, tip: ev.disabled || null, "data-fk": "evaluate",
      onclick: busy(async () => {
        const out = await api(`businesses/${c.bid}/projection/evaluate`, { body: { steer: ta.value.trim() || undefined } });
        ta.value = "";
        toast(out.said, "success");
        if (out.run_id) openRun(out.run_id);
        refresh(c);
      }) }, ev.label);
    out.appendChild(h("div", { class: "pj-ask" }, ta, h("div", { class: "row pj-askrow" }, btn,
      h("span", { class: "tiny muted" }, ev.cost_label), h("span", { class: "tiny muted" }, ev.today_label))));
  }
  return out;
}

async function saveCard(c, body) {
  try {
    const out = await api(`businesses/${c.bid}/projection/settings`, { body });
    toast(out.said, "success");
    if (CARD[c.bid] === c) { c.data = out.view; render(c); }
  } catch (e) {
    failed(e);
    if (CARD[c.bid] === c) render(c);
    throw e;
  }
}
