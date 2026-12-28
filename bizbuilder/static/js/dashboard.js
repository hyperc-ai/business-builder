import { h, api, liveAgo, stat, statSpark, miniSpark, patchChildren, applyTip, debounce } from "./core.js";
import { G } from "./app.js";
import { nested, alpha } from "./treemap.js";

const OPEN = new Map();
const HEADER = 22;
const GAP = 4;
const PAD = 2;
const PHONE = typeof matchMedia === "function" ? matchMedia("(max-width: 760px)") : null;
const phone = () => !!(PHONE && PHONE.matches);
let seq = 0;

if (PHONE) {
  const again = () => { if (G.view && G.view.home) G.view.redraw(); };
  if (PHONE.addEventListener) PHONE.addEventListener("change", again); else if (PHONE.addListener) PHONE.addListener(again);
}

export async function loadDashboard() {
  const n = ++seq;
  let data;
  try { data = await api("dashboard"); } catch { return; }
  if (n !== seq) return;
  G.dashboard = { m: { drawDashboard, loadDashboard }, data };
  if (G.view && G.view.home) G.view.redraw();
}

function details(key, summary, kids, cls = "") {
  const d = h("details", { class: `dsh-details ${cls}`.trim(), "data-dk": key }, h("summary", null, summary), ...kids);
  d.open = !!OPEN.get(key);
  d.addEventListener("toggle", () => OPEN.set(key, d.open));
  return d;
}

function tile(t) {
  const spark = t.series && t.series.length > 1;
  const s = spark ? statSpark(t) : stat(t.label, t.value, t.sub);
  s.classList.add("dsh-tile");
  if (t.id) s.dataset.tile = t.id;
  if (t.tip && !spark) applyTip(s, t.tip);
  return s;
}

function tiles(list, cls = "") {
  return h("div", { class: `dsh-tiles ${cls}`.trim(), "data-n": String(list.length) }, list.map(tile));
}

const FIT = typeof ResizeObserver === "function" ? new ResizeObserver(entries => {
  for (const e of entries) {
    if (!e.target.isConnected) { FIT.unobserve(e.target); continue; }
    fitTable(e.target);
  }
}) : null;

function fitTable(wrap) {
  const w = wrap.clientWidth;
  if (!w || w === wrap._fw) return;
  wrap._fw = w;
  wrap.classList.remove("dsh-stack");
  if (wrap.scrollWidth > w + 1) wrap.classList.add("dsh-stack");
}

function table(label, cols, rows, cls) {
  const wrap = h("div", { class: "dsh-tablewrap", role: "region", "aria-label": label, tabindex: "0" },
    h("table", { class: `t dsh-t ${cls}` },
      h("thead", null, h("tr", null, cols.map(c => h("th", { scope: "col", class: c.num ? "num" : null, "data-col": c.k }, c.head)))),
      h("tbody", null, rows)));
  if (FIT) FIT.observe(wrap);
  return wrap;
}

const cell = (kids, tip = null) => ({ kids, tip });

function row(attrs, cols, cells) {
  return h("tr", attrs, cols.map((c, i) => {
    const x = cells[c.k] || {};
    const cls = [i === 0 ? "dsh-first" : "", c.num ? "num" : "", c.kf ? "dsh-kf" : "", c.wide ? "dsh-wide" : ""];
    return h("td", { class: cls.filter(Boolean).join(" ") || null, "data-label": i === 0 ? null : c.head,
      "data-col": c.k, tip: x.tip || null }, h("div", { class: "dsh-v" }, x.kids));
  }));
}

const sub = text => text ? h("div", { class: "tiny muted" }, text) : null;
const notesEl = (key, label, notes) => details(key, label, [h("ul", { class: "dsh-notes tiny muted" }, notes.map(n => h("li", null, n)))]);
const errorParts = d => [{ key: "head", sig: d.title, make: () => h("h3", null, d.title) },
  { key: "err", sig: d.text || "", make: () => h("p", { class: "small dsh-error", role: "status" }, d.text || "") }];
const C = (k, head, o = {}) => ({ k, head, ...o });
const names = r => (r.names || []).length > 1 ? r.names.map(n => h("div", null, h("b", null, n))) : h("b", null, r.label);

function marketsTable(m) {
  const c = m.columns.markets;
  const cols = [C("market", c.market), C("capital", c.capital, { num: 1, kf: 1 }), C("live", c.live, { num: 1 }),
    C("sell_through", c.sell_through, { num: 1, wide: 1 }), C("slow", c.slow), C("earned", c.earned, { num: 1 }),
    C("ret", c.ret, { num: 1, wide: 1 }), C("costs", c.costs, { num: 1 }), C("net", c.net, { num: 1 })];
  return table(m.markets_label, cols, m.markets.map(r => row({ "data-key": r.key }, cols, {
    market: cell(names(r), r.tip),
    capital: cell(r.capital_label),
    live: cell(String(r.live)),
    sell_through: cell([r.sell_through_label, sub(r.live ? r.lines_label : "")]),
    slow: cell([r.slow_label, sub(r.slow_sub)], r.slow_tip),
    earned: cell(r.earned_label),
    ret: cell([r.ret_label, sub(r.annual_label && r.annual_label !== "—" ? r.annual_label : "")]),
    costs: cell(r.costs_label),
    net: cell(r.net_label),
  })), "dsh-mt");
}

function batchesTable(m) {
  const c = m.columns.batches;
  const cols = [C("portfolio", c.portfolio), C("market", c.market), C("cost", c.cost, { num: 1 }),
    C("sell_through", c.sell_through, { num: 1, kf: 1 }), C("pnl", c.pnl, { num: 1 }), C("ret", c.ret, { num: 1 }),
    C("status", c.status, { wide: 1 })];
  return table(m.batches_label, cols, m.batches.map(b => row({ "data-id": b.id, class: b.slow ? "dsh-slow" : null }, cols, {
    portfolio: cell([h("a", { href: b.href, "aria-label": b.label }, b.title),
      h("div", { class: "tiny muted" }, `${b.placed_prefix} `, liveAgo(b.placed_at, { fine: false }))], b.tip),
    sell_through: cell([b.sell_through_label, b.curve && b.curve.length > 1
      ? miniSpark(b.curve, { w: 84, h: 20, label: b.curve_label, cls: "dsh-curve" }) : null, sub(b.lines_label)]),
    market: cell(b.market_label, b.market_tip),
    cost: cell(b.cost_label),
    pnl: cell(b.pnl_label),
    ret: cell([b.ret_label, sub(b.annual_label)]),
    status: cell([b.status_label, b.slow_label ? h("div", { class: "tiny dsh-slowtext" }, b.slow_label) : null,
      b.no_money_label ? h("div", { class: "tiny muted dsh-nomoney" }, b.no_money_label) : null]),
  })), "dsh-bt");
}

function positionsTable(m) {
  const c = m.columns.positions;
  const cols = [C("position", c.position), C("market", c.market), C("portfolio", c.portfolio), C("cost", c.cost, { num: 1 }),
    C("pnl", c.pnl, { num: 1, kf: 1 }), C("ret", c.ret, { num: 1 }), C("age", c.age, { num: 1 }), C("status", c.status)];
  return table(m.positions_label, cols, m.positions.map(p => row({ "data-id": p.id, class: p.slow ? "dsh-slow" : null }, cols, {
    position: cell(h("span", { class: "dsh-key", tip: p.key }, p.key_short)),
    pnl: cell(p.pnl_label),
    market: cell(p.market_label, p.market_tip),
    portfolio: cell(h("a", { href: p.href }, p.portfolio_label)),
    cost: cell(p.cost_label),
    ret: cell(p.ret_label),
    age: cell(p.age_label),
    status: cell([p.status_label, p.slow_label ? h("span", { class: "tiny dsh-slowtext", tip: p.slow_tip || null }, ` · ${p.slow_label}`) : null,
      p.no_money_label ? h("div", { class: "tiny muted dsh-nomoney" }, p.no_money_label) : null]),
  })), "dsh-pt");
}

function funnelEl(f) {
  return h("div", { class: "dsh-funnel" }, h("div", { class: "tiny muted dsh-label" }, f.label),
    h("ol", { class: "dsh-steps", "data-n": String(f.rows.length) }, f.rows.map(r => h("li", { class: "dsh-step", "data-step": r.id }, stat(r.label, r.value, r.sub)))));
}

const trendsEl = (m, text = m.trends.label) => h("p", { class: "tiny muted dsh-trends" }, text);

function marketsEl(m) {
  return h("div", { class: "dsh-sect" }, h("div", { class: "tiny muted dsh-label" }, m.markets_label),
    m.state === "live" ? marketsTable(m)
      : h("ul", { class: "dsh-lines small", role: "list" }, m.markets.map(r => h("li", { tip: r.tip }, r.line))));
}

function drawMoney(el, m, notesLabel, ph) {
  if (m.state === "error") { patchChildren(el, errorParts(m)); return; }
  const main = m.tiles.filter(t => t.group !== "cfo"), cfo = m.tiles.filter(t => t.group === "cfo");
  const lead = ph ? main.filter(t => t.lead).slice(0, 4) : main;
  const rest = ph ? main.filter(t => !lead.includes(t)) : [];
  const sparks = list => list.some(t => t.series && t.series.length > 1);
  const capHere = !!(m.trends && m.trends.label) && (!ph || sparks(lead) || !sparks(rest));
  const parts = [
    { key: "head", sig: m.title, make: () => h("h3", null, m.title) },
    { key: "headline", sig: m.headline, make: () => h("p", { class: "dsh-headline" }, m.headline) }];
  if (!ph) parts.push({ key: "text", sig: m.text, make: () => h("p", { class: "small dim dsh-text" }, m.text) });
  parts.push({ key: "tiles", sig: JSON.stringify([ph, lead]), make: () => tiles(lead, ph ? "dsh-compact" : "") });
  const cap = ph ? (m.trends.short || m.trends.label) : m.trends.label;
  if (capHere) parts.push({ key: "trends", sig: cap, make: () => trendsEl(m, cap) });
  const kids = () => {
    const out = [];
    if (ph && m.text) out.push(h("p", { class: "small dim dsh-text" }, m.text));
    if (rest.length) out.push(tiles(rest));
    if (ph && m.trends && m.trends.label && (!capHere || cap !== m.trends.label)) out.push(trendsEl(m));
    if (cfo.length) out.push(h("div", { class: "dsh-cfo" }, h("div", { class: "tiny muted dsh-label" }, m.cfo_label), tiles(cfo)));
    if (m.markets.length) out.push(marketsEl(m));
    if (m.funnel && m.funnel.rows.length) out.push(funnelEl(m.funnel));
    if (m.batches.length) out.push(details("money:batches", m.batches_label, [batchesTable(m)], "dsh-list dsh-batches"));
    if (m.positions.length) out.push(details("money:positions", m.positions_label, [positionsTable(m)], "dsh-list dsh-positions"));
    if (m.notes.length) out.push(notesEl("money:notes", notesLabel, m.notes));
    return out;
  };
  const sig = JSON.stringify([ph, m.text, rest, cfo, m.cfo_label, m.trends && m.trends.label, m.markets, m.columns,
    m.markets_label, m.funnel, m.batches, m.batches_label, m.positions, m.positions_label, notesLabel, m.notes]);
  parts.push(ph && m.more_label
    ? { key: "more", sig: JSON.stringify([sig, m.more_label]), make: () => details("money:more", m.more_label, kids(), "dsh-more") }
    : { key: "rest", sig, make: () => h("div", { class: "dsh-rest" }, kids()) });
  patchChildren(el, parts);
}

const px = r => ({ left: `${r.x}px`, top: `${r.y}px`, width: `${Math.max(0, r.w)}px`, height: `${Math.max(0, r.h)}px` });

const labelled = r => r.w >= 56 && r.h >= 40;
const TALL = 62;

function tileBox(t, r, alone) {
  const a = alpha(t.change);
  const bg = t.direction === "up" ? `color-mix(in srgb, var(--green) ${a}%, var(--bg))`
    : t.direction === "down" ? `color-mix(in srgb, var(--red) ${a}%, var(--bg))` : null;
  const big = labelled(r), tall = big && r.h >= TALL;
  let words = null;
  if (big && alone) words = [h("span", { class: "dsh-tc dsh-tc1" }, t.change_short), h("span", { class: "dsh-tv" }, t.options_label)];
  else if (big) words = [h("span", { class: "dsh-tn" }, t.label), tall || r.w < 140
    ? h("span", { class: "dsh-tv" }, t.value_label)
    : h("span", { class: "dsh-tvc" }, h("span", { class: "dsh-tv" }, t.value_label), h("span", { class: "dsh-tc" }, t.change_short)),
  tall ? h("span", { class: "dsh-tc" }, t.change_short) : null];
  const link = h("a", { class: "dsh-tl", href: t.href, "aria-label": t.aria, "data-key": t.key, "data-words": big ? "1" : null }, words);
  const box = h("div", { class: `dsh-box dsh-${t.direction}`, role: "listitem", style: { ...px(r), ...(bg ? { background: bg } : {}) } }, link);
  applyTip(box, t.tip);
  return box;
}

export const PHONE_MAP = { many: 0.7, two: 0.6, one: 0.5 };
export const mapHeight = (w, ph, books = 3) => Math.round(ph
  ? Math.max(150, Math.min(520, w * (books >= 3 ? PHONE_MAP.many : books === 2 ? PHONE_MAP.two : PHONE_MAP.one)))
  : Math.max(260, Math.min(420, w * 0.38)));

function layoutMap(box) {
  const w = Math.floor(box.clientWidth), ph = phone();
  if (!w || box._w === `${w}:${ph}`) return;
  box._w = `${w}:${ph}`;
  const groups = box._groups || [];
  const H = mapHeight(w, ph, groups.reduce((n, g) => n + g.tiles.length, 0));
  box.style.height = `${H}px`;
  const byKey = new Map(groups.map(g => [g.key, g]));
  const lay = nested(groups.map(g => ({ key: g.key, tiles: g.tiles.map(t => ({ key: t.key, value: t.area ?? t.value })) })),
    { x: 0, y: 0, w, h: H }, { header: HEADER, pad: PAD, gap: GAP, minGroup: { w: 80 + 2 * PAD, h: HEADER + 40 + PAD } });
  const small = box._small;
  const act = document.activeElement;
  const focused = box.contains(act) ? ["map", act.dataset.key] : small && small.contains(act) ? ["small", act.dataset.key] : null;
  const kids = [], order = [], alone = [];
  for (const L of lay) {
    const g = byKey.get(L.key), tl = new Map(g.tiles.map(t => [t.key, t]));
    const head = L.header ? h("div", { class: "dsh-gh" }, h("span", { class: "dsh-gl" }, g.short || g.label), h("span", { class: "dsh-gv" }, g.value_label)) : null;
    kids.push(h("div", { class: "dsh-grp", "aria-hidden": "true", "data-key": g.key, style: px(L) }, head));
    for (const r of L.tiles) {
      const t = tl.get(r.key), one = g.tiles.length === 1 && !!head;
      const tb = tileBox(t, r, one);
      kids.push(tb);
      if (one && labelled(r)) alone.push({ head, tb, t, r });
      order.push({ t, r });
    }
  }
  box.replaceChildren(...kids);
  for (const x of alone) {
    const gl = x.head.querySelector(".dsh-gl");
    if (gl.scrollWidth <= gl.clientWidth + 1) continue;
    x.head.querySelector(".dsh-gv").remove();
    const link = x.tb.querySelector("a.dsh-tl");
    link.prepend(h("span", { class: "dsh-tv dsh-tv1" }, x.t.value_label));
    if (x.r.h < TALL) link.querySelector(":scope > .dsh-tv:last-child").remove();
  }
  const cut = new Set([...box.querySelectorAll("a.dsh-tl > .dsh-tn")].filter(n => n.scrollWidth > n.clientWidth + 1)
    .map(n => { n.parentElement.dataset.cut = "1"; return n.parentElement.dataset.key; }));
  const tiny = order.filter(x => !labelled(x.r) || cut.has(x.t.key)).map(x => x.t);
  if (small) small.replaceChildren(...(tiny.length ? [h("span", null, box._smallLabel || ""),
    h("ul", { class: "dsh-smalllist", role: "list" }, tiny.map(t => h("li", null,
      h("a", { href: t.href, "aria-label": t.aria, "data-key": t.key }, t.line))))] : []));
  if (focused) {
    const root = focused[0] === "map" ? box : small;
    const a = [...root.querySelectorAll("a[data-key]")].find(x => x.dataset.key === focused[1]);
    if (a) a.focus({ preventScroll: true });
  }
}

function mapBox() {
  const box = h("div", { class: "dsh-map", role: "list" });
  const ro = new ResizeObserver(debounce(() => {
    if (!box.isConnected) { ro.disconnect(); return; }
    layoutMap(box);
  }, 120));
  ro.observe(box);
  return box;
}

function legendEl(lg) {
  return h("ul", { class: "dsh-legend tiny", role: "list" }, ["up", "down", "flat", "new"].map(k =>
    h("li", null, h("span", { class: `dsh-sw dsh-${k}`, "aria-hidden": "true" }), lg[k])));
}

function drawMap(el, mp, notesLabel, ph) {
  if (mp.state === "error") { patchChildren(el, errorParts(mp)); return; }
  const parts = [
    { key: "head", sig: JSON.stringify([mp.title, mp.label]), make: () => h("div", { class: "dsh-phead" }, h("h3", null, mp.title),
      h("p", { class: "small dim dsh-headline" }, mp.label)) }];
  const legend = mp.groups.length > 0;
  if (legend) {
    parts.push({ key: "box", sig: "", make: mapBox });
    parts.push({ key: "small", sig: "", make: () => h("div", { class: "dsh-small tiny muted" }) });
    if (!ph) parts.push({ key: "legend", sig: JSON.stringify(mp.legend), make: () => legendEl(mp.legend) });
  } else if (mp.empty) parts.push({ key: "empty", sig: mp.empty, make: () => h("p", { class: "small dim dsh-empty" }, mp.empty) });
  if (mp.left_line) parts.push({ key: "left", sig: mp.left_line, make: () => h("p", { class: "tiny muted dsh-left" }, mp.left_line) });
  if (ph && legend) {
    parts.push({ key: "pmore", sig: JSON.stringify([mp.more_label, notesLabel, mp.legend, mp.notes]),
      make: () => details("map:more", mp.more_label || notesLabel, [legendEl(mp.legend),
        mp.notes.length ? h("ul", { class: "dsh-notes tiny muted" }, mp.notes.map(n => h("li", null, n))) : null], "dsh-more dsh-mapmore") });
  } else if (mp.notes.length) parts.push({ key: "notes", sig: JSON.stringify([notesLabel, mp.notes]), make: () => notesEl("map:notes", notesLabel, mp.notes) });
  patchChildren(el, parts);
  const box = el.querySelector(":scope > .dsh-map");
  if (!box) return;
  const data = JSON.stringify([mp.groups, mp.small_label]);
  if (box._data !== data) { box._data = data; box._groups = mp.groups; box._w = 0; }
  box._small = el.querySelector(":scope > .dsh-small");
  box._smallLabel = mp.small_label || "";
  box.setAttribute("aria-label", mp.label);
  if (box.isConnected) layoutMap(box);
}

function accMarkets(a) {
  const c = a.columns.markets;
  const cols = [C("market", c.market), C("n", c.n, { wide: 1 }), C("predicted", c.predicted, { num: 1 }),
    C("outcome", c.outcome, { num: 1 }), C("ratio", c.ratio, { num: 1, kf: 1 }), C("status", c.status)];
  return table(a.markets_label, cols, a.markets.map(m => row({ "data-key": m.key }, cols, {
    market: cell(names(m), m.tip),
    ratio: cell(m.ratio_label), n: cell(m.n_label),
    predicted: cell(m.predicted_label), outcome: cell(m.outcome_label), status: cell(m.status_label),
  })), "dsh-am");
}

function accPortfolios(a) {
  const c = a.columns.portfolios;
  const cols = [C("portfolio", c.portfolio), C("market", c.market), C("capital", c.capital, { num: 1 }),
    C("predicted", c.predicted, { num: 1 }), C("outcome", c.outcome, { num: 1 }), C("ratio", c.ratio, { num: 1, kf: 1 }),
    C("status", c.status, { wide: 1 }), C("basis", c.basis, { wide: 1 })];
  return table(a.portfolios_label, cols, a.portfolios.map(p => row({ "data-id": p.id }, cols, {
    portfolio: cell(h("a", { href: p.href }, p.label), p.tip), ratio: cell(p.ratio_label),
    market: cell(p.market, p.market_tip), capital: cell(p.capital_label), predicted: cell(p.predicted_label),
    outcome: cell(p.outcome_label), status: cell(p.status_label),
    basis: cell([p.basis_label, ...(p.flags || []).map(f => [" ", h("span", { class: "chip dsh-flag", tip: f.tip }, f.label)])], p.basis_tip),
  })), "dsh-ap");
}

function drawAccuracy(el, a, notesLabel, ph) {
  if (a.state === "error") { patchChildren(el, errorParts(a)); return; }
  const parts = [
    { key: "head", sig: a.title, make: () => h("h3", null, a.title) },
    { key: "headline", sig: a.headline, make: () => h("p", { class: "dsh-headline" }, a.headline) }];
  const all = a.state !== "none" ? a.tiles : [];
  const lead = ph ? all.filter(t => t.lead).slice(0, 2) : all;
  const rest = ph ? all.filter(t => !lead.includes(t)) : [];
  if (lead.length) parts.push({ key: "tiles", sig: JSON.stringify([ph, lead]), make: () => tiles(lead, ph ? "dsh-compact" : "") });
  const kids = () => {
    const out = [];
    if (rest.length) out.push(tiles(rest));
    if (a.markets.length && a.state !== "none") out.push(h("div", { class: "dsh-sect" },
      h("div", { class: "tiny muted dsh-label" }, a.markets_label), accMarkets(a)));
    if (a.trend && a.trend.label && a.state !== "none") out.push(h("p", { class: "tiny muted dsh-trends" }, a.trend.label));
    if (a.portfolios.length) out.push(details("acc:portfolios", a.portfolios_label, [accPortfolios(a)], "dsh-list dsh-portfolios"));
    if (a.notes.length) out.push(notesEl("acc:notes", notesLabel, a.notes));
    return out;
  };
  const sig = JSON.stringify([ph, rest, a.state, a.markets, a.columns, a.markets_label, a.trend && a.trend.label,
    a.portfolios, a.portfolios_label, notesLabel, a.notes]);
  parts.push(ph && a.more_label
    ? { key: "more", sig: JSON.stringify([sig, a.more_label]), make: () => details("acc:more", a.more_label, kids(), "dsh-more") }
    : { key: "rest", sig, make: () => h("div", { class: "dsh-rest" }, kids()) });
  patchChildren(el, parts);
}

export function drawDashboard(el, d) {
  if (!el || !d) return;
  const ph = phone();
  el.setAttribute("aria-label", d.aria || d.title);
  el.classList.toggle("dsh-phone", ph);
  patchChildren(el, [
    { key: "money", sig: "", make: () => h("div", { class: "dsh-part dsh-money", "data-part": "money" }) },
    { key: "map", sig: "", make: () => h("div", { class: "dsh-part dsh-mappart", "data-part": "map" }) },
    { key: "accuracy", sig: "", make: () => h("div", { class: "dsh-part dsh-acc", "data-part": "accuracy" }) }]);
  drawMoney(el.querySelector(":scope > [data-k=money]"), d.money, d.notes_label, ph);
  drawMap(el.querySelector(":scope > [data-k=map]"), d.map, d.notes_label, ph);
  drawAccuracy(el.querySelector(":scope > [data-k=accuracy]"), d.accuracy, d.notes_label, ph);
}
