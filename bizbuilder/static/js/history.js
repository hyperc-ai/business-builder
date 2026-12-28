import { h, svg, api, isNum, int, usd, onBus, modal, ago, sw, stat, TOUCH, lifecycle } from "./core.js";
import { chart, terminalChart, renderBook, renderTape, MODES, palette, fmt, pct, sgn } from "./orderbook.js";

const MARKETS = ["m15", "m45", "h2", "h10"];
const WINDOWS = [48, 120, 240, 480];
const SPAN = { m15: "15-minute", m45: "45-minute", h2: "2-hour", h10: "10-hour" };
const KEY_RE = /^(m15|m45|h2|h10)-(\d+)-(\d+)$/;
const T5 = "https://t5market.com";
const PART = { book: "the book", coverage: "coverage", ticker: "the ticker", names: "family names", stats: "family statistics", trades: "time & sales" };
const TRADE_STATUS = { proposed: "proposed", cart_ready: "in your cart", committed: "placed", open: "open", settled: "settled" };

const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
const skel = (height, cls = "") => h("div", { class: `hx-skel ${cls}`, style: { height: `${height}px` } });
const skelLine = w => h("div", { class: "hx-skel line", style: { width: `${w || 80}%` } });
const dot = () => h("span", { class: "hx-dot" }, "·");
const sub = text => h("span", { class: "hx-sub" }, String(text).replace(/−\$/g, "−\u2060$"));
const kv = (label, value, cls) => [h("span", null, label), h("b", { class: cls || null }, value)];
const signCls = v => isNum(v) ? (v >= 0 ? "pos" : "neg") : "muted";
const utc = ts => { const s = new Date(ts * 1000).toISOString(); return `${s.slice(5, 10)} ${s.slice(11, 16)}`; };
const clock = ts => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
function dur(s) {
  const p = n => String(n).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}h ${p(Math.floor(s % 3600 / 60))}m ${p(s % 60)}s` : `${Math.floor(s / 60)}m ${p(s % 60)}s`;
}
function flash(el) {
  el.classList.remove("hx-flash");
  void el.offsetWidth;
  el.classList.add("hx-flash");
}
function chip(label, on, tip, onclick) {
  return h("span", { class: "chip" + (on ? " on" : ""), role: "button", tabindex: "0", "aria-pressed": on ? "true" : "false", tip, onclick,
    onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onclick(); } } }, label);
}
function seg(items, value, onChange) {
  const el = h("div", { class: "hx-seg", role: "group" });
  el.set = v => [...el.children].forEach(b => { const on = b.dataset.v === String(v); b.classList.toggle("on", on); b.setAttribute("aria-pressed", on ? "true" : "false"); });
  for (const [v, label, tip] of items) el.appendChild(h("button", { type: "button", "data-v": String(v), tip, onclick: () => { el.set(v); onChange(v); } }, label));
  el.set(value);
  return el;
}
function moneyFmt(b) {
  const cur = String((b.params && b.params.currency) || "").trim().toUpperCase();
  if (/^[A-Z]{3}$/.test(cur) && cur !== "USD") {
    try {
      const f = new Intl.NumberFormat("en-US", { style: "currency", currency: cur, maximumFractionDigits: 2 });
      return v => isNum(v) ? f.format(v) : "—";
    } catch {  }
  }
  return (v, d) => usd(v, d);
}

function parseOurs(tr) {
  const out = new Map();
  for (const t of (tr && tr.trades) || []) {
    if (t.status === "cancelled") continue;
    const meta = t.meta || {};
    for (const l of t.placed_lines || t.lines || []) {
      let m = null, tick = null;
      const k = KEY_RE.exec(String(l.key ?? ""));
      if (k) { m = k[1]; tick = +k[2]; } else {
        const v = l.tick ?? l.session ?? meta.tick ?? meta.session;
        tick = v !== null && v !== undefined && v !== "" && Number.isInteger(+v) ? +v : null;
        m = [l.market, meta.market].find(x => MARKETS.includes(x)) || null;
      }
      if (!m || tick === null) continue;
      if (!out.has(m)) out.set(m, new Map());
      const mm = out.get(m);
      if (!mm.has(tick)) mm.set(tick, { ids: new Set(), status: new Set(), lines: [], units: 0, capital: 0, placed: false });
      const e = mm.get(tick);
      e.ids.add(t.id); e.status.add(t.status);
      e.lines.push({ trade: t.id, status: t.status, key: String(l.key ?? ""), title: l.title || "", qty: +l.qty || 0, unit_cost: +l.unit_cost, expected: +l.expected_profit });
      e.units += +l.qty || 0;
      e.capital += (+l.qty || 0) * (+l.unit_cost || 0);
      e.placed ||= ["committed", "open", "settled"].includes(t.status);
    }
  }
  return out;
}
function ourText(e) {
  const n = e.lines.length, st = [...e.status].map(s => TRADE_STATUS[s] || s).join(" / ");
  return `Our robot: trade ${[...e.ids].map(i => "#" + i).join(", ")} — ${n} line${n === 1 ? "" : "s"}, ${int(e.units)} units, ${usd(e.capital)} (${st})`;
}

export async function renderHistory(box, b, V) {
  box.classList.add("hx");
  const params = (V && V.params) || new URLSearchParams();
  const exchange = (b.market_id === "t5market" && !b.orderbook) || ((b.orderbook && b.orderbook.markets) || []).some(m => MARKETS.includes(m));
  const S = { b, params, exchange, view: exchange && params.get("view") !== "data" ? "terminal" : "data", t: null, g: null };
  const body = h("div");
  const show = () => { const root = h("div", { class: "hx-stack" }); body.replaceChildren(root); (S.view === "terminal" ? terminalView : dataView)(root, S); };
  if (exchange) {
    const views = seg([["terminal", "Exchange terminal", "The whole market as t5market records it: nine views of every closed session, the book, time & sales and the families"],
      ["data", "Collected data", "The history your robot collected for this business (data/menus), per period"]], S.view, v => { S.view = v; syncUrl(S); show(); });
    S.show = v => { views.set(v); S.view = v; syncUrl(S); show(); };
    box.appendChild(h("div", { class: "hx-views" }, views, h("span", { class: "small muted" }, "t5market.com is HyperC's own exchange — read live from its public API")));
  }
  box.appendChild(body);
  show();
}

function syncUrl(S) {
  const q = new URLSearchParams();
  if (S.exchange && S.view === "data") q.set("view", "data");
  if (S.view === "terminal" && S.t) {
    q.set("market", S.t.market);
    if (S.t.window !== 120) q.set("window", S.t.window);
    if (S.t.mode !== "price") q.set("mode", S.t.mode);
  }
  if (S.view === "data" && S.g && S.g.bucket !== "auto") q.set("bucket", S.g.bucket);
  const hash = `#/b/${S.b.id}/history${q.toString() ? "?" + q : ""}`;
  if (location.hash !== hash) window.history.replaceState(null, "", hash);
}

function terminalView(root, S) {
  const { b, params } = S, life = lifecycle(root);
  const markets = ((b.orderbook && b.orderbook.markets) || MARKETS).filter(m => MARKETS.includes(m));
  const fromCadence = ((b.params && b.params.decision_cadence) || "").match(/\b(m15|m45|h2|h10)\b/);
  const st = S.t ||= {
    market: markets.includes(params.get("market")) ? params.get("market") : fromCadence && markets.includes(fromCadence[1]) ? fromCadence[1] : markets.includes("h10") ? "h10" : markets[0],
    window: WINDOWS.includes(+params.get("window")) ? +params.get("window") : 120,
    mode: MODES.some(([k]) => k === params.get("mode")) ? params.get("mode") : "price",
    ma: true, trend: false, sort: { key: "house_pnl_mean", dir: -1 },
  };
  const T = { D: null, seq: 0, closesAt: 0, waiting: false, tries: 0, seen: null, retryAt: 0, ours: new Map(), err: null, cd: null, ticker: [] };
  const oursOf = () => T.ours.get(st.market) || new Map();
  const ourKeys = () => new Set([...oursOf().values()].flatMap(e => e.lines.map(l => l.key)));

  const ticker = h("div", { class: "hx-ticker" });
  const winChips = h("div", { class: "hx-chips", role: "group", "aria-label": "Window" });
  const modeSel = h("select", { class: "hx-mode", "aria-label": "Chart",
    tip: "What the main chart shows; the volume pane under it always shows units bought at close (bars) and units sold (line)",
    onchange: e => { st.mode = e.target.value; syncUrl(S); drawChart(); } },
  MODES.map(([k, l]) => h("option", { value: k, selected: st.mode === k || null }, l)));
  const extLink = h("a", { class: "btn sm ghost", href: `${T5}/explore/${st.market}`, target: "_blank", rel: "noopener noreferrer",
    tip: "Open this market's own terminal on t5market.com in a new tab" }, "t5market ↗");
  const tools = h("div", { class: "hx-tools" },
    h("span", { class: "hx-grp" }, h("span", { class: "hx-lab" }, "Window"), winChips),
    h("span", { class: "hx-grp" }, h("span", { class: "hx-lab" }, "Chart"), modeSel),
    h("span", { class: "hx-grp" },
      sw("MA 20", st.ma, v => { st.ma = v; drawChart(); }, "Draw the 20-session moving average over the main series"),
      sw("Trend", st.trend, v => { st.trend = v; drawChart(); }, "Draw a straight least-squares line through the last 40 sessions and extend it over the settlement horizon — plain arithmetic on the points shown, not a P34 prediction")),
    h("span", { class: "grow" }),
    h("span", { class: "hx-grp" },
      h("button", { class: "btn sm ghost", tip: "Load the latest sessions from t5market now (the terminal also refreshes by itself when a session closes)", onclick: () => load() }, "Refresh"),
      extLink));
  const statusEl = h("div", { class: "hx-status" }, skelLine(70));
  const coverEl = h("div", { class: "hx-cover" }, skelLine(55));
  const chTitle = h("h3", { class: "hx-ch-title" }, skelLine(40));
  const chartEl = h("div", { class: "hx-chart" }, skel(440));
  const legendEl = h("div", { class: "hx-legend" });
  const noteEl = h("div", { class: "hx-note" });
  const bookHead = h("h3", null, "Book");
  const bookEl = h("div", { class: "hx-book" }, skel(330));
  const lastHead = h("h3", null, "The last close");
  const lastEl = h("div", null, skel(150));
  const tapeHead = h("h3", null, "Time & sales");
  const tapeEl = h("div", { class: "hx-tapebox" }, skel(240));
  const tapeFoot = h("div", { class: "hx-tapefoot" });
  const heatHead = h("h3", null, "Sessions");
  const heatEl = h("div", null, skel(70));
  const famHead = h("h3", null, "Families in this window");
  const famEl = h("div", null, skel(260));
  root.append(
    h("div", { class: "card hx-top" }, ticker, tools, statusEl, coverEl),
    h("div", { class: "hx-term" },
      h("div", { class: "hx-main" },
        h("div", { class: "card hx-chartcard" }, h("div", { class: "hx-ch-head" }, chTitle,
          h("span", { class: "hx-hint" }, TOUCH ? "tap a session for its values, tap again to open it" : "hover for values · click a session to open it")),
        chartEl, legendEl, noteEl),
        h("div", { class: "card hx-heatcard" }, heatHead, heatEl)),
      h("div", { class: "hx-side" }, h("div", { class: "card" }, bookHead, bookEl), h("div", { class: "card" }, lastHead, lastEl))),
    h("div", { class: "card hx-tapecard" }, tapeHead, tapeEl, tapeFoot),
    h("div", { class: "card hx-famcard" }, famHead, famEl));

  function renderTicker() {
    const tk = new Map((T.ticker || []).map(t => [t.market, t]));
    ticker.replaceChildren(...markets.map(m => {
      const t = tk.get(m), on = m === st.market, c = t && isNum(t.change_pct) ? t.change_pct : null;
      return h("button", { type: "button", class: "hx-tile" + (on ? " on" : ""), "aria-pressed": on ? "true" : "false",
        tip: `Show ${t ? t.label : m}, the ${SPAN[m]} market: its resale price at the last close and the change from the close before`,
        onclick: () => setMarket(m) },
      h("span", { class: "sym" }, m), h("span", { class: "nm" }, t ? t.label : `${SPAN[m]} sessions`),
      h("span", { class: "px" }, t && isNum(t.last) ? fmt(t.last, 2) : "—"),
      h("span", { class: "chg " + (c === null ? "muted" : signCls(c)) }, c === null ? "" : `${c >= 0 ? "▲" : "▼"} ${Math.abs(c).toFixed(2)}%`));
    }));
  }
  function renderWin() {
    winChips.replaceChildren(...WINDOWS.map(w => chip(String(w), st.window === w,
      `Show the last ${w} closed sessions${w >= 240 ? " (the first load takes a few seconds)" : ""}`,
      () => { if (st.window !== w) { st.window = w; syncUrl(S); renderWin(); load(); } })));
  }
  function setMarket(m) {
    if (m === st.market) return;
    st.market = m;
    syncUrl(S);
    T.D = null;
    extLink.href = `${T5}/explore/${m}`;
    renderTicker();
    statusEl.replaceChildren(skelLine(70)); coverEl.replaceChildren(skelLine(55));
    chartEl.replaceChildren(skel(440)); legendEl.replaceChildren(); noteEl.replaceChildren();
    bookEl.replaceChildren(skel(330)); lastEl.replaceChildren(skel(150)); tapeEl.replaceChildren(skel(240)); tapeFoot.replaceChildren();
    heatEl.replaceChildren(skel(70)); famEl.replaceChildren(skel(260));
    load();
  }

  async function load(quiet = false) {
    const seq = ++T.seq, m = st.market;
    root.classList.add("hx-busy");
    try {
      const D = await api(`history/t5market/${m}?window=${st.window}`);
      if (seq !== T.seq || !life.alive()) return;
      T.D = D; T.err = null; T.retryAt = 0;
      if (D.ticker && D.ticker.length) T.ticker = D.ticker;
      T.closesAt = Date.now() / 1000 + (D.status.seconds_to_close || 0);
      if (D.status.current_tick !== T.seen) { T.seen = D.status.current_tick; T.tries = 0; }
      renderAll();
      if (quiet) flash(statusEl);
    } catch (e) {
      if (seq !== T.seq || !life.alive()) return;
      T.err = e;
      if (T.D && T.D.market === m) { T.retryAt = Date.now() + 30000; renderStatus(); }
      else failed(e);
    } finally {
      if (seq === T.seq) root.classList.remove("hx-busy");
    }
  }
  function failed(e) {
    root.classList.add("hx-failed");
    T.retryAt = Date.now() + 60000;
    statusEl.replaceChildren(h("span", { class: "neg" }, "t5market.com did not answer."));
    coverEl.replaceChildren(String(e.message || e));
    chTitle.textContent = "No data from the exchange right now";
    legendEl.replaceChildren(); noteEl.replaceChildren();
    chartEl.replaceChildren(h("div", { class: "hx-empty" }, svgIcon(),
      h("h3", null, "The exchange could not be reached"),
      h("p", null, "The terminal reads t5market.com's public API through this app. Try again in a moment; the history your robot collected is still here."),
      h("div", { class: "row" },
        h("button", { class: "btn primary sm", tip: "Ask t5market again now", onclick: () => load() }, "Retry"),
        S.show ? h("button", { class: "btn sm", tip: "Show the history your robot collected for this business — it does not need the exchange", onclick: () => S.show("data") }, "Collected data") : null)));
  }
  function renderAll() {
    root.classList.remove("hx-failed");
    renderTicker(); renderStatus(); drawChart(); renderSide(); renderHeat(); renderFamilies();
    extLink.href = T.D.url || `${T5}/explore/${st.market}`;
  }
  function renderStatus() {
    const D = T.D, s = D.status, q = s.quote || {};
    T.cd = h("b", { class: "hx-cd" });
    put(statusEl,
      h("span", null, h("i", { class: "hx-live", title: "Live — the terminal refreshes by itself when this session closes" }),
        `${D.label} · session `, h("b", { class: "mono" }, `#${s.current_tick}`), " ", T.cd),
      dot(), h("span", null, h("b", null, int(s.menu_size ?? q.deals)), " deals listed"),
      dot(), h("span", null, "resale price ", h("b", null, fmt(q.list_price, 2)), ` (${fmt(q.price_low, 2)}–${fmt(q.price_high, 2)})`),
      dot(), h("span", null, "entry cost from ", h("b", null, fmt(q.cost_floor, 2)), `, mean ${fmt(q.cost_mean, 2)}`),
      dot(), h("span", null, h("b", null, int(q.desk_bids)), " desk bids"));
    tick();
    const cov = D.coverage || {}, errs = Object.keys(D.errors || {});
    put(coverEl,
      `Closed sessions #${D.from_tick}–#${D.last_closed} (${D.rows.length})`,
      isNum(cov.recorded_from_tick) ? ` · recorded from #${cov.recorded_from_tick}` : "",
      cov.backfill_complete === false ? ` · ${Math.round(100 * (cov.backfill_progress || 0))}% of the history loaded` : cov.backfill_complete ? " · the full history is on record" : "",
      isNum(cov.recorded_trades) ? ` · ${int(cov.recorded_trades)} executions on record` : "",
      D.missing ? h("span", { class: "hx-warn" }, ` · ${D.missing} session(s) not loaded yet`) : null,
      T.err ? h("span", { class: "hx-warn" }, ` · could not refresh (${T.err.message}) — showing data from ${clock(D.fetched_at)}`) : null,
      errs.length ? h("span", { class: "hx-warn" }, ` · ${errs.map(k => PART[k] || k).join(", ")} unavailable just now`) : null);
  }
  function tick() {
    if (T.retryAt && Date.now() > T.retryAt) { T.retryAt = 0; load(true); return; }
    if (!T.D || !T.cd) return;
    const left = Math.max(0, Math.round(T.closesAt - Date.now() / 1000));
    T.cd.textContent = left > 0 ? `closes in ${dur(left)}` : "is closing…";
    if (left <= 0 && !T.waiting) {
      T.waiting = true;
      setTimeout(() => { T.waiting = false; if (life.alive()) load(true); }, [8, 15, 30, 60][Math.min(T.tries++, 3)] * 1000);
    }
  }
  life.every(1000, tick);

  function drawChart() {
    if (!T.D) return;
    if (!T.D.rows.length) { chartEl.replaceChildren(h("div", { class: "empty" }, "No closed session recorded in this window yet.")); return; }
    const narrow = (chartEl.clientWidth || 800) < 560;
    const r = terminalChart(chartEl, T.D, { mode: st.mode, ma: st.ma, trend: st.trend, ours: oursOf(), ourText,
      mainH: narrow ? 250 : 360, volH: narrow ? 92 : 116, onPick: t => openSession(S, T, st.market, t) });
    chTitle.textContent = r.label;
    legendEl.replaceChildren(...r.legend);
    noteEl.replaceChildren(...(r.note ? [r.note] : []));
  }
  function partFail(k) { return h("p", { class: "muted small" }, `${PART[k] || k} is unavailable just now — `, h("span", { class: "tiny" }, T.D.errors[k])); }
  function renderSide() {
    const D = T.D, lc = D.last_close;
    bookHead.replaceChildren("Book ", h("span", { class: "mono" }, `#${D.status.current_tick}`), sub("reconstructed from the tape"));
    if (D.book) renderBook(bookEl, D.book, { rows: 7, height: 140 }); else bookEl.replaceChildren(partFail("book"));
    const r = D.rows[D.rows.length - 1], prev = D.rows[D.rows.length - 2];
    const open = t => h("button", { class: "btn sm ghost", onclick: () => openSession(S, T, st.market, t),
      tip: `Open session #${t}: every execution, what its menu became and how the deals did` }, `Open session #${t} ›`);
    if (r) {
      const chg = prev && isNum(prev.price_close) && isNum(r.price_close) ? r.price_close - prev.price_close : null;
      const cell = (label, value, extra) => h("div", null, h("span", null, label), h("b", null, value), extra || null);
      lastHead.replaceChildren("The last close ", h("span", { class: "mono" }, `#${r.tick}`), sub(`${utc(r.closes_at)} UTC`));
      lastEl.replaceChildren(h("div", { class: "hx-last" },
        cell("Deals listed", int(r.menu_n)), cell("Executed", int(r.exec_n), h("i", null, pct(r.menu_n ? r.exec_n / r.menu_n : null))),
        cell("Units bought", int(r.units)), cell("Turnover", usd(r.notional, 0)),
        cell("Entry VWAP", fmt(r.vwap, 2)), cell("Resale price", fmt(r.price_close, 2), isNum(chg) ? h("i", { class: signCls(chg) }, sgn(chg, 2)) : null)),
      open(r.tick));
    } else lastEl.replaceChildren(h("p", { class: "muted small" }, "No closed session in this window yet."));
    tapeHead.replaceChildren("Time & sales ", h("span", { class: "mono" }, `#${lc.tick}`),
      sub(`the last close: ${int(lc.count)} executions, newest listing first — deals bought at the close, still settling`));
    if (D.errors && D.errors.trades) tapeEl.replaceChildren(partFail("trades"));
    else renderTape(tapeEl, lc.executions, { ours: ourKeys(), limit: 60, margin: true, capital: true });
    put(tapeFoot, lc.count > lc.executions.length ? h("span", { class: "small muted" }, `${lc.executions.length} of ${int(lc.count)} shown · `) : null,
      lc.count ? open(lc.tick) : null);
  }
  function renderHeat() {
    const D = T.D, rows = D.rows, ours = oursOf();
    const done = rows.filter(r => r.settled && isNum(r.desk_pnl));
    const big = Math.max(1, ...done.map(r => Math.abs(r.desk_pnl)));
    const up = done.filter(r => r.desk_pnl >= 0).length;
    heatHead.replaceChildren("Sessions ", sub(`${done.length} settled — ${up} in profit for the desk, ${done.length - up} at a loss · ${rows.length - done.length} still settling · ${TOUCH ? "tap" : "click"} one to open it`));
    heatEl.replaceChildren(h("div", { class: "hx-heat" }, rows.map(r => {
      const v = r.settled && isNum(r.desk_pnl) ? r.desk_pnl : null, e = ours.get(r.tick);
      const a = v === null ? 0 : Math.round(24 + 70 * Math.min(1, Math.abs(v) / big));
      const what = v === null ? (r.recorded ? "settling — sales are still being revealed" : "not loaded yet") : `desk P&L ${v >= 0 ? "+" : "−"}${usd(Math.abs(v))}`;
      return h("span", { class: "hx-cell" + (v === null ? (r.recorded ? " settling" : " missing") : "") + (e ? " ours" : ""),
        style: v === null ? null : { background: `color-mix(in srgb, var(${v >= 0 ? "--green" : "--red"}) ${a}%, transparent)` },
        tip: `#${r.tick} · closed ${utc(r.closes_at)} UTC — ${what} · ${int(r.exec_n)} executions, ${int(r.units)} units${e ? " · our robot traded here" : ""}`,
        onclick: () => openSession(S, T, st.market, r.tick) });
    })), h("div", { class: "hx-heatkey" }, h("span", null, h("i", { class: "g" }), "desk profit"), h("span", null, h("i", { class: "r" }), "desk loss"),
      h("span", null, h("i", { class: "s" }), "settling"), ours.size ? h("span", null, h("i", { class: "o" }), "our robot traded") : null,
      h("span", { class: "muted" }, "deeper colour = bigger result")));
  }

  const FAM = [
    ["name", "Family", "The item family; the small line is the desk's cumulative P&L in it across the window's settled sessions"],
    ["sv", "Velocity", "Quoted sales velocity: units per session the exchange expects a deal of this family to sell — a property of the family, not a promise"],
    ["mean_cost", "Mean cost", "Average landed unit cost of this family's listings over the window"],
    ["house_n", "Desk deals", "Deals of this family the exchange's own desk executed in the window's settled sessions"],
    ["house_pnl", "Desk P&L", "What those desk deals made after settlement: revenue − landed cost − fees − holding − write-off (and any surcharge)"],
    ["house_pnl_mean", "Mean/deal", "Desk P&L ÷ desk deals — the average outcome of one executed deal of this family"],
    ["user_n", "Holder trades", "Deals of this family that account holders (people and their robots) executed"],
    ["user_pnl", "Holders' P&L", "What the account holders' trades in this family made after settlement"],
    ["profitable", "Profitable", "Share of the executed deals of this family that ended in profit (weighted by deals)"],
    ["downside", "Downside", "Share of the executed deals hit by a downside event: demand cut sharply and a logistics surcharge at settlement"],
  ];
  function renderFamilies() {
    const D = T.D, ft = D.family_totals || {};
    famHead.replaceChildren("Families in this window ", sub(ft.sessions
      ? `executed trades only · ${ft.sessions} settled sessions #${ft.from_tick}–#${ft.to_tick} · desk ${usd(ft.house_pnl, 0)} over ${int(ft.house_n)} deals`
        + (ft.user_n ? ` · holders ${usd(ft.user_pnl, 0)} over ${int(ft.user_n)} trades` : "")
      : "no settled session in this window yet"));
    if (D.errors && D.errors.stats) { famEl.replaceChildren(partFail("stats")); return; }
    if (!D.families.length) { famEl.replaceChildren(h("p", { class: "muted small" }, "Families appear once a session of the window has settled (8 sessions after it closed).")); return; }
    const cols = FAM.filter(([k]) => k !== "sv" || D.status.quotes_velocity !== false);
    const { key, dir } = st.sort;
    const rows = [...D.families].sort((a, b) => key === "name" ? dir * a.name.localeCompare(b.name) : dir * ((a[key] ?? -Infinity) - (b[key] ?? -Infinity)));
    const sortBy = k => { st.sort = { key: k, dir: st.sort.key === k ? -st.sort.dir : (k === "name" ? 1 : -1) }; renderFamilies(); };
    const cell = (k, r) => {
      const v = r[k];
      switch (k) {
        case "name": return h("td", null, h("div", { class: "hx-famname" }, h("span", null, r.name), spark(r.spark)));
        case "sv": return h("td", { class: "num" }, fmt(v, 3));
        case "mean_cost": return h("td", { class: "num" }, fmt(v, 2));
        case "house_pnl": case "user_pnl": return h("td", { class: "num " + (k === "user_pnl" && !r.user_n ? "muted" : signCls(v)) }, usd(v, 0));
        case "house_pnl_mean": return h("td", { class: "num " + signCls(v) }, fmt(v, 2));
        case "profitable": case "downside": return h("td", { class: "num" }, pct(v));
        default: return h("td", { class: "num" + (v ? "" : " muted") }, int(v));
      }
    };
    famEl.replaceChildren(h("div", { class: "tablewrap hx-famwrap" }, h("table", { class: "t hx-fam" },
      h("tr", null, cols.map(([k, label, tip]) => {
        const on = key === k;
        return h("th", { class: (k === "name" ? "" : "num ") + "hx-sort" + (on ? " on" : ""), tip: `${tip}. Click to sort by it.`, tabindex: "0",
          "aria-sort": on ? (dir > 0 ? "ascending" : "descending") : "none", onclick: () => sortBy(k),
          onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); sortBy(k); } } }, label, on ? (dir > 0 ? " ▲" : " ▼") : "");
      })),
      rows.map(r => h("tr", null, cols.map(([k]) => cell(k, r)))))));
  }

  async function loadOurs() {
    try { T.ours = parseOurs(await api(`businesses/${b.id}/trades`)); } catch { T.ours = new Map(); }
    if (T.D && life.alive()) { drawChart(); renderSide(); renderHeat(); }
  }
  life.on(onBus("state", ev => { if (ev.business_id === b.id && ev.text === "trades" && life.alive()) loadOurs(); }));
  renderTicker(); renderWin();
  load();
  loadOurs();
}

function spark(vals) {
  if (!vals || vals.length < 2) return null;
  const W = 84, H = 20, lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), span = hi - lo || 1;
  const x = i => 1 + i * (W - 2) / (vals.length - 1), y = v => 1 + (hi - v) / span * (H - 2);
  const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "hx-spark", "aria-hidden": "true" });
  svg("line", { x1: 0, x2: W, y1: y(0), y2: y(0), class: "z" }, s);
  svg("path", { d: vals.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(""), class: vals[vals.length - 1] >= 0 ? "up" : "down" }, s);
  return s;
}

function openSession(S, T, m, tick) {
  if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  const body = h("div", { class: "hx-dw" });
  let cur = null, alive = true;
  const last = () => (T.D && T.D.market === m ? T.D.last_closed : Infinity);
  const onKey = e => { if (e.key === "ArrowLeft") go(cur - 1); else if (e.key === "ArrowRight") go(cur + 1); };
  const close = modal(body, { wide: true, onClose: () => { alive = false; document.removeEventListener("keydown", onKey); } });
  const box = body.closest(".modal");
  if (box) box.classList.add("hx-drawer");
  document.addEventListener("keydown", onKey);

  function head(t, X) {
    const iv = (X && X.interval_seconds) || (T.D && T.D.interval_seconds) || 900, row = X && X.row;
    const state = X ? (X.settled ? ["settled", "ok"] : ["closed · settling", "info"]) : null;
    return h("div", { class: "hx-dw-head" },
      h("div", { class: "grow" },
        h("h2", null, `Session #${t} `, state ? h("span", { class: `hx-pill ${state[1]}` }, state[0]) : null),
        h("div", { class: "small muted" }, `${(X && X.label) || (T.D && T.D.label) || m} · ${m}`,
          row && isNum(row.closes_at) ? ` · open ${utc(row.closes_at - iv)} → closed ${utc(row.closes_at)} UTC` : "")),
      h("div", { class: "row hx-dw-nav" },
        h("button", { class: "btn sm ghost", tip: "The session before this one (← key)", disabled: t <= 0 || null, onclick: () => go(t - 1) }, "‹ Prev"),
        h("button", { class: "btn sm ghost", tip: "The session after this one (→ key)", disabled: t >= last() || null, onclick: () => go(t + 1) }, "Next ›"),
        h("a", { class: "btn sm ghost", href: (X && X.url) || `${T5}/explore/${m}/tick/${t}`, target: "_blank", rel: "noopener noreferrer",
          tip: "Open this session's full menu and results on t5market.com in a new tab" }, "t5market ↗"),
        h("button", { class: "btn sm", tip: "Close this session (Esc)", onclick: () => close() }, "Close")));
  }
  async function go(t) {
    if (!alive || !Number.isInteger(t) || t < 0 || t > last() || t === cur) return;
    cur = t;
    body.replaceChildren(head(t, null), h("div", { class: "hx-kpis" }, Array.from({ length: 8 }, () => skel(66))), skel(190), skel(240));
    try {
      const X = await api(`history/t5market/${m}/session/${t}`);
      if (!alive || cur !== t) return;
      sessionContent(body, X, head(t, X), (T.ours.get(m) || new Map()).get(t));
    } catch (e) {
      if (!alive || cur !== t) return;
      body.replaceChildren(head(t, null), h("div", { class: "banner error" }, h("div", { class: "grow" }, h("b", null, "Could not load this session. "), String(e.message || e)),
        h("button", { class: "btn sm", tip: "Ask the exchange again", onclick: () => { cur = null; go(t); } }, "Retry")));
    }
  }
  go(tick);
}

function sessionContent(body, X, headEl, ours) {
  const r = X.row || {}, ex = X.executions || [], menu = X.menu, settled = X.settled;
  const ourKeys = new Set(ours ? ours.lines.map(l => l.key) : []);
  const exRate = isNum(r.exec_rate) ? r.exec_rate : menu && menu.listed ? menu.executed / menu.listed : null;
  const kpis = h("div", { class: "hx-kpis" },
    stat("Deals listed", int(r.menu_n ?? (menu && menu.listed)), `lowest landed cost ${fmt(r.cost_floor, 2)}`),
    stat("Executed", int(r.exec_n ?? ex.length), `${pct(exRate)} of the menu`),
    stat("Units bought", int(r.units), `turnover ${usd(r.notional, 0)}`),
    stat("Resale price", fmt(r.price_close, 2), isNum(r.price_open) ? `opened ${fmt(r.price_open, 2)} · ${fmt(r.price_low, 2)}–${fmt(r.price_high, 2)}` : "not recorded"),
    stat("Entry cost", fmt(r.vwap, 2), isNum(r.low) ? `VWAP · executions ${fmt(r.low, 2)}–${fmt(r.high, 2)}` : "no executions"),
    stat("Units sold", int(r.sold), `revenue ${usd(r.revenue, 0)}`),
    stat("Desk P&L", settled && isNum(r.desk_pnl) ? h("span", { class: signCls(r.desk_pnl) }, usd(r.desk_pnl)) : "settling",
      settled ? `account holders ${usd(r.holder_pnl)}` : `final after ${X.horizon || 8} sessions of sales`),
    stat("Profitable", settled ? pct(r.profitable_rate) : "—", settled ? `of executed deals · downside ${pct(r.downside_rate)}` : "of executed deals, once settled"));
  const histBox = h("div", { class: "hx-mini" }), scatBox = h("div", { class: "hx-mini" });
  const charts = h("div", { class: "hx-dw-charts" },
    h("div", { class: "hx-minicard" }, h("h4", null, "Where the deals were bought ", sub("listed vs executed, by landed cost")), histBox),
    h("div", { class: "hx-minicard" }, h("h4", null, settled ? "What each execution made " : "Executions so far ", sub(settled ? "realised P&L by landed cost" : "P&L so far by landed cost — still settling")), scatBox));
  const famCols = [["Family", ""], ["Listed", "Deals of this family on the session's menu"], ["Executed", "Deals of this family that were executed (desk or holders)"],
    ["Cost exec.", "Mean landed cost of the executed deals"], ["Cost rej.", "Mean landed cost of the deals nobody executed"],
    ["Units", "Units bought in this family"], ["Desk P&L", "What the desk's deals of this family made after settlement"],
    ["Profitable", "Share of the settled executions of this family that ended in profit"], ["Downside", "Share hit by a downside event"]];
  const fams = menu && menu.families.length ? h("div", { class: "tablewrap hx-dwtable" }, h("table", { class: "t" },
    h("tr", null, famCols.map(([l, tip], i) => h("th", { class: i ? "num" : null, tip: tip || null }, l))),
    menu.families.map(f => h("tr", { class: f.executed ? null : "hx-dim" },
      h("td", null, f.name), h("td", { class: "num" }, int(f.listed)), h("td", { class: "num" }, int(f.executed)),
      h("td", { class: "num" }, fmt(f.cost_executed, 2)), h("td", { class: "num" }, fmt(f.cost_rejected, 2)), h("td", { class: "num" }, int(f.units)),
      h("td", { class: "num " + (f.settled_n ? signCls(f.desk_pnl) : "muted") }, f.settled_n ? usd(f.desk_pnl) : "—"),
      h("td", { class: "num" }, pct(f.profitable)), h("td", { class: "num" }, pct(f.downside)))))) :
    h("p", { class: "muted small" }, X.errors && X.errors.menu ? `The menu is unavailable just now (${X.errors.menu}).` : "No menu recorded for this session.");
  const tape = h("div", { class: "tablewrap hx-dwtable" });
  const mine = ours ? h("div", { class: "hx-ours" }, h("h4", null, "Our robot in this session"), h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("tr", null, h("th", null, "Trade"), h("th", null, "Deal"), h("th", { class: "num" }, "Qty"), h("th", { class: "num" }, "Unit cost"), h("th", { class: "num" }, "Expected profit"), h("th", null, "Status")),
    ours.lines.map(l => h("tr", null, h("td", { class: "mono small" }, `#${l.trade}`), h("td", null, l.title || "", h("div", { class: "mono tiny muted" }, l.key)),
      h("td", { class: "num" }, int(l.qty)), h("td", { class: "num" }, fmt(l.unit_cost, 2)), h("td", { class: "num" }, isNum(l.expected) ? usd(l.expected) : "—"),
      h("td", { class: "small" }, TRADE_STATUS[l.status] || l.status))))),
  h("p", { class: "tiny muted" }, "From All trades (old view). Your trades show on the exchange as account-holder executions once the cart is paid.")) : null;
  put(body, headEl, kpis, charts, mine,
    h("h4", { class: "hx-dw-h" }, "What the menu became ", sub(menu ? `${int(menu.listed)} deals: ${int(menu.executed)} executed, ${int(menu.rejected)} rejected${menu.unrecorded ? `, ${int(menu.unrecorded)} not recorded` : ""}` : "")), fams,
    h("h4", { class: "hx-dw-h" }, "Time & sales ", sub(`${int(ex.length)} executions at the close, newest listing first`)), tape,
    h("p", { class: "tiny muted hx-dw-foot" }, "An execution is a deal the desk or an account holder funded; it is bought at the close and sells through over the next ",
      `${X.horizon || 8} sessions, after which unsold units are written off. Deals nobody executed have no outcome on record.`));
  renderTape(tape, ex, { ours: ourKeys, limit: 5000, pnl: true, margin: true });
  costHist(histBox, menu, r.price_close);
  pnlScatter(scatBox, ex, ourKeys, settled);
}

function costHist(el, menu, price) {
  const C = palette(), hs = menu && menu.cost_hist;
  if (!hs) { el.replaceChildren(h("p", { class: "muted small" }, "No menu recorded for this session.")); return; }
  const W = Math.max(260, el.clientWidth || 360), H = 170, pad = { l: 8, r: 8, t: 14, b: 24 };
  const nb = hs.listed.length, lo = hs.edges[0], hi = hs.edges[nb];
  const X = v => pad.l + (v - lo) / (hi - lo) * (W - pad.l - pad.r);
  const ymax = Math.max(1, ...hs.listed), Y = v => pad.t + (1 - v / ymax) * (H - pad.t - pad.b);
  const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "hx-minisvg", role: "img",
    "aria-label": "Histogram of the session's deals by landed cost: listed and executed" });
  if (isNum(price) && price < hi) {
    const x0 = Math.max(pad.l, X(price));
    svg("rect", { x: x0, y: pad.t, width: W - pad.r - x0, height: H - pad.t - pad.b, class: "hx-loss" }, s);
  }
  svg("line", { x1: pad.l, x2: W - pad.r, y1: Y(0), y2: Y(0), class: "xc-grid" }, s);
  for (let i = 0; i < nb; i++) {
    const x0 = X(hs.edges[i]) + 1, w = Math.max(1, X(hs.edges[i + 1]) - X(hs.edges[i]) - 2);
    const g = svg("g", {}, s);
    svg("rect", { x: x0, y: Y(hs.listed[i]), width: w, height: Y(0) - Y(hs.listed[i]), fill: C.blue, opacity: 0.32, rx: 1.5 }, g);
    if (hs.executed[i]) svg("rect", { x: x0 + w * 0.18, y: Y(hs.executed[i]), width: w * 0.64, height: Y(0) - Y(hs.executed[i]), fill: C.gold, rx: 1.5 }, g);
    svg("title", {}, g).textContent = `landed cost ${fmt(hs.edges[i], 2)}–${fmt(hs.edges[i + 1], 2)}: ${hs.listed[i]} listed, ${hs.executed[i]} executed`;
  }
  if (isNum(price) && price >= lo && price <= hi) {
    svg("line", { x1: X(price), x2: X(price), y1: pad.t - 4, y2: H - pad.b, class: "hx-pline" }, s);
    svg("text", { x: X(price) + (X(price) > W * 0.7 ? -4 : 4), y: pad.t + 6, class: "hx-mt gold", "text-anchor": X(price) > W * 0.7 ? "end" : "start" }, s).textContent = `resale ${fmt(price, 2)}`;
  }
  [lo, (lo + hi) / 2, hi].forEach((v, i) => {
    svg("text", { x: X(v), y: H - 7, class: "hx-mt", "text-anchor": ["start", "middle", "end"][i] }, s).textContent = fmt(v, 2);
  });
  el.replaceChildren(s, h("div", { class: "hx-legend" }, h("span", null, h("i", { style: { background: C.blue, opacity: 0.5 } }), "listed"),
    h("span", null, h("i", { style: { background: C.gold } }), "executed"), h("span", null, h("i", { class: "loss" }), "above the resale price")));
}

function pnlScatter(el, ex, ours, settled) {
  const C = palette();
  const pts = ex.map(e => ({ e, x: e.unit_cost, y: isNum(e.pnl) ? e.pnl : e.pnl_so_far })).filter(p => isNum(p.x) && isNum(p.y));
  if (!pts.length) { el.replaceChildren(h("p", { class: "muted small" }, settled ? "No settled executions." : "No sales revealed yet — results build up session by session.")); return; }
  const W = Math.max(260, el.clientWidth || 360), H = 170, pad = { l: 46, r: 10, t: 12, b: 24 };
  let x0 = Math.min(...pts.map(p => p.x)), x1 = Math.max(...pts.map(p => p.x));
  if (x1 - x0 < 1e-6) { x0 -= 1; x1 += 1; }
  const y0 = Math.min(0, ...pts.map(p => p.y)), y1 = Math.max(0, ...pts.map(p => p.y)), yp = (y1 - y0 || 1) * 0.08;
  const X = v => pad.l + (v - x0) / (x1 - x0) * (W - pad.l - pad.r), Y = v => pad.t + (y1 + yp - v) / (y1 - y0 + 2 * yp) * (H - pad.t - pad.b);
  const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "hx-minisvg", role: "img",
    "aria-label": "Scatter of the session's executions: landed cost against profit or loss" });
  svg("line", { x1: pad.l, x2: W - pad.r, y1: Y(0), y2: Y(0), class: "xc-zero" }, s);
  [y1, 0, y0].filter((v, i, a) => a.indexOf(v) === i).forEach(v => {
    svg("text", { x: pad.l - 6, y: Y(v) + 3.5, class: "hx-mt", "text-anchor": "end" }, s).textContent = fmt(v, Math.abs(v) >= 100 ? 0 : 1);
  });
  [x0, x1].forEach((v, i) => { svg("text", { x: X(v), y: H - 7, class: "hx-mt", "text-anchor": i ? "end" : "start" }, s).textContent = fmt(v, 2); });
  svg("text", { x: (pad.l + W - pad.r) / 2, y: H - 7, class: "hx-mt", "text-anchor": "middle" }, s).textContent = "landed cost →";
  for (const p of pts) {
    const e = p.e, mine = ours.has(e.key);
    const c = svg("circle", { cx: X(p.x), cy: Y(p.y), r: Math.min(6, 2.2 + Math.sqrt(+e.qty || 1) * 0.6), fill: p.y >= 0 ? C.up : C.down, opacity: 0.78,
      stroke: mine ? C.gold : e.actor === "holder" ? C.blue : e.downside ? C.down : "none", "stroke-width": mine || e.actor === "holder" || e.downside ? 1.6 : 0 }, s);
    svg("title", {}, c).textContent = `${e.family} · ${e.key} · ${e.actor} · ${int(e.qty)} at ${fmt(e.unit_cost, 2)} → ${isNum(e.pnl) ? "" : "so far "}${sgn(p.y, 2)}`
      + `${e.downside ? " · downside event" : ""}${e.sold_out ? " · sold out" : ""}${mine ? " · ours" : ""}`;
  }
  el.replaceChildren(s, h("div", { class: "hx-legend" }, h("span", null, h("i", { class: "dotg" }), "profit"), h("span", null, h("i", { class: "dotr" }), "loss"),
    h("span", null, h("i", { class: "ringr" }), "downside event"), h("span", null, h("i", { class: "ringb" }), "account holder"),
    ours.size ? h("span", null, h("i", { class: "ringo" }), "ours") : null, h("span", { class: "muted" }, "dot size = units")));
}

const BUCKETS = [["auto", "Auto", "Per day when the menus carry a date (per week beyond 400 days), otherwise per decision moment (T)"],
  ["day", "Day", "Per calendar day — needs a date column in the menus"],
  ["week", "Week", "Per week, Monday to Sunday — needs a date column in the menus"],
  ["session", "Decision", "Per decision moment: each menu's T (a session, a week… whatever unit the business decides in)"]];
const BUCKET_TEXT = { day: "per day", week: "per week (Monday to Sunday)", session: "per decision moment (T)", all: "as one period (no date or T column)" };

function dataView(root, S) {
  const { b, params } = S, life = lifecycle(root), money = moneyFmt(b);
  const g = S.g ||= { bucket: BUCKETS.some(([k]) => k === params.get("bucket")) ? params.get("bucket") : "auto" };
  let seq = 0, last = null;
  const chips = h("div", { class: "hx-chips", role: "group", "aria-label": "Period" });
  const meta = h("div", { class: "hx-cover" }, skelLine(70));
  const body = h("div", { class: "hx-stack" }, h("div", { class: "hx-kpis six" }, Array.from({ length: 6 }, () => skel(70))),
    h("div", { class: "card" }, skel(430)), h("div", { class: "card" }, skel(240)));
  root.append(h("div", { class: "card hx-top" },
    h("div", { class: "hx-tools" }, h("span", { class: "hx-lab" }, "Per"), chips, h("span", { class: "grow" }),
      h("button", { class: "btn sm ghost", tip: "Read the collected files again", onclick: () => load() }, "Refresh"),
      h("a", { class: "btn sm ghost", href: `#/b/${b.id}/data`, tip: "Open the Data tab: sources, collectors and what the robot has gathered so far" }, "Data")),
    h("p", { class: "small muted hx-intro" }, S.exchange
      ? "What your robot collected for this business — the menus (what was on offer, what the business took, what each option earned) and the sales tape — per period. The Exchange terminal shows the whole market."
      : "Rebuilt from the data your robot collected for this business — the menus (what was on offer, what the business took, what each option earned) and the sales tape — per period."),
    meta), body);

  function renderChips() {
    const noDate = last && last.file && !(last.columns_found || {}).date;
    chips.replaceChildren(...BUCKETS.map(([k, label, tip]) => {
      const c = chip(label, g.bucket === k, noDate && (k === "day" || k === "week") ? `${tip}. These menus have no date column, so it falls back to decision moments.` : tip,
        () => { if (g.bucket !== k) { g.bucket = k; syncUrl(S); renderChips(); load(); } });
      if (noDate && (k === "day" || k === "week")) c.classList.add("hx-off");
      return c;
    }));
  }
  async function load(quiet) {
    const my = ++seq;
    try {
      const D = await api(`businesses/${b.id}/history/summary?bucket=${g.bucket}`);
      if (my !== seq || !life.alive()) return;
      last = D;
      renderChips();
      render(D);
    } catch (e) {
      if (my !== seq || !life.alive() || quiet) return;
      body.replaceChildren(h("div", { class: "banner error" }, h("div", { class: "grow" }, h("b", null, "Could not read the collected history. "), String(e.message || e)),
        h("button", { class: "btn sm", tip: "Try reading the files again", onclick: () => load() }, "Retry")));
    }
  }
  function render(D) {
    const tot = D.totals || {};
    if (!D.file || !D.rows.length) {
      meta.replaceChildren(D.file ? `From ${D.file} — no past menus in it yet` : "No collected menus yet");
      body.replaceChildren(h("div", { class: "hx-empty" },
        svgIcon(),
        h("h3", null, D.file ? "The history is still empty" : "No market history yet"),
        h("p", null, "The robot builds this history during ", h("b", null, "Collect data"), ": it gathers past menus — what was on offer, which options the business took and what each one earned — into ",
          h("code", null, "data/menus.parquet"), ", plus the sales tape. As soon as the first rows land they appear here, per day or per decision moment."),
        ...(D.notes || []).map(n => h("p", { class: "small muted" }, n)),
        h("a", { class: "btn primary sm", href: `#/b/${b.id}/data`, tip: "Open the Data tab: sources, collectors and what the robot has gathered so far" }, "Open Data")));
      return;
    }
    put(meta, `From ${D.file}`, D.modified ? ` · updated ${ago(D.modified)}` : "", ` · ${int(tot.history_rows)} rows of history`,
      tot.task_rows ? ` (+ ${int(tot.task_rows)} rows of the current menu)` : "", D.sales_file ? ` · sales tape ${D.sales_file}` : "",
      ` · ${BUCKET_TEXT[D.bucket_used] || ""}`);
    const rows = D.rows, n = rows.length, C = palette();
    const has = k => rows.some(r => isNum(r[k]));
    const taken = isNum(tot.taken) && tot.listed ? tot.taken / tot.listed : null;
    const kpis = h("div", { class: "hx-kpis six" },
      stat("Periods", int(tot.periods), tot.first ? `${tot.first} → ${tot.last}` : ""),
      stat("Options listed", int(tot.listed), isNum(tot.keys) ? `${int(tot.keys)} distinct keys` : ""),
      stat("Options taken", isNum(tot.taken) ? int(tot.taken) : "—", isNum(taken) ? `${(100 * taken).toFixed(taken < 0.1 ? 1 : 0)}% of the options` : "not recorded"),
      stat("Units bought", isNum(tot.units) ? int(tot.units) : "—", `mean price ${money(tot.price_mean)} · cost ${money(tot.cost_mean)}`),
      stat("Realised profit", isNum(tot.profit_sum) ? h("span", { class: signCls(tot.profit_sum) }, money(tot.profit_sum)) : "—",
        D.profit_basis === "taken" ? "of the options taken" : D.profit_basis === "labelled" ? "summed over every labelled option" : "no profit column yet"),
      stat("Labelled", isNum(tot.labelled) ? pct(tot.labelled) : "—", isNum(tot.labelled_rows) ? `${int(tot.labelled_rows)} rows with a realised profit` : ""));
    const notes = (D.notes || []).length ? h("ul", { class: "hx-notes" }, D.notes.map(x => h("li", null, x))) : null;
    const found = Object.entries(D.columns_found || {});
    const how = h("details", { class: "hx-how" }, h("summary", { tip: "Which column of the collected menus fed each figure" }, "How the columns were read"),
      h("p", { class: "small" }, found.map(([role, col], i) => [i ? " · " : "", h("span", { class: "muted" }, `${role} ← `), h("code", null, col)]),
        (D.missing || []).length ? h("span", { class: "muted" }, ` · not found: ${D.missing.join(", ")}`) : ""));
    const chartEl = h("div", { class: "hx-chart gen" });
    const series = [];
    const byDeal = has("keys");
    const panes = [{ h: 120, yfmt: int, zero: true, floor0: true, ticks: 2, series: [
      { type: "bar", y: rows.map(r => byDeal ? r.keys : r.listed), color: C.blue, opacity: 0.55, w: 0.72 }] }];
    series.push([C.blue, byDeal ? "deals listed (keys)" : "options listed"]);
    if (has("taken")) {
      panes.push({ h: 84, yfmt: int, zero: true, floor0: true, ticks: 2, series: [{ type: "bar", y: rows.map(r => r.taken), color: C.gold, opacity: 0.95, w: 0.5 }] });
      series.push([C.gold, "options taken"]);
    }
    if (has("price_mean") || has("cost_mean")) {
      panes.push({ h: 130, yfmt: v => fmt(v), series: [
        ...(has("price_mean") ? [{ type: "line", y: rows.map(r => r.price_mean), color: C.gold, width: 1.6, dots: true }] : []),
        ...(has("cost_mean") ? [{ type: "line", y: rows.map(r => r.cost_mean), color: C.cyan, width: 1.6, dots: true }] : [])] });
      if (has("price_mean")) series.push([C.gold, "mean price", "thin"]);
      if (has("cost_mean")) series.push([C.cyan, "mean cost", "thin"]);
    }
    if (has("profit_sum")) {
      panes.push({ h: 140, yfmt: v => int(v), zero: true, series: [{ type: "line", y: rows.map(r => r.profit_sum), color: C.up, width: 1.8, dots: true, dotR: 2.4,
        dotColorOf: (i, v) => v >= 0 ? C.up : C.down, area: true }] });
      series.push([C.up, D.profit_basis === "taken" ? "realised profit of the options taken" : "profit of the labelled options", "thin"]);
    }
    const xl = r => D.bucket_used === "day" ? [r.period.slice(5), r.period.slice(0, 4)] : D.bucket_used === "week" ? [r.period.slice(5), "week"] : [r.period, ""];
    const tip = i => {
      const r = rows[i];
      return h("div", null, h("div", { class: "xc-th" }, h("b", null, D.bucket_used === "week" ? `Week of ${r.period}` : r.period)),
        h("div", { class: "xc-kv" }, kv("Options listed", `${int(r.listed)}${isNum(r.keys) ? ` · ${int(r.keys)} keys` : ""}`),
          kv("Options taken", isNum(r.taken) ? int(r.taken) : "—"), kv("Units bought", isNum(r.units) ? int(r.units) : "—"),
          kv("Mean price", money(r.price_mean)), kv("Mean cost", money(r.cost_mean)),
          kv("Profit", isNum(r.profit_sum) ? money(r.profit_sum) : "—", signCls(r.profit_sum)), kv("In profit", pct(r.profitable)),
          kv("Labelled", pct(r.labelled)), isNum(r.sold) ? kv("Units sold", int(r.sold)) : [], isNum(r.revenue) ? kv("Revenue", money(r.revenue)) : []));
    };
    const cols = [["period", "Period"], ["listed", "Listed"], ["keys", "Keys"], ["taken", "Taken"], ["units", "Units"], ["price_mean", "Mean price"],
      ["cost_mean", "Mean cost"], ["profit_sum", "Profit"], ["profitable", "In profit"], ["labelled", "Labelled"], ["sold", "Sold"], ["revenue", "Revenue"]]
      .filter(([k]) => k === "period" || k === "listed" || has(k));
    const COLTIP = { listed: "Option rows on the menu (one per deal and quantity)", keys: "Distinct deals (keys) on the menu", taken: "Options the business actually took (historically_chosen)",
      units: "Units bought: the quantity of the options taken", price_mean: "Mean sale price per unit of the deals listed", cost_mean: "Mean landed cost per unit of the deals listed",
      profit_sum: D.profit_basis === "taken" ? "Realised profit of the options taken" : "Profit summed over every labelled option", profitable: "Share of those options that made money",
      labelled: "Share of the options with a realised profit on record", sold: "Units sold in the period (sales tape)", revenue: "Units sold × price (sales tape)" };
    const cellOf = (k, r) => {
      const v = r[k];
      if (k === "period") return h("td", { class: "mono small" }, D.bucket_used === "week" ? `w/c ${v}` : v);
      if (k === "price_mean" || k === "cost_mean" || k === "revenue") return h("td", { class: "num" }, money(v));
      if (k === "profit_sum") return h("td", { class: "num " + signCls(v) }, money(v));
      if (k === "profitable" || k === "labelled") return h("td", { class: "num" }, pct(v));
      return h("td", { class: "num" + (isNum(v) ? "" : " muted") }, int(v));
    };
    put(body, kpis, notes,
      h("div", { class: "card" }, h("div", { class: "hx-ch-head" }, h("h3", { class: "hx-ch-title" }, `The collected history, ${BUCKET_TEXT[D.bucket_used] || ""}`),
        h("span", { class: "hx-hint" }, TOUCH ? "tap a period for its values" : "hover a period for its values")), chartEl,
      h("div", { class: "hx-legend" }, series.map(([c, l, cls]) => h("span", null, h("i", { class: cls || null, style: { background: c } }), l))), how),
      h("div", { class: "card" }, h("h3", null, "Periods ", sub(`${n} shown, newest first${D.truncated ? ` — the last ${n} of ${int(D.periods_total)}` : ""}`)),
        h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tr", null, cols.map(([k, l]) => h("th", { class: k === "period" ? null : "num", tip: COLTIP[k] || null }, l))),
          [...rows].reverse().map(r => h("tr", null, cols.map(([k]) => cellOf(k, r))))))));
    chart(chartEl, { n, panes, xlab: i => xl(rows[i]), tip, label: "The collected market history", minSlot: (chartEl.clientWidth || 800) < 600 ? 14 : 3 });
  }
  renderChips();
  load();
  life.on(onBus("state", ev => { if (ev.business_id === b.id && ev.text === "data" && life.alive()) load(true); }));
}

function svgIcon() {
  const s = svg("svg", { width: 64, height: 48, viewBox: "0 0 64 48", class: "hx-emptyicon", "aria-hidden": "true" });
  [[8, 20, 34, 24, 30, 1], [20, 14, 30, 18, 26, 0], [32, 10, 26, 12, 22, 1], [44, 6, 22, 9, 16, 1], [56, 4, 18, 6, 12, 0]].forEach(([x, hi, lo, a, bb, up]) => {
    svg("line", { x1: x, x2: x, y1: hi, y2: lo + 10, class: up ? "u" : "d" }, s);
    svg("rect", { x: x - 3.5, y: a, width: 7, height: bb - a + 8, rx: 1.5, class: up ? "u" : "d" }, s);
  });
  return s;
}
