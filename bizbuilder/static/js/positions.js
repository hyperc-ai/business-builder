import { api, h, toast, busy, guard, confirmAction, when, num, int, isNum, usd, signedUsd, debounce, onBus, onLeave,
  redrawWhenFree, PAGE, stale, showTip, liveUntil, setText } from "./core.js";
import { unplacedLine } from "./shadow.js";
import { sheet } from "./sheet.js";
import { waitingPanel } from "./alerts.js";

const CSS_V = "2";
export function stylesheet() {
  sheet("positions", CSS_V);
}

const PANELS = new Map();
const SECTIONS = new Map();
const LOADED = new Map();
const HOLDS = new Map();
const PLOTS = new Set();
const PAGE_N = 50;

const qty = q => (isNum(q) && Number.isInteger(q) ? int(q) : num(q));
const pct = f => {
  if (!isNum(f)) return null;
  const a = Math.abs(f) * 100, t = a >= 9.95 ? String(Math.round(a)) : a.toFixed(1).replace(/\.0$/, "");
  return `${f < 0 && Number(t) > 0 ? "−" : ""}${t}%`;
};
const money = (v, cur = "USD", signed = false) => {
  if (!isNum(v)) return null;
  const d = Math.abs(v) >= 1000 ? 0 : 2;
  if (cur === "USD") return signed ? signedUsd(v, d) : usd(v, d);
  return `${signed && v > 0 ? "+" : ""}${v < 0 ? "−" : ""}${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })} ${cur}`;
};
function fill(tpl, vals, unknown) {
  return String(tpl || "").replace(/\{(\w+)\}/g, (m, k) => {
    const v = (vals || {})[k];
    if (v === undefined || v === null) return unknown;
    if (typeof v === "object") {
      if ("usd" in v) return money(v.usd) ?? unknown;
      if ("signed" in v) return money(v.signed, "USD", true) ?? unknown;
      if ("pct" in v) return pct(v.pct) ?? unknown;
      return unknown;
    }
    return typeof v === "number" ? int(v) : String(v);
  });
}

function info(label, tip, W) {
  if (!tip) return null;
  const b = h("button", { type: "button", class: "ps-i", "aria-label": fill(W.info_aria, { label, tip }, ""), "data-tip": tip,
    title: tip, onclick: e => { e.preventDefault(); e.stopPropagation(); showTip(b, tip); } }, "i");
  return b;
}

export async function renderPositions(box, b, V) {
  stylesheet();
  const nav = PAGE.nav;
  const v = await api(`positions/book?business=${encodeURIComponent(b.id)}`);
  if (stale(nav)) return;
  const params = V && V.params;
  const pos = params && params.get("pos");
  if (pos) PLOTS.add(`${b.id}|${pos}`);
  const waiting = waitingPanel(b.id);
  if (waiting) box.appendChild(waiting);
  draw(box, v, { bid: b.id, scope: b.id, redraw: () => V && V.redraw && V.redraw(), focus: params && params.get("p"),
    closedOpen: !!params && params.get("show") === "all", plotPos: pos });
}

export async function renderPositionsPage(main, params) {
  stylesheet();
  const nav = PAGE.nav;
  const head = h("div", { class: "pagehead" });
  const root = h("div", { class: "ps-root" });
  const waiting = waitingPanel("");
  main.append(head, ...(waiting ? [waiting] : []), root);
  let bid = (params && params.get("b")) || "";
  const load = async () => {
    let v;
    try { v = await api(`positions/book${bid ? `?business=${encodeURIComponent(bid)}` : ""}`); }
    catch (e) {
      if (bid && e && e.status === 404) { bid = ""; window.history.replaceState(null, "", "#/positions"); return load(); }
      if (!root.childElementCount) throw e;
      return;
    }
    if (stale(nav)) return;
    const W = v.words;
    const list = v.businesses || [];
    const sel = list.length > 1 || bid ? h("select", { class: "ps-filter", "aria-label": W.filter_label, title: W.filter_tip,
      onchange: e => { bid = e.target.value; window.history.replaceState(null, "", bid ? `#/positions?b=${encodeURIComponent(bid)}` : "#/positions"); redraw(); } },
      h("option", { value: "" }, W.filter_all),
      list.map(x => h("option", { value: x.id, selected: x.id === bid ? true : null }, x.name))) : null;
    head.replaceChildren(h("div", { class: "grow" }, h("h1", null, W.title), h("p", { class: "sub" }, W.sub)),
      ...(sel ? [h("label", { class: "ps-filterl small" }, h("span", { class: "muted" }, W.filter_label), sel)] : []));
    root.replaceChildren();
    draw(root, v, { bid: bid || null, scope: bid || "*", global: true, redraw: () => redraw(),
      closedOpen: !!params && params.get("show") === "all" });
  };
  const redraw = redrawWhenFree(root, load);
  await load();
  if (stale(nav)) return;
  const later = debounce(redraw, 700);
  onLeave(onBus("state", ev => { if (["positions", "portfolios", "trades", "businesses"].includes(ev.text)) later(); }));
}

function draw(box, v, ctx) {
  const W = v.words;
  ctx.W = W;
  ctx.unknown = W.unknown;
  const recheck = (v.actions || []).find(a => a.op === "recheck");
  const sources = v.sources || [];
  box.appendChild(h("div", { class: "ps-head row spread" }, h("div", { class: "grow" },
    h("h3", { class: "ps-label" }, v.label), !ctx.global && W.sub_business ? h("p", { class: "small dim" }, W.sub_business) : null,
    v.text ? h("p", { class: "small dim" }, v.text) : null),
    sources.length ? null : recheckButton(recheck, ctx)));
  if ((v.metrics || []).length) box.appendChild(metrics(v.metrics, ctx));
  if (v.unplaced) box.appendChild(unplacedLine(v.unplaced, ctx));
  if (v.empty) box.appendChild(h("div", { class: "empty" }, h("b", null, v.empty.label), h("div", { class: "small dim" }, v.empty.text)));
  for (const s of v.sections || []) if (s.count) box.appendChild(section(s, ctx));
  if (v.holds && (v.holds.lists || []).length) box.appendChild(holdsBlock(v.holds, ctx, recheck));
  if (sources.length) box.appendChild(sourcesCard(sources, recheck, ctx));
  if (ctx.focus) {
    const el = box.querySelector(`.ps-card[data-tid="${CSS.escape(String(ctx.focus))}"]`);
    if (el) { el.classList.add("focus"); requestAnimationFrame(() => el.scrollIntoView({ block: "start" })); }
  }
}

function metrics(list, ctx) {
  return h("div", { class: "ps-tiles", role: "group", "aria-label": ctx.W.metrics_aria, "data-n": String(list.length) }, list.map(t => {
    const known = t.value !== null && t.value !== undefined;
    const value = !known ? t.unknown
      : t.kind === "money" ? money(t.value) : t.kind === "signed" ? money(t.value, "USD", true)
        : t.kind === "pct" ? pct(t.value) : int(t.value);
    const tone = t.kind === "signed" && known ? (t.value > 0 ? " pos" : t.value < 0 ? " neg" : "") : "";
    return h("div", { class: "ps-tile" + (known ? "" : " unknown"), "data-tile": t.id, title: t.tip },
      h("div", { class: "ps-tl" }, h("span", null, t.label), info(t.label, t.tip, ctx.W)),
      h("div", { class: "ps-tv" + tone }, value),
      t.sub ? h("div", { class: "ps-ts" }, fill(t.sub, t.values, ctx.unknown)) : null);
  }));
}

function section(s, ctx) {
  const k = `${ctx.scope}|${s.id}`;
  const list = h("div", { class: "ps-list" }, s.groups.map(g => card(g, ctx)));
  const more = moreButton(s, list, ctx, k);
  const head = [h("span", { class: "ps-sl" }, s.label), h("span", { class: "count quiet" }, int(s.count)), info(s.label, s.tip, ctx.W)];
  if (!s.collapsed) return h("section", { class: "ps-sec", "data-sec": s.id }, h("h3", { class: "ps-sh" }, head), list, more);
  const d = h("details", { class: "ps-sec", "data-sec": s.id }, h("summary", { class: "ps-sh" }, head), list, more);
  d.open = SECTIONS.has(k) ? SECTIONS.get(k) : !!ctx.closedOpen;
  d.addEventListener("toggle", () => SECTIONS.set(k, d.open));
  return d;
}

function moreButton(s, list, ctx, k) {
  if (!s.more) return null;
  const wrap = h("div", { class: "ps-more" });
  let shown = s.groups.length, left = s.more;
  const btn = h("button", { type: "button", class: "btn sm", title: ctx.W.more_tip, onclick: busy(async () => { await load(20); }) });
  const label = () => { setText(btn, fill(ctx.W.more, { n: Math.min(20, left) }, "")); };
  async function load(n) {
    const q = new URLSearchParams({ section: s.id, offset: String(shown), limit: String(n) });
    if (ctx.bid) q.set("business", ctx.bid);
    const r = await api(`positions/book/groups?${q}`);
    for (const g of r.groups) list.appendChild(card(g, ctx));
    shown += r.groups.length; left = r.more;
    LOADED.set(k, shown - s.groups.length);
    if (!left) wrap.remove(); else label();
  }
  label();
  wrap.appendChild(btn);
  const again = LOADED.get(k);
  if (again) guard(() => load(Math.min(100, again)))();
  return wrap;
}

function card(g, ctx) {
  const W = ctx.W, C = W.card;
  const tid = g.trade_id;
  const el = h("article", { class: `card ps-card ${g.tone || ""}`, "data-id": g.id, "data-tid": tid ?? null, "data-status": g.status });
  const title = g.href ? h("a", { class: "ps-title", href: g.href, title: C.open_card_tip }, g.title) : h("b", { class: "ps-title" }, g.title);
  el.appendChild(h("div", { class: "ps-chead" },
    h("span", { class: `ps-st ${g.tone || ""}`, title: g.status_tip }, g.status_label, info(g.status_label, g.status_tip, W)),
    title, g.subtitle ? h("span", { class: "ps-subt" }, g.subtitle) : null,
    ctx.global || g.business_id !== ctx.bid ? h("a", { class: "ps-biz", href: g.business_href, title: C.business_tip }, g.business_name) : null,
    g.portfolio_status_label ? h("span", { class: "ps-pst" }, g.portfolio_status_label) : null));
  el.appendChild(strip(g));
  el.appendChild(figures(g, ctx));
  const top = (g.content && g.content.top) || [];
  if (top.length) {
    el.appendChild(h("div", { class: "ps-content small" }, h("span", { class: "ps-fl" }, C.content), " ",
      top.map((x, i) => [i ? " · " : "", h("span", { class: "ps-item", title: x.key }, x.title), " ",
        h("span", { class: "muted" }, `×${qty(x.qty)}${isNum(x.cost) ? ` ${money(x.cost, g.currency)}` : ""}`)]),
      g.content.more ? h("span", { class: "muted" }, ` · ${g.content.more}`) : null));
  }
  if ((g.flags || []).length) {
    el.appendChild(h("div", { class: "ps-flags" }, g.flags.map(f => h("span", { class: `ps-flag ${f.tone || ""}`, title: f.tip }, f.label, info(f.label, f.tip, W)))));
  }
  el.appendChild(positionsPanel(g, ctx));
  return el;
}

function strip(g) {
  const t = g.timeline || {};
  const share = isNum(t.share) ? t.share : null;
  const at = share === null ? null : `${Math.round(share * 1000) / 10}%`;
  const bar = h("div", { class: "ps-bar" + (share === null ? " unknown" : "") },
    at ? h("i", { class: "ps-fill", style: { width: at } }) : null, at ? h("b", { class: "ps-now", style: { left: at } }) : null);
  const mid = t.countdown ? liveUntil(t.countdown, { prefix: t.countdown_prefix, done: t.countdown_done, precision: "m" })
    : t.note ? h("span", null, t.note) : null;
  return h("div", { class: "ps-strip", title: t.tip, role: "img", "aria-label": [t.left, mid ? mid.textContent : "", t.right].filter(Boolean).join(" · ") },
    bar, h("div", { class: "ps-sw small" }, h("span", { class: "ps-swl" }, t.left),
      mid ? h("span", { class: "ps-swm" }, mid) : null, h("span", { class: "ps-swr" }, t.right)));
}

function meter(share, cls) {
  return h("div", { class: `ps-meter ${cls}`, "aria-hidden": "true" },
    isNum(share) ? h("i", { style: { width: `${Math.max(0, Math.min(100, share * 100))}%` } }) : null);
}

function figures(g, ctx) {
  const C = ctx.W.card, u = ctx.unknown, cur = g.currency;
  const p = g.pnl || {};
  const fig = (cls, label, value, sub, tip, extra = null) => h("div", { class: `ps-fig ${cls}`, title: tip || null },
    h("div", { class: "ps-fl" }, label), h("div", { class: "ps-fv" + (value === null ? " unknown" : "") }, value ?? u), extra,
    sub ? h("div", { class: "ps-fs" }, sub) : null);
  const row = (label, v, tip) => h("div", { class: "ps-prow", title: tip || null }, h("span", { class: "ps-pl" }, label),
    h("span", { class: "ps-pv " + (isNum(v) ? (v > 0 ? "pos" : v < 0 ? "neg" : "") : "unknown") }, money(v, cur, true) ?? u));
  const vs = g.ended && (isNum(p.vs) || isNum(p.return)) ? h("div", { class: "ps-fs", title: C.vs_tip },
    [isNum(p.vs) ? fill(C.vs_label, { pct: { pct: p.vs } }, u) : null,
      isNum(p.return) ? fill(C.return_label, { pct: { pct: p.return } }, u) : null].filter(Boolean).join(" · ")) : null;
  return h("div", { class: "ps-figs" },
    fig("size", C.size, money(g.cost, cur), g.size && g.size.label),
    fig("time", C.time, pct(g.time_share), (g.timeline || {}).time_label, (g.timeline || {}).tip, meter(g.time_share, "time")),
    fig("vol", C.volume, pct(g.volume && g.volume.share), g.volume && g.volume.label, g.volume && g.volume.tip,
      meter(g.volume && g.volume.share, "vol")),
    h("div", { class: "ps-fig pnl" }, h("div", { class: "ps-fl" }, C.pnl),
      row(C.realized, p.realized, C.realized_tip),
      g.ended ? null : row(C.unrealized, p.unrealized, C.unrealized_tip),
      g.kind === "portfolio" ? row(C.predicted, p.predicted, p.by_words) : null, vs));
}

function positionsPanel(g, ctx) {
  const C = ctx.W.card, P = ctx.W.pager;
  const k = `${ctx.scope}|${g.id}`;
  const panel = h("div", { class: "ps-panel", hidden: true });
  const n = (g.positions || {}).n || 0;
  if (ctx.plotPos && ctx.focus !== null && ctx.focus !== undefined && String(g.trade_id) === String(ctx.focus) && n && !PANELS.has(k))
    PANELS.set(k, 0);
  const btn = h("button", { type: "button", class: "btn sm ps-show", "aria-expanded": "false",
    title: n ? fill(C.positions_tip, { page: PAGE_N }, "") : C.no_positions_tip, disabled: n ? null : true,
    onclick: guard(async () => {
      if (panel.hidden) { await open(PANELS.get(k) || 0); } else { PANELS.delete(k); panel.hidden = true; panel.replaceChildren(); }
      shown();
    }) }, n ? fill(C.positions, { n }, "") : ((g.positions || {}).none || C.no_positions));
  const shown = () => { setText(btn, panel.hidden ? fill(C.positions, { n }, "") : C.positions_hide); btn.setAttribute("aria-expanded", panel.hidden ? "false" : "true"); };
  async function open(offset) {
    const q = new URLSearchParams({ group: g.id, offset: String(offset || 0), limit: String(PAGE_N) });
    if (ctx.bid) q.set("business", ctx.bid);
    PANELS.set(k, offset || 0);
    panel.hidden = false;
    if (!panel.childElementCount) panel.appendChild(h("div", { class: "small muted" }, P.loading));
    let r;
    try { r = await api(`positions/book/positions?${q}`); } catch { panel.replaceChildren(h("div", { class: "small muted" }, P.failed)); return; }
    if (!PANELS.has(k)) return;
    PANELS.set(k, r.offset);
    panel.replaceChildren(page(r, ctx, off => guard(() => open(off))(), g.currency || "USD"));
  }
  const acts = h("div", { class: "ps-acts" }, btn, n ? h("span", { class: "small muted" }, g.positions.label || "") : null,
    g.href ? h("a", { class: "small ps-cardlink", href: g.href, title: C.open_card_tip }, C.open_card) : null);
  if (PANELS.has(k) && n) { guard(() => open(PANELS.get(k)))(); shown(); }
  return h("div", { class: "ps-pos" }, acts, panel);
}

function page(r, ctx, go, cur) {
  const T = ctx.W.table, P = ctx.W.pager;
  const out = h("div", { class: "ps-page" });
  if (r.unseen) {
    out.appendChild(h("p", { class: "small dim ps-unseen" }, `${fill(P.unseen, { n: r.unseen.count }, "")} `,
      r.unseen.keys.map((x, i) => [i ? ", " : "", h("code", null, x)]), r.unseen.more ? ` ${fill(P.unseen_more, { n: r.unseen.more }, "")}` : ""));
  }
  const cols = [["key", ""], ["status", ""], ["qty", "num"], ["cost", "num wf-x"], ["pnl", "num"], ["source", "wf-x"],
    ["opened", "wf-x"], ["settles", "wf-x"], ["seen", "wf-x"]];
  out.appendChild(h("div", { class: "tablewrap ps-tw" }, h("table", { class: "t wf-pos" },
    h("thead", null, h("tr", null, cols.map(([c, cls]) => h("th", { class: cls || null }, T[c])))),
    h("tbody", null, r.positions.map(p => [posRow(p, ctx, cur), p.exit ? priceRow(p, ctx, cols.length, cur) : null])))));
  if (r.total > r.positions.length || r.offset) {
    const a = r.total ? r.offset + 1 : 0, b = r.offset + r.positions.length;
    out.appendChild(h("div", { class: "ps-pager small" },
      h("button", { type: "button", class: "btn sm ghost", disabled: r.prev === null ? true : null, title: P.prev_tip, onclick: () => go(r.prev) }, P.prev),
      h("span", { class: "muted" }, fill(P.range, { a, b, n: r.total }, "")),
      h("button", { type: "button", class: "btn sm ghost", disabled: r.next === null ? true : null, title: P.next_tip, onclick: () => go(r.next) }, P.next)));
  }
  return out;
}

const LIVE = ["open", "pending", "stale"];
const isLive = p => LIVE.includes(p.status) && !p.gone_at;

function posRow(p, ctx, cur) {
  const T = ctx.W.table;
  const cash = v => money(v, cur) ?? "—";
  const pnl = p.realized_pnl ?? p.pnl_so_far;
  const day = t => (t ? when(t).slice(0, 16) : "—");
  return h("tr", { class: (isLive(p) ? "" : "wf-closed") + (p.status === "stale" ? " stale" : "") },
    h("td", { class: "small" }, h("code", null, p.key || p.market_id || p.id), p.key && p.market_id ? h("div", { class: "tiny muted" }, p.market_id) : null,
      p.hold_label ? h("div", { class: "tiny " + (p.held ? "gold" : "muted") }, p.hold_label) : null,
      p.exit ? priceLine(p, ctx, cur) : null,
      h("details", { class: "wf-ponly" }, h("summary", { class: "tiny muted", title: T.details_tip }, T.details),
        h("div", { class: "tiny" }, h("div", null, `${T.cost} `, cash(p.cost_basis)), h("div", null, `${T.source} ${p.source || "—"}`),
          h("div", null, `${T.opened} `, day(p.opened_at)), h("div", null, `${T.settles} `, day(p.settles_at)),
          h("div", null, `${T.seen} `, p.last_seen_label || "—")))),
    h("td", { class: "small" }, p.status_label || p.status),
    h("td", { class: "num" }, qty(p.qty)),
    h("td", { class: "num wf-x" }, cash(p.cost_basis)),
    h("td", { class: "num " + (isNum(pnl) ? (pnl >= 0 ? "pos" : "neg") : "") }, money(pnl, cur, true) ?? "—"),
    h("td", { class: "small wf-x" }, p.source || "—"),
    h("td", { class: "small wf-x" }, day(p.opened_at)),
    h("td", { class: "small wf-x" }, day(p.settles_at)),
    h("td", { class: "small wf-x" }, p.last_seen_label || "—"));
}

function priceLine(p, ctx, cur) {
  const E = ctx.W.exit || {}, x = p.exit;
  const k = `${ctx.scope}|${p.id}`;
  const cash = v => money(v, cur) ?? "—";
  const what = isNum(x.list_price) ? fill(E.list, { price: cash(x.list_price) }, "")
    : isNum(x.target) ? fill(E.target, { price: cash(x.target) }, "") : "";
  const n = x.changes || 0;
  const btn = h("button", { type: "button", class: "btn sm ghost ps-pxbtn", "aria-expanded": PLOTS.has(k) ? "true" : "false",
    title: E.prices_tip, "data-pos": p.id, onclick: () => {
      const row = btn.closest("tr") && btn.closest("tr").nextElementSibling;
      if (!row || !row.classList.contains("ps-pxrow")) return;
      if (PLOTS.has(k)) { PLOTS.delete(k); row.hidden = true; row._shown = false; }
      else { PLOTS.add(k); openPrices(row, p, ctx, cur); }
      btn.setAttribute("aria-expanded", PLOTS.has(k) ? "true" : "false");
      setText(btn, PLOTS.has(k) ? E.hide : E.prices);
    } }, PLOTS.has(k) ? E.hide : E.prices);
  return h("div", { class: "tiny ps-px" }, [what, n ? (n === 1 ? E.one_change : fill(E.changes, { n }, "")) : ""].filter(Boolean).join(" · "),
    " ", btn);
}

function priceRow(p, ctx, span, cur) {
  const k = `${ctx.scope}|${p.id}`;
  const row = h("tr", { class: "ps-pxrow", "data-pos": p.id, hidden: true }, h("td", { colspan: String(span) }));
  if (PLOTS.has(k)) {
    requestAnimationFrame(() => {
      openPrices(row, p, ctx, cur);
      if (ctx.plotPos === p.id && row.isConnected) row.scrollIntoView({ block: "nearest" });
    });
  }
  return row;
}

async function openPrices(row, p, ctx, cur = "USD") {
  const E = ctx.W.exit || {};
  const cell = row.firstElementChild;
  row.hidden = false;
  if (row._shown) return;
  row._shown = true;
  cell.replaceChildren(h("div", { class: "small muted" }, E.loading));
  let d, P;
  try {
    [d, P] = await Promise.all([api(`businesses/${encodeURIComponent(p.business_id)}/exit/prices?position=${encodeURIComponent(p.id)}&limit=500`),
      import("./plot.js")]);
  } catch { cell.replaceChildren(h("div", { class: "small muted" }, E.failed)); row._shown = false; return; }
  const PW = (d.words || {}).plot || {}, A = (d.words || {}).actions || {}, St = (d.words || {}).statuses || {};
  const S = d.series || {};
  const item = p.key || p.market_id || p.id;
  const now = Date.now() / 1000, live = isLive(p);
  const reach = list => (live && (list || []).length ? [...list, [Math.max(now, list[list.length - 1][0]), list[list.length - 1][1]]] : list || []);
  const lows = [...(S.ask || []), ...(S.target || []), ...(S.reference || [])].map(x => x[1]).filter(isNum);
  const floors = (S.floor || []).map(x => x[1]).filter(isNum);
  const far = !!(lows.length && floors.length && Math.max(...floors) < 0.5 * Math.min(...lows));
  const box = h("div", { class: "ps-pxplot" });
  const last = (d.events || []).filter(e => e.kind !== "hold" && e.kind !== "verify" && e.kind !== "reference").slice(-5).reverse();
  cell.replaceChildren(h("div", { class: "ps-pxbox" }, box,
    h("div", { class: "ps-pxside" },
      h("div", { class: "tiny muted ps-pxh" }, E.recent),
      last.length ? h("ul", { class: "ps-pxlast small" }, last.map(e => h("li", { "data-kind": e.kind, "data-status": e.status },
        h("span", { class: "tiny muted" }, when(e.ts).slice(5, 16)), " ", h("b", null, A[e.kind] || e.kind), " ",
        money(e.price, cur) ?? "—", " ", h("span", { class: "tiny muted" }, St[e.status] || e.status)))) : h("p", { class: "small muted" }, PW.empty),
      h("a", { class: "small ps-pxlink", href: `#/b/${p.business_id}/execute?show=selling`, title: E.link_tip }, E.link))));
  P.plot(box, {
    label: fill(PW.label, { item }, item), summary: fill(PW.summary, { item }, item), empty: PW.empty, height: 180, hint: false,
    x: { type: "time", label: PW.x }, y: { label: PW.y },
    series: [
      { id: "ask", label: PW.ask, kind: "step", color: "--gold", width: 2, data: reach(S.ask) },
      { id: "target", label: PW.target, kind: "points", color: "--violet", r: 2.5, data: S.target || [] },
      { id: "reference", label: PW.reference, kind: "line", color: "--blue", data: S.reference || [] },
      { id: "floor", label: PW.floor, kind: "step", color: "--red", dash: [4, 3], data: reach(S.floor), hidden: far },
      { id: "fills", label: PW.fills, kind: "points", color: "--green", r: 4.5, data: (S.fills || []).map(f => [f[0], f[1]]) }],
  });
}

function holdsBlock(hv, ctx, recheck) {
  const H = ctx.W.holds;
  const wrap = h("section", { class: "ps-sec ps-holds", "data-sec": "holds" },
    h("h3", { class: "ps-sh" }, h("span", { class: "ps-sl" }, hv.label), h("span", { class: "count quiet" }, int(hv.count + hv.old))));
  for (const l of hv.lists) {
    const k = `${ctx.scope}|${l.id}`;
    const items = h("div", { class: "wf-holdlist" }, l.items.map(x => holdRow(x, ctx)));
    let shown = l.items.length, left = l.more;
    const more = left ? h("button", { type: "button", class: "btn sm", title: H.more_tip, onclick: busy(async () => load(50)) }) : null;
    const label = () => { if (more) setText(more, fill(H.more, { n: Math.min(50, left) }, "")); };
    async function load(n) {
      const q = new URLSearchParams({ list: l.id, offset: String(shown), limit: String(n) });
      if (ctx.bid) q.set("business", ctx.bid);
      const r = await api(`positions/book/holds?${q}`);
      for (const x of r.items) items.appendChild(holdRow(x, ctx));
      shown += r.items.length; left = r.more;
      HOLDS.set(k, shown - l.items.length);
      if (more && !left) more.remove(); else label();
    }
    label();
    wrap.appendChild(h("div", { class: "card wf-holds", "data-list": l.id },
      h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, l.label, h("span", { class: "count quiet" }, int(l.count))),
        l.id === "unconfirmed" ? recheckButton(recheck, ctx) : null),
      h("p", { class: "small dim" }, l.sub), items, more ? h("div", { class: "ps-more" }, more) : null));
    if (HOLDS.get(k)) guard(() => load(Math.min(HOLDS.get(k), 200)))();
  }
  return wrap;
}

function holdRow(x, ctx) {
  const H = ctx.W.holds;
  return h("div", { class: "wf-hold" + (x.unconfirmed ? " unconf" : "") },
    h("div", { class: "grow" }, h("div", null, h("code", null, x.key)), h("div", { class: "small" }, x.label),
      h("div", { class: "tiny muted" }, [x.since ? fill(H.since, { at: when(x.since).slice(0, 10) }, "") : "",
        isNum(x.qty) ? fill(H.qty, { q: qty(x.qty) }, "") : "",
        x.business_name && (!ctx.bid || x.business_id !== ctx.bid) ? x.business_name : ""].filter(Boolean).join(" · "))),
    releaseButton(x, ctx));
}

function releaseButton(x, ctx) {
  const H = ctx.W.holds;
  return h("button", { class: "btn sm ghost", tip: H.release_tip,
    onclick: busy(async () => {
      const ok = await confirmAction({ title: H.release_title, text: x.release_confirm, okText: H.release_ok, danger: true, steer: false,
        okTip: H.release_ok_tip });
      if (!ok) return;
      const r = await api(`businesses/${ctx.bid || x.business_id}/holds/release`, { body: { key: x.key } });
      toast(r.text || "Released", "success");
      ctx.redraw();
    }) }, H.release);
}

function recheckButton(a, ctx) {
  if (!a || !ctx.bid) return null;
  return h("button", { class: "btn sm", disabled: a.refusal ? true : null, tip: a.refusal || a.tip, onclick: busy(async () => {
    const r = await api(`businesses/${ctx.bid}/positions/recheck`, { body: {} });
    toast(ctx.W.recheck_done, "success");
    if (r && r.run_id) import("./console.js").then(m => m.openRun(r.run_id)).catch(() => {});
  }) }, a.label);
}

function sourcesCard(sources, recheck, ctx) {
  const S = ctx.W.sources;
  return h("div", { class: "card ps-sources" }, h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, S.title), recheckButton(recheck, ctx)),
    recheck && recheck.refusal ? h("p", { class: "tiny muted" }, recheck.refusal) : null,
    h("div", { class: "wf-sources" }, sources.map(s => h("div", { class: "wf-src" + (s.unconfirmed ? " unconf" : "") },
      h("div", { class: "row spread" }, h("b", null, s.name, h("span", { class: "badge plain", style: { marginLeft: ".4rem" } }, s.kind)),
        h("span", { class: "small " + (s.unconfirmed ? "gold" : "muted"), title: s.unconfirmed ? S.unconfirmed_tip : S.checked_tip }, s.last_checked_label)),
      s.location ? h("div", { class: "tiny mono muted" }, s.location) : null,
      s.about ? h("div", { class: "small dim" }, s.about) : null,
      h("div", { class: "tiny muted" }, fill(S.open, { n: s.open_count ?? 0 }, "0"),
        ctx.global && s.business_id ? h("a", { href: `#/b/${s.business_id}/positions`, style: { marginLeft: ".5rem" } }, S.open_business) : null)))));
}
