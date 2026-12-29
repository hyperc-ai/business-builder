import { $, api, h, md, toast, modal, confirmAction, steerBox, levelPips, badges, statusDot, sw, bar, stat, usd, ago,
  when, num, int, isNum, STATUS_TEXT, debounce, llmCost, liveAgo, setText, setTip, ageWatch, ageOf, workBar, meterBar,
  pctText, spendOf, signedUsd, syncPhase, PAGE, stale, onLeave, busy, guard, failed, apiErrorHooks, safeUrl, cartHref, attnRise,
  drafts, restoreDrafts, redrawWhenFree, lineDiff, showTip, liveUntil, statSpark, miniSpark, lifecycle,
  linkQuestions, clipWords } from "./core.js";
import * as core from "./core.js";
import { confidenceLabel } from "./confidence.js";
import { G, refreshBusinesses, openCreatedBusiness, allowanceBlock, LIVE_FIT, bizAttn, fitWaitText, tasksUrgent, pfReady, pfIds, pfWords, archiveFlow, badgeLead,
  runOffWords, runOffOk, betweenParts, betweenRobot, betweenNamesCollection, betweenTip } from "./app.js";
import { openRun } from "./console.js";
import { actBtn, said } from "./taskact.js";
import { dot, hasForm, isAsk, isOpen, offerBtn, plain, regBox } from "./register.js";
import { seniorButton, seniorBar, runCost, reviewsCard, reviewLink, reviewBanner } from "./senior.js";
import { runProposal, sendButton } from "./answers.js";
import { autopilotDialog } from "./autopilot.js";
import { p34Settings } from "./p34-settings.js";
import { chip as unsettledChip } from "./unsettled.js";
export { runProposal };

let V = null;
const predictionNote = (n, bid, opts) => typeof core.predictionNotice === "function" ? core.predictionNotice(n, bid, opts) : null;

const isGone = e => !!e && e.status === 404 && /unknown business/i.test(String(e.message || ""));
apiErrorHooks.push(e => { if (isGone(e) && V && !V.left && !V.gone) { goneView(V); return true; } return false; });

function showGone(main, name) {
  main.replaceChildren(h("div", { class: "banner warn bizgone" }, h("div", { class: "grow" }, h("b", null, "This business was deleted. "),
    name ? `“${name}” is no longer in your list — its robots stopped and its folder is in the app's trash.` : "It is no longer in your list."),
    h("a", { class: "btn sm primary", href: "#/", tip: "Back to the list of your businesses" }, "Back to your businesses")));
}
function goneView(v) {
  if (!v || v.gone || v.left) return;
  v.gone = true;
  if (v.live) v.live.alive = false;
  showGone(v.main, v.b && v.b.name);
  refreshBusinesses().catch(() => {  });
}

const RAIL = [
  ["", [["tasks", "Tasks"], ["overview", "Overview"]]],
  ["Setup", [["instrument", "Instrument"], ["market", "Market"], ["costs", "Cost structure"], ["data", "Data"], ["risk", "Risk"], ["schedule", "Schedule"]]],
  ["Each menu", [["history_menus", "History"], ["menus", "Menus"], ["portfolios", "Portfolios"]]],
  ["", [["positions", "Positions"], ["execute", "Execute"], ["pictures", "Pictures"]]],
  ["", [["connect", "Your Agent"], ["documents", "Documents"]]],
];
const MORE = [["robots", "Robots"], ["catalog", "Unit catalog"], ["history", "Market history"],
  ["trades", "All trades (old view)"], ["browser", "Browser"], ["settings", "Settings"]];
const TABS = [...RAIL.flatMap(([, tabs]) => tabs), ...MORE, ["checklist", "Tasks"], ["analyst", "Advanced Analytics"]];
const UNDER = { checklist: "tasks", analyst: "history_menus" };
const menuTab = id => UNDER[id] || id;
const TAB_TIPS = {
  tasks: "What needs you on this business, what its robots do now and their plan for the coming days — the robot's "
    + "questions (answering resumes it) and checklist, with the setup steps on top",
  overview: "This business at a glance: the workflow map, the robot, spend and the latest numbers",
  instrument: "The business's instrument — one route of HyperC's P34 grammar (operating policy, buy and sell arrangements) "
    + "with its deployment terms and the capital freeze: the current one, the explorer to configure a draft, assess it for "
    + "this business and commit it",
  market: "The business description P34 is sent (the robot's proposals, the full text and its parameters), the decision line item, variants of this market, and the .md for another assistant",
  costs: "Every cost of operating the business — buying, venue fees, payment, shipping and 3PL, holding, returns, taxes, "
    + "data and customer acquisition: described by the robot in its own Discover step, edited by you; a change "
    + "re-assembles the menus before the next fit",
  data: "Data collection: versions, growth, collectors and whether the tables are ready for P34",
  risk: "The risk strategy: who decides, which outcomes P34 learns from, how sure it must be, how much is bought, "
    + "and what was tried",
  schedule: "When menus are assembled, the market's key events, and how long each step takes",
  "history_menus": "The historical menus P34 learns from, with their deals and outcomes, and Advanced Analytics",
  menus: "Each menu: its steps, its offers, the items left out because you hold them and its P34 fit attempts",
  portfolios: "What each menu proposed, what you placed, and how each placed portfolio is monitored",
  positions: "Your positions by the portfolio they were placed in, ordered by maturity — status, time and volume realized, P&L, each position's price plot — and the items held out of new carts",
  execute: "How far this business runs by itself, and where every bought portfolio is now: the steps and who carries each one out, "
    + "selling and its prices, the partners, their accounts and messages",
  pictures: "The pictures and texts of your listings. The ones that need your look come first. Add your own photos, and say what a "
    + "supplier allowed you to use",
  checklist: "Things only you can do — registrations, keys, opening a cart and paying",
  robots: "Every robot run and monitor of this business",
  catalog: "The unit catalogue and the P34 tables exactly as they are submitted",
  history: "The market's history: collected data, order book, your trades over time",
  trades: "The older all-in-one view: trades, positions, P34 fits and the latest selection",
  browser: "The business's live browser — take control for logins, 2FA and payments",
  connect: "Your Agent — attach your own external AI agent (Claude Code, Codex, ChatGPT…) to this business",
  documents: "Ask Business chat to prepare a business plan, executive summary, investor slides or bank financing package and download past versions",
  settings: "Name, autopilot, the passwords and keys it uses, publishing, rework, clone and delete",
};
const LAZY_TABS = {
  "history_menus": async (box, b) => (await import("./historymenus.js")).renderHistoryMenus(box, b, V),
  history: async (box, b) => (await import("./history.js")).renderHistory(box, b, V),
  connect: async (box, b) => (await import("./connect.js")).renderConnect(box, b, V),
  documents: async (box, b) => (await import("./documents.js")).renderDocuments(box, b, V, G.boot?.viewer?.guest),
  instrument: async (box, b) => (await import("./instrument.js")).renderInstrument(box, b, V),
  market: async (box, b) => (await import("./market.js")).renderMarket(box, b, V),
  costs: async (box, b) => (await import("./costs.js")).renderCosts(box, b, V),
  risk: async (box, b) => (await import("./risk.js")).renderRisk(box, b, V, { guest: !!(G.boot && G.boot.viewer && G.boot.viewer.guest) }),
  schedule: async (box, b) => (await import("./schedule.js")).renderSchedule(box, b, V),
  menus: async (box, b) => (await import("./menus.js")).renderMenus(box, b, V),
  portfolios: async (box, b) => (await import("./portfolios.js")).renderPortfolios(box, b, V),
  positions: async (box, b) => (await import("./positions.js")).renderPositions(box, b, V),
  execute: async (box, b) => (await import("./execute.js")).renderExecute(box, b, V),
  pictures: async (box, b) => (await import("./pictures.js")).renderPictures(box, b, V),
  analyst: async (box, b) => (await import("./analyst.js")).renderAnalyst(box, b, V),
};

export const DEFAULT_TAB = "tasks";
function tabOf(tab) {
  if (tab === "orderbook") return "history";
  if (tab === "exit") return "execute";
  if (tab === "description") return "market";
  return TABS.some(([id]) => id === tab) ? tab : DEFAULT_TAB;
}
function oldDescriptionLink(bid, tab, params) {
  if (tab !== "description") return params;
  const ps = new URLSearchParams(params ? params.toString() : "");
  ps.set("show", "description");
  ps.set("edit", "1");
  try { history.replaceState(null, "", `#/b/${bid}/market?${ps}`); } catch {  }
  return ps;
}

function oldExitLink(bid, tab, params) {
  if (tab !== "exit") return params;
  const ps = new URLSearchParams(params ? params.toString() : "");
  ps.set("show", "selling");
  try { history.replaceState(null, "", `#/b/${bid}/execute?${ps}`); } catch {  }
  return ps;
}

function oldHistoryLink(bid, tab, params) {
  if (tab !== "menus" || !params || params.get("view") !== "history") return { tab, params };
  const ps = new URLSearchParams(params.toString());
  ps.delete("view");
  tab = "history_menus";
  try { history.replaceState(null, "", `#/b/${bid}/${tab}${ps.size ? "?" + ps : ""}`); } catch {  }
  return { tab, params: ps };
}

function armView(v) {
  onLeave(() => { v.left = true; if (v.live) v.live.alive = false; });
  v.redraw = redrawWhenFree(() => v.body, () => renderTab());
  lifecycle(v.headEl).every(300000, () => { if (V === v && v.b.collecting && !document.hidden) collectHead(); });
}

export async function renderBusiness(main, bid, tab, params) {
  const nav = PAGE.nav;
  ({ tab, params } = oldHistoryLink(bid, tab, params));
  params = oldExitLink(bid, tab, oldDescriptionLink(bid, tab, params));
  tab = tabOf(tab);
  const known = (G.businesses || []).find(x => x.id === bid);
  const wait = main.appendChild(h("div", { class: "tabload-slot" }));
  loading(wait, bid, known && known.name ? `“${known.name}”` : "the business");
  let b;
  try { b = await api(`businesses/${bid}`); }
  catch (e) {
    loaded(wait); wait.remove();
    if (stale(nav)) return null;
    if (isGone(e)) { showGone(main); return null; }
    throw e;
  }
  loaded(wait); wait.remove();
  if (stale(nav)) return null;
  if (V && V.live) V.live.alive = false;
  const lanes = V && V.bid === bid ? V.lanes : null;
  const v = V = { bid, tab, b, main, params, dirty: false, seq: 0, lanes, hdr: { flipping: null, renaming: false } };
  main.innerHTML = "";
  main.classList.add("bizmode");
  main.appendChild(h("div", { class: "bizpage" }, v.headEl = h("div", { class: "bizhead" }),
    h("aside", { class: "bizside" }, v.tabsEl = h("div", { class: "bizmenu" })),
    v.cmdEl = h("div", { class: "bizcmd" }), v.body = h("div", { class: "bizbody" })));
  armView(v);
  renderHead(); renderCmd(); renderTabs();
  if (tab !== "overview") loadLanes(v).then(wf => { if (wf) renderTabs(); }).catch(() => {  });
  await renderTab();
  return view();
}

const view = () => ({ onState, bid: V && V.bid, switchTab });

function switchTab(tab, params) {
  const v = V;
  if (!v || v.gone || !v.headEl || !v.headEl.isConnected || !v.body || !v.body.isConnected) return null;
  ({ tab, params } = oldHistoryLink(v.bid, tab, params));
  params = oldExitLink(v.bid, tab, oldDescriptionLink(v.bid, tab, params));
  tab = tabOf(tab);
  const nv = V = { ...v, tab, params, left: false, live: null, browserRefresh: null, dirty: false, moreOpen: undefined };
  if (tab === "checklist" && nv.tq) nv.tq = { ...nv.tq, atChecklist: false };
  armView(nv);
  nv.main.scrollTop = 0;
  renderTabs();
  paintInstrumentBanner(nv);
  if (!nv.lanes && tab !== "overview") loadLanes(nv).then(wf => { if (wf) renderTabs(); }).catch(() => {  });
  nv.body.replaceChildren();
  renderTab();
  return view();
}

async function loadLanes(v = V) {
  let wf;
  try { wf = await api(`businesses/${v.bid}/workflow`); }
  catch (e) { if (isGone(e)) throw e; wf = v.lanes || { lanes: [] }; }
  if (V !== v || v.left || v.gone) return null;
  v.lanes = wf && Array.isArray(wf.lanes) ? wf : { lanes: [] };
  return v.lanes;
}

export function onBusinessState() {  }

const refreshers = {};
function soon(key, fn, ms = 700) { (refreshers[key] ||= debounce(fn, ms))(); }

async function reloadB(v = V) {
  const b = await api(`businesses/${v.bid}`);
  if (V !== v || v.left || v.gone) return false;
  v.b = b;
  return true;
}

const headSig = b => JSON.stringify([b.status, b.status_reason, b.collecting, (b.attention_link || {}).task, b.between]);
function headIfChanged(v) { if (V === v && !v.hdr.renaming && headSig(v.b) !== v.headSig) renderHead(); }
function collectHead() {
  soon("collect", () => refreshView(async v => {
    if (!await reloadB(v)) return;
    const changed = headSig(v.b) !== v.headSig;
    headIfChanged(v);
    if (changed && COLLECT_TABS.includes(v.tab)) v.redraw();
  }));
}

function refreshView(fn) {
  const v = V;
  if (!v || v.left || v.gone) return;
  fn(v).catch(e => { if (isGone(e)) goneView(v); });
}

function onState(ev) {
  if (!V || V.left || V.gone || (ev.business_id && ev.business_id !== V.bid)) return;
  const what = ev.text;
  if (what === "businesses") soon("exists", () => refreshView(reloadB));
  if (["business", "runs", "usage"].includes(what)) soon("head", () => refreshView(async v => {
    if (!await reloadB(v)) return;
    if (!v.hdr.renaming) renderHead();
    renderTabs(); if (v.tab === "overview" || v.tab === "robots") v.redraw();
  }));
  if ((what === "browser" || what === "tasks") && V.tab === "browser" && V.browserRefresh) soon("browser", () => V && V.browserRefresh && V.browserRefresh(), 400);
  if ((STATE_TABS[what] || []).includes(V.tab)) soon("tab:" + V.tab, () => refreshView(async v => {
    if (what === "description" && v.dirty) { toast("The description changed on disk — reload the tab to see it."); return; }
    if (what === "market" && v.dirty) return;
    if (await reloadB(v)) { v.redraw(); headIfChanged(v); }
  }));
  if (["data", "datastream"].includes(what) && V.b && V.b.collecting && !(STATE_TABS[what] || []).includes(V.tab)) collectHead();
  if (["tasks", "checklist", "trades", "fits", "menus", "risk", "portfolios", "costs", "positions", "exit", "process"].includes(what)) soon("tabs", () => refreshView(async v => { if (await reloadB(v)) renderTabs(); }));
  if (what === "instrument" || (what === "changes" && V.b && V.b.instrument && V.b.instrument.change))
    soon("insbanner", () => refreshView(async v => { if (await reloadB(v)) { paintInstrumentBanner(v); renderTabs(); } }));
  if (LANE_STATES.includes(what) && V.tab !== "overview") soon("lanes", () => refreshView(async v => { if (await loadLanes(v)) renderTabs(); }));
}
const STATE_TABS = { data: ["data", "history_menus", "overview", "tasks", "checklist", "risk"], fits: ["trades", "overview", "menus", "history_menus", "tasks", "checklist", "risk"],
  trades: ["trades", "history_menus", "overview", "portfolios", "tasks", "checklist", "risk"],
  tasks: ["tasks", "checklist", "overview", "menus", "history_menus", "portfolios", "execute", "costs", "risk"], checklist: ["tasks", "checklist", "overview"], description: ["market"],
  monitors: ["robots", "portfolios", "tasks", "checklist"], market: ["market", "overview", "instrument"],
  instrument: ["instrument", "market", "overview"], changes: ["instrument", "costs", "risk"],
  datastream: ["data", "history_menus", "overview"], schedule: ["schedule", "overview", "tasks", "checklist"],
  menus: ["menus", "history_menus", "overview", "tasks", "checklist"], attempts: ["menus", "history_menus", "overview"],
  portfolios: ["portfolios", "overview", "trades", "positions", "execute", "tasks", "checklist", "risk"],
  positions: ["positions", "overview", "execute"], runs: ["menus", "history_menus", "schedule", "positions", "data", "tasks", "checklist", "execute", "costs", "risk"], notes: ["robots"],
  plan: ["tasks", "checklist"],
  chat_tasks: ["schedule", "documents"],
  business: ["menus", "history_menus", "schedule", "positions", "data", "tasks", "checklist", "portfolios", "execute"],
  costs: ["costs"],
  risk: ["risk", "history_menus", "data"],
  exit: ["execute", "positions"],
  process: ["execute"] };
const COLLECT_TABS = [...STATE_TABS.datastream, "schedule", "tasks", "checklist"];
const LANE_STATES = ["menus", "attempts", "portfolios", "positions", "schedule", "market", "datastream", "business", "runs"];

const BANNER_TABS = ["overview", "tasks", "checklist", "schedule"];

const PENCIL = () => {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("width", "15"); s.setAttribute("height", "15"); s.setAttribute("aria-hidden", "true");
  s.innerHTML = '<path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-4-4L4 16z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M13.5 6.5l4 4" stroke="currentColor" stroke-width="1.8"/>';
  return s;
};

const pageOf = v => (V && V.hdr === v.hdr && !V.left && !V.gone ? V : null);

async function rename(name) {
  if (!name) { toast("The name cannot be empty.", "error"); return false; }
  const v = V;
  try {
    const r = await api(`businesses/${v.bid}`, { method: "PATCH", body: { name } });
    let cur = pageOf(v);
    if (cur) { cur.b = { ...cur.b, name: r.name }; await reloadB(cur); }
    toast(`Renamed to “${r.name}”`, "success");
    refreshBusinesses();
    cur = pageOf(v);
    return !!cur;
  } catch (e) { failed(e); return false; }
}

function flagSwitch(which, f, onflip) {
  const inp = h("input", { type: "checkbox", role: "switch", checked: !!f.on, disabled: f.locked || V.hdr.flipping ? true : null,
    "aria-label": f.label, onchange: e => onflip(which, e.target.checked) });
  const info = h("button", { type: "button", class: "flaginfo", "aria-label": `About ${f.label}: ${f.tip}`, "data-tip": f.tip,
    onclick: e => { e.preventDefault(); e.stopPropagation(); showTip(info, f.locked || f.tip); } }, "i");
  return h("div", { class: `flag ${which} ${f.on ? "on" : "off"}` },
    h("label", { class: "flipsw" }, inp, h("span", { class: "tr", tip: f.locked || f.tip }, h("span", { class: "kn" })),
      h("span", { class: "fst", "aria-hidden": "true" }, f.on ? "ON" : "OFF")),
    h("div", { class: "flaglbl" }, h("span", null, f.label), info));
}

function flagBox(b) {
  const fl = b.flags || { data: { on: false, label: "DATA", tip: "" }, run: { on: false, label: "RUN", tip: "" }, state: "off" };
  return h("div", { class: `flagbox ${fl.state}`, role: "group", "aria-label": "DATA and RUN switches", tip: fl.line },
    flagSwitch("data", fl.data, flip), flagSwitch("run", fl.run, flip));
}

function focusedFlag() {
  const f = document.activeElement && document.activeElement.closest && document.activeElement.closest(".flagbox .flag");
  return f ? (f.classList.contains("data") ? "data" : "run") : null;
}

function paintFlags(v = V) {
  const old = v.headEl && v.headEl.querySelector(".flagbox");
  if (!old) return;
  const had = focusedFlag(), box = flagBox(v.b);
  old.replaceWith(box);
  if (had) { const i = box.querySelector(`.flag.${had} input`); if (i) i.focus(); }
}

async function flip(which, on) {
  const v = V;
  if (v.hdr.flipping) return;
  v.hdr.flipping = which;
  paintFlags(v);
  try {
    const r = await api(`businesses/${v.bid}/flags`, { body: { [which]: on } });
    let cur = pageOf(v);
    if (!cur) return;
    toast(r.said, "success");
    cur.b = { ...cur.b, flags: r.flags };
    cur.hdr.flipping = null;
    await reloadB(cur);
    cur = pageOf(v);
    if (!cur) return;
    if (cur.hdr.renaming) paintFlags(cur); else renderHead();
    refreshBusinesses(); if (BANNER_TABS.includes(cur.tab)) renderTab();
  } catch (e) {
    failed(e);
  } finally {
    const cur = pageOf(v);
    if (v.hdr.flipping) {
      v.hdr.flipping = null;
      if (cur) { if (cur.hdr.renaming) paintFlags(cur); else renderHead(); }
    }
  }
}

function betweenHead(b) {
  if (!b.between || !b.between.scheduled) return null;
  const named = betweenNamesCollection(b);
  return h("span", { class: "statusline wf-collect wf-between", tip: betweenTip(b), style: { maxWidth: named ? "88ch" : "64ch" } },
    betweenParts(b.between, named ? b.collecting.state : null));
}

function collectWords(b, lead) {
  if (!b.collecting) return null;
  return h("span", { class: "statusline wf-collect", tip: [lead ? lead.tip : "", b.collecting.tip].filter(Boolean).join("\n"),
    style: { maxWidth: "52ch" } },
    h("i", { class: `wf-dot ${b.collecting.state}` }),
    lead ? runOffWords(b, { bold: !!lead.instead_of_status }) : h("span", null, b.collecting.label));
}

function renderHead() {
  const b = V.b;
  const working = b.active_runs.length > 0;
  const collectOn = !!(b.collecting && b.collecting.on);
  V.headSig = headSig(b);
  const fl = b.flags || {};
  const had = focusedFlag();
  const ctl = [];
  if (b.status === "escalated") ctl.push(escalationTask(b, "btn primary") || h("button", { class: "btn primary", tip: ESC_RESUME_TIP, onclick: busy(() => act("resume")) }, "Resume"));
  V.hdr.renaming = false;
  const nameRow = h("div", { class: "row namerow" });
  const showName = () => nameRow.replaceChildren(h("h1", { class: "bizname" }, b.name),
    h("button", { class: "btn ghost sm icon", "aria-label": "Rename this business", tip: "Rename this business", onclick: editName }, PENCIL()),
    ...badges(b.badges), levelPips(b.market_level || 0));
  const editName = () => {
    V.hdr.renaming = true;
    const inp = h("input", { type: "text", value: b.name, maxlength: 80, class: "nameedit", "aria-label": "Business name" });
    const save = async () => {
      const v = inp.value.trim();
      if (v === b.name) return cancel();
      if (await rename(v)) { V.hdr.renaming = false; renderHead(); }
      else inp.focus();
    };
    const cancel = () => { V.hdr.renaming = false; showName(); };
    inp.addEventListener("keydown", e => {
      if (e.key === "Enter") { e.preventDefault(); save(); }
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); }
    });
    nameRow.replaceChildren(inp,
      h("button", { class: "btn sm primary", tip: "Save the new name (Enter) — the sidebar, Home and the robot's instructions use it", onclick: busy(save) }, "Save"),
      h("button", { class: "btn sm ghost", tip: "Keep the current name (Escape)", onclick: cancel }, "Cancel"));
    inp.focus(); inp.select();
  };
  showName();
  const lead = badgeLead(b), alone = !!(lead && lead.instead_of_status);
  const atWork = alone && working ? h("span", { class: `sd ${b.status} busy`, role: "img", "aria-label": lead.at_work || null,
    title: lead.at_work || null }) : null;
  V.headEl.innerHTML = "";
  V.headEl.appendChild(h("div", { class: "pagehead withflags" },
    flagBox(b),
    h("div", { class: "grow" },
      nameRow,
      h("div", { class: "row small dim", style: { marginTop: ".3rem" } },
        alone ? atWork : statusDot(b.status, working || (b.status === "waiting_data" && collectOn)),
        alone ? null : h("b", null, b.started || b.archived ? STATUS_TEXT[b.status] || b.status : "Not started"),
        alone ? collectWords(b, lead) : null,
        b.status_reason ? h("span", { class: "statusline", title: b.status_reason, style: { maxWidth: "52ch" } }, "— " + b.status_reason) : null,
        alone || betweenNamesCollection(b) ? null : collectWords(b, lead),
        betweenHead(b),
        h("span", { class: "muted statusline", title: b.folder, style: { maxWidth: "60ch" } }, `· ${b.market_name} · ${b.folder}`)),
      fl.hold ? h("div", { class: "row small flaghold" + (runOffOk(b) ? " calm" : "") }, h("span", { class: "pausesign", "aria-hidden": "true" }), h("span", null, fl.hold)) : null),
    ctl.length ? h("div", { class: "row" }, ...ctl) : null));
  const ab = archivedBanner(b);
  if (ab) V.headEl.appendChild(ab);
  V.headEl.appendChild(h("div", { class: "insbannerslot" }));
  paintInstrumentBanner(V);
  if (!!V.cmdArchived !== !!b.archived) renderCmd();
  if (had) { const i = V.headEl.querySelector(`.flag.${had} input`); if (i) i.focus(); }
}

function archivedBanner(b) {
  const a = b.archived && b.archive;
  if (!a || !a.banner) return null;
  return h("div", { class: "banner info archbanner" }, h("div", { class: "grow" }, h("b", null, a.banner.title, " "), a.banner.text),
    h("button", { class: "btn primary sm", tip: a.tip, onclick: busy(async () => { if (await archiveFlow(b.id)) await refreshPage(); }) }, a.label));
}

function instrumentBanner(b, tab) {
  const c = b && b.instrument && b.instrument.change;
  const tabs = (c && c.stale_tabs) || [];
  if (!c || tab === "instrument" || !(tabs.includes(tab) || tabs.includes(menuTab(tab)))) return null;
  return h("div", { class: "banner info insbanner", role: "status", "data-change": c.id },
    h("div", { class: "grow" }, h("b", null, c.lead, " "), c.text, c.wait ? h("div", { class: "small dim" }, c.wait) : null),
    h("a", { class: "btn sm", href: c.url }, c.open));
}
function paintInstrumentBanner(v = V) {
  const slot = v && v.headEl && v.headEl.querySelector(".insbannerslot");
  if (slot) slot.replaceChildren(...[instrumentBanner(v.b, v.tab)].filter(Boolean));
}

async function refreshPage(v = V) {
  if (!await reloadB(v)) return;
  renderHead(); renderCmd(); renderTabs(); renderTab();
}

async function act(op, body = {}) {
  const v = V;
  try {
    const r = await api(`businesses/${v.bid}/${op}`, { body });
    if (V !== v) return;
    v.b = { ...v.b, ...r };
    if (!await reloadB(v)) return;
    renderHead(); refreshBusinesses(); if (BANNER_TABS.includes(v.tab)) renderTab();
  } catch (e) { failed(e); }
}

async function doAction(action, steer = "") {
  try {
    const r = await api(`businesses/${V.bid}/action`, { body: { action, steer } });
    if (r.ok === false) { toast(r.detail || "Not started", "error"); return false; }
    toast("Robot instructed — watch it in the thinking console.", "success"); if (r.run_id) openRun(r.run_id);
    return true;
  } catch (e) { failed(e); return false; }
}

const ACTION_LABEL = {
  instruct_robot: "Instruct the robot", adjust_description: "Adjust the description", set_parameter: "Set a parameter",
  start_robot: "Start the robot", add_data_sources: "Add data sources", add_deal_sources: "Add deal sources",
  prefilter_deals: "Pre-filter deals", add_features: "Add features", refresh_data_status: "Update data status",
  fit_now: "Fit with P34 now", recompute: "Assemble a new menu now", research_execution: "Research execution",
  update_scheme: "Update the scheme",
  set_autopilot: "Switch autopilot", set_cadence: "Set the cadence", pause_business: "Pause the business",
  resume_business: "Resume the business", rework: "Rework the approach", simplify: "Simplify the approach",
  clone_business: "Clone the business", delete_business: "Delete the business", publish_market: "Publish the market",
  answer_question: "Answer a question", add_credential: "Add a credential", explain_status: "Explain", open_tab: "Open",
  rename_business: "Rename the business", adjust_schedule: "Adjust the schedule", switch_flags: "Switch DATA / RUN",
};

const CMD_HINT = "Tell the robot what to do with this business — e.g. “find more history”, “only h10 sessions”, “why did P34 pick nothing?”";
const chatHere = () => { const c = G.chat; return c && V && c.bid === V.bid && c.available && c.words ? c.words : null; };
const cmdHint = () => (chatHere() && chatHere().cmd_placeholder) || CMD_HINT;
core.onBus("bch:state", () => { if (V && V.cmdInp && V.cmdInp.isConnected) V.cmdInp.placeholder = cmdHint(); });
function askChatButton(text) {
  const w = chatHere();
  if (!w || !w.ask_chat) return null;
  return h("button", { class: "btn sm", type: "button", "data-tip": w.ask_chat,
    onclick: () => core.bus.dispatchEvent(new CustomEvent("bch:open", { detail: { bid: V && V.bid, text } })) }, w.ask_chat);
}

function renderCmd() {
  V.cmdArchived = !!V.b.archived;
  if (V.b.archived) { V.cmdEl.innerHTML = ""; return; }
  const inp = V.cmdInp = h("input", { type: "text", placeholder: cmdHint() });
  const out = h("div");
  let mapping = false;
  const go = async () => {
    const text = inp.value.trim(); if (!text || mapping) return;
    mapping = true;
    out.innerHTML = ""; out.appendChild(h("div", { class: "small muted", style: { margin: "-6px 0 12px" } }, "Mapping to an operation…"));
    try { showAction(out, await api("navigate", { body: { text, business_id: V.bid } }), text, inp); }
    catch (e) { out.innerHTML = ""; failed(e); }
    finally { mapping = false; }
  };
  inp.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
  V.cmdEl.innerHTML = "";
  V.cmdEl.append(h("div", { class: "cmdbar" }, inp, h("button", { class: "btn primary", tip: "Map your words to one allowed operation for this business — you confirm it before anything happens", onclick: busy(go) }, "Go")), out);
}

function argText(a) {
  return Object.entries(a.args || {}).filter(([k, v]) => v !== "" && v !== null && v !== undefined && k !== "suggestions").map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ");
}

function showAction(out, a, text, inp) {
  out.innerHTML = "";
  if (a.action === "no_business_action") {
    const bid = V.bid;
    out.appendChild(h("div", { class: "actioncard none" },
      h("b", null, a.none_label || ""), h("div", { class: "small dim" }, a.args.reason || ""),
      h("div", { class: "row", style: { marginTop: ".5rem" } }, (a.args.suggestions || []).map(s => h("span", { class: "chip", tip: "Put this suggestion into the command bar — press Go to send it", onclick: () => { inp.value = s; inp.focus(); } }, s))),
      a.route_offer ? h("div", { class: "row", style: { marginTop: ".5rem" } },
        sendButton(bid, text, a.route_offer, () => { out.innerHTML = ""; if (inp.value.trim() === text) inp.value = ""; }),
        askChatButton(text),
        h("button", { class: "btn ghost sm", tip: "Do nothing — the robot is not told", onclick: () => out.innerHTML = "" }, "Cancel"))
        : chatHere() ? h("div", { class: "row", style: { marginTop: ".5rem" } }, askChatButton(text)) : null));
    return;
  }
  if (a.action === "explain_status") {
    out.appendChild(h("div", { class: "actioncard none" }, h("div", { class: "md", html: md(a.answer || "") }),
      h("div", { class: "row" }, askChatButton(text), h("button", { class: "btn ghost sm", tip: "Hide this answer", onclick: () => out.innerHTML = "" }, "Close"))));
    return;
  }
  if (a.action === "open_tab") { location.hash = `#/b/${V.bid}/${a.args.tab}`; out.innerHTML = ""; return; }
  if (a.action === "adjust_schedule") { out.innerHTML = ""; inp.value = ""; execute(a, text); return; }
  out.appendChild(h("div", { class: "actioncard" },
    h("div", { class: "row spread" }, h("div", null, h("b", null, a.label || ACTION_LABEL[a.action] || a.action), h("div", { class: "small dim" }, a.args_label || argText(a))),
      h("div", { class: "row" }, h("button", { class: "btn ghost sm", tip: "Do nothing — the robot is not instructed", onclick: () => out.innerHTML = "" }, "Cancel"),
        h("button", { class: "btn primary sm", tip: `Do it now: ${a.label || ACTION_LABEL[a.action] || a.action}`, onclick: busy(async () => { out.innerHTML = ""; inp.value = ""; await execute(a, text); }) }, "Confirm")))));
}

async function execute(a, text) {
  const x = a.args || {};
  const steer = x.hint || x.rule || x.instructions || x.instruction || x.comment || x.notes || "";
  switch (a.action) {
    case "instruct_robot": return doAction("steer", x.instruction || text);
    case "adjust_description": return doAction("improve_description", steer || text);
    case "set_parameter": try { await api(`businesses/${V.bid}/params`, { body: { params: { [x.name]: x.value } } }); toast("Parameter saved", "success"); if (await reloadB()) renderTab(); } catch (e) { failed(e); } return;
    case "start_robot": return act("start", { steer });
    case "add_data_sources": case "add_deal_sources": case "prefilter_deals": case "add_features": case "research_execution":
      return doAction(a.action, steer);
    case "refresh_data_status": return doAction("refresh_status", steer);
    case "update_scheme": return doAction("scheme", steer);
    case "fit_now": return doAction("fit_now");
    case "recompute": return doAction("recompute", steer);
    case "set_autopilot": return setAutopilot(!!x.on);
    case "set_cadence": try { await api(`businesses/${V.bid}`, { method: "PATCH", body: { cadence: x.every } }); toast("Cadence saved", "success"); if (await reloadB()) renderTab(); } catch (e) { failed(e); } return;
    case "switch_flags": {
      const body = {}; if (typeof x.data === "boolean") body.data = x.data; if (typeof x.run === "boolean") body.run = x.run;
      if (!Object.keys(body).length) return;
      try { const r = await api(`businesses/${V.bid}/flags`, { body }); toast(r.said, "success"); if (await reloadB()) { renderHead(); refreshBusinesses(); renderTab(); } } catch (e) { failed(e); }
      return;
    }
    case "pause_business": return act("pause");
    case "resume_business": return act("resume", { steer });
    case "rework": case "simplify": return doAction(a.action, steer);
    case "clone_business": return cloneBiz(steer);
    case "delete_business": return deleteBiz();
    case "publish_market": return import("./mymarkets.js").then(mm => mm.openPublish(V.b)).catch(e => failed(e));
    case "answer_question": try { const r = await api(`tasks/${x.question_id}/answer`, { body: { answer: x.answer } }); const p = r.routed && r.routed.propose; if (!p) toast(r.said, r.asked_again ? "info" : "success"); await runProposal(V.bid, p); } catch (e) { failed(e); } return;
    case "add_credential": {
      const q = new URLSearchParams({ for: V.bid });
      if (x.name) q.set("add", String(x.name));
      if (safeUrl(x.url)) q.set("url", x.url);
      location.hash = "#/vault?" + q.toString();
      return;
    }
    case "adjust_schedule": location.hash = `#/b/${V.bid}/schedule?ask=${encodeURIComponent(x.request || text)}`; return;
    case "rename_business": try { await api(`businesses/${V.bid}`, { method: "PATCH", body: { name: x.name } }); toast("Renamed", "success"); if (await reloadB()) renderHead(); refreshBusinesses(); } catch (e) { failed(e); } return;
    default: toast("Unknown action " + a.action, "error");
  }
}

const blockedOnMember = b => ["needs_user", "handoff", "browser_session", "instrument"].includes(b.attention_kind) || b.status === "needs_user";

function tabCount(b, id) {
  const m = b.metrics || {}, tc = (b.tab_counts || {})[id];
  if (id === "tasks") {
    const q = tc && typeof tc === "object" ? { n: Number(tc.n) || 0, urgent: tasksUrgent(b) > 0, label: tc.label || "" }
      : { n: b.open_questions || 0, urgent: blockedOnMember(b), label: "" };
    const ck = b.open_checklist || 0, ckNow = Number(m.checklist_blocking) || 0, ckOld = Number(b.checklist_earlier) || 0;
    const ckLabel = [ck ? `${ck} checklist item${ck > 1 ? "s" : ""} for you` + (ckNow ? ` — ${ckNow} needed now` : "") : "",
      ckOld ? `${ckOld} from earlier menus, not counted` : ""].filter(Boolean).join("; ");
    const pf = pfReady(b);
    return { n: q.n + ck + pf, q: q.n + ck, urgent: q.urgent || ckNow > 0 || pf > 0, pf: pf > 0, why: "open tasks for you",
      label: [pf ? pfWords(pf) : "", q.label, ckLabel].filter(Boolean).join("; ") };
  }
  if (id === "portfolios" && pfReady(b) && tc && typeof tc === "object")
    return { n: Number(tc.n) || 0, urgent: true, pf: true, why: "on the portfolios tab", label: pfWords(pfReady(b)) + " — place it before it expires" };
  if (id === "positions") {
    const pf = pfReady(b), ex = (b && !b.archived && Number((b.exit || {}).waiting)) || 0;
    if (pf + ex) return { n: pf + ex, q: 0, urgent: true, alarm: true, why: "waiting for you on Positions",
      label: [pf ? pfWords(pf) : "", ex ? `${ex} position action${ex === 1 ? "" : "s"} waiting for you (Execute tab)` : ""].filter(Boolean).join(" · ") };
  }
  if (id === "checklist") return { n: b.open_checklist || 0, urgent: m.checklist_blocking > 0, why: "checklist items waiting for you" };
  if (id === "trades") return { n: m.trades_ready || 0, urgent: m.trades_ready > 0, why: "trades ready for you" };
  if (!tc || typeof tc !== "object") return { n: 0, urgent: false, why: "" };
  const u = Number(tc.urgent) || 0;
  return { n: Number(tc.n) || 0, urgent: u > 0, why: `on the ${id} tab` + (u ? ` — ${u} waiting for you` : ""), label: tc.label || "" };
}

function laneOf(v, id) {
  const ls = ((v.lanes && v.lanes.lanes) || []).filter(l => l && l.tab === id);
  return ls.find(l => l.id === id) || ls[0] || null;
}

function renderTabs() {
  const v = V, b = v.b;
  const act = document.activeElement, had = act && v.tabsEl.contains(act) ? act : null, hadHref = had && had.getAttribute("href");
  const hadMore = !!(had && had.classList.contains("wf-morebtn"));
  const cur = menuTab(v.tab);
  const tab = ([id, label], inMore = false) => {
    const lane = laneOf(v, id), c = tabCount(b, id), on = cur === id;
    const pr = id === "execute" && !b.archived && b.process && b.process.dot ? b.process : null;
    const attn = c.urgent && c.n ? attnRise(`tab:${b.id}:${id}`, c.n) + (c.pf ? `|pf:${pfIds(b).join(",")}` : c.alarm ? `|pos:${pfIds(b).join(",")}:${(b.exit || {}).waiting || 0}` : id === "tasks" ? bizAttn(b) : "") : null;
    return h("a", { class: "wf-tab" + (inMore ? " wf-moreitem" : "") + (on ? " on" : ""), href: `#/b/${b.id}/${id}`,
        "aria-current": on ? "page" : null, role: inMore ? "menuitem" : null,
        title: pr ? [pr.words, pr.reason === pr.words ? "" : pr.reason, pr.state === "none" ? TAB_TIPS[id] : ""].filter(Boolean).join(" — ") : lane && lane.label ? `${lane.title}: ${lane.label}` : TAB_TIPS[id] },
      pr ? syncPhase(h("i", { class: "pdot", "data-dot": pr.dot, "aria-hidden": "true" }), 2400)
        : h("i", { class: `wf-dot ${lane ? lane.state || "off" : "none"}`, "aria-hidden": "true" }), h("span", { class: "wf-tl" }, label),
      c.n ? h("span", { class: "count" + (c.alarm ? " alarm" : c.pf ? " pf" : c.urgent ? "" : " quiet"), attn, "data-q": c.q === undefined ? null : String(c.q),
        title: c.label || `${c.n} ${c.why}${c.urgent && id === "tasks" ? " — the robot is waiting on you" : ""}` }, c.n) : null);
  };
  const moreOn = MORE.some(([id]) => id === cur);
  const open = v.moreOpen === undefined ? moreOn : !!v.moreOpen;
  const moreN = MORE.reduce((a, [id]) => { const c = tabCount(b, id); return a + (c.urgent ? c.n : 0); }, 0);
  const colId = `wf-more-${b.id}`;
  const btn = h("button", { type: "button", class: "wf-tab wf-morebtn" + (moreOn ? " on" : ""), "aria-haspopup": "menu",
    "aria-expanded": open ? "true" : "false", "aria-controls": colId,
    title: "The other views of this business: " + MORE.map(([, l]) => l.toLowerCase()).join(", ") },
  h("i", { class: "wf-dot none", "aria-hidden": "true" }), h("span", { class: "wf-tl" }, "More"), moreN ? h("span", { class: "count", title: `${moreN} waiting for you in these views` }, moreN) : null,
  h("span", { class: "wf-chev", "aria-hidden": "true" }, "▸"));
  const items = open ? MORE.map(t => tab(t, true)) : [];
  btn.onclick = e => {
    e.stopPropagation();
    v.moreOpen = !open;
    renderTabs();
    const nb = v.tabsEl.querySelector(".wf-morebtn");
    if (v.moreOpen) { const first = v.tabsEl.querySelector(".wf-col2 a.wf-tab.on") || v.tabsEl.querySelector(".wf-col2 a.wf-tab"); if (first) first.focus({ preventScroll: true }); }
    else if (nb) nb.focus({ preventScroll: true });
  };
  const keys = ev => {
    const i = items.indexOf(document.activeElement), to = k => { ev.preventDefault(); items[(k + items.length) % items.length].focus(); };
    if (ev.key === "ArrowDown") to(i + 1);
    else if (ev.key === "ArrowUp") to(i < 0 ? -1 : i - 1);
    else if (ev.key === "Home") to(0);
    else if (ev.key === "End") to(items.length - 1);
    else if (ev.key === "Escape") {
      ev.preventDefault();
      v.moreOpen = false;
      renderTabs();
      const nb = v.tabsEl.querySelector(".wf-morebtn");
      if (nb) nb.focus({ preventScroll: true });
    }
  };
  v.tabsEl.replaceChildren(h("nav", { class: "wf-rail vert" + (open ? " moreopen" : ""), "aria-label": "Sections of this business" },
    h("div", { class: "wf-col1" },
      RAIL.map(([cap, tabs]) => h("div", { class: "wf-grp" + (cap ? "" : " nocap"), role: "group", "aria-label": cap || null },
        h("span", { class: "wf-cap", "aria-hidden": "true" }, cap), h("div", { class: "wf-items" }, tabs.map(t => tab(t))))),
      h("div", { class: "wf-grp nocap more" }, h("span", { class: "wf-cap", "aria-hidden": "true" }), h("div", { class: "wf-items" }, btn))),
    open ? h("div", { class: "wf-col2", id: colId, role: "menu", "aria-label": "More views", onkeydown: keys },
      h("span", { class: "wf-cap", "aria-hidden": "true" }, "More"), h("div", { class: "wf-items" }, items)) : null));
  if (had && had.isConnected) { if (document.activeElement !== had) had.focus({ preventScroll: true }); }
  else if (hadMore) { const nb = v.tabsEl.querySelector(".wf-morebtn"); if (nb) nb.focus({ preventScroll: true }); }
  else if (hadHref) { const el = [...v.tabsEl.querySelectorAll("a.wf-tab")].find(a => a.getAttribute("href") === hadHref); if (el) el.focus({ preventScroll: true }); }
}

const tabName = id => ((TABS.find(([t]) => t === menuTab(id)) || [])[1]) || "this";
const secs = ms => { const s = Math.max(0, Math.round(ms / 1000)); return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`; };
const LOAD_SHOW_MS = 350, LOAD_SLOW_MS = 8000;
function loading(box, key, what) {
  const was = box._load;
  if (was && was.key === key && (was.el ? was.el.parentNode === box && box.childNodes.length === 1 : !box.hasChildNodes())) return;
  if (was) was.stop();
  if (box.hasChildNodes()) return;
  const t0 = Date.now();
  const me = { key, el: null, timers: [], tick: 0 };
  me.stop = () => {
    me.timers.forEach(clearTimeout); clearInterval(me.tick);
    if (me.el) me.el.remove();
    if (box._load === me) box._load = null;
  };
  box._load = me;
  const detail = h("div", { class: "tabload-detail" });
  me.timers.push(setTimeout(() => {
    if (box._load !== me || box.hasChildNodes() || !box.isConnected) return;
    me.el = h("div", { class: "tabload", "aria-busy": "true" },
      h("span", { class: "tabload-ring", "aria-hidden": "true" }),
      h("div", { class: "tabload-title", role: "status" }, `Loading ${what}…`), detail);
    box.appendChild(me.el);
  }, LOAD_SHOW_MS));
  const slow = () => { detail.textContent = `Taking longer than usual — ${secs(Date.now() - t0)} so far. It shows as soon as the app answers.`; };
  me.timers.push(setTimeout(() => {
    if (box._load !== me || !me.el) return;
    slow();
    me.tick = setInterval(() => { if (me.el && me.el.isConnected) slow(); else me.stop(); }, 1000);
  }, LOAD_SLOW_MS));
}
function loaded(box) { if (box && box._load) box._load.stop(); }

const moduleGone = e => /dynamically imported module|Importing a module script failed/i.test(String((e && e.message) || ""));
export function failWords(e) {
  const st = e && e.status, m = String((e && e.message) || e || "").trim();
  if (moduleGone(e)) return "This page is older than the app, which was updated meanwhile — reload the page to get the new version.";
  if (st === 502 || st === 503 || st === 504) return `The app did not answer in time (HTTP ${st}) — it may be busy or restarting. Try again in a moment.`;
  if (!st && /Failed to fetch|NetworkError|Load failed/i.test(m)) return "The connection to the app was lost — check the network, then try again.";
  if (!m || /<\/?[a-z][^>]*>/i.test(m)) return st ? `The app answered HTTP ${st}.` : "No reason was given.";
  return m;
}
function tabFailed(v, e, partial) {
  const name = tabName(v.tab), old = moduleGone(e);
  return h("div", { class: "banner error tabfail", role: "alert" },
    h("div", { class: "grow" }, h("b", null, partial ? `Part of the ${name} tab did not load. ` : `The ${name} tab did not load. `), failWords(e)),
    old ? h("button", { class: "btn sm", tip: "Reload the page — it loads the app's new version", onclick: () => location.reload() }, "Reload the page")
      : h("button", { class: "btn sm", tip: `Fetch the ${name} tab again`, onclick: () => {
        if (V !== v || v.left || v.gone) return;
        v.body.replaceChildren();
        renderTab();
      } }, "Try again"));
}

async function renderTab() {
  const v = V;
  if (!v || v.left || v.gone) return;
  const seq = ++v.seq;
  const [path, qs] = location.hash.replace(/^#\/?/, "").split("?");
  if (path === `b/${v.bid}/${v.tab}`) v.params = new URLSearchParams(qs || "");
  const fn = LAZY_TABS[v.tab] || { overview: tOverview, data: tData, catalog: tCatalog, trades: tTrades,
    checklist: tTasks, tasks: tTasks, robots: tRobots, browser: tBrowser, settings: tSettings }[v.tab] || tOverview;
  const box = h("div");
  if (v.tab === "browser" && !v.body.hasChildNodes()) v.body.appendChild(h("div", { class: "livebrowser" },
    h("div", { class: "liveviewport" }, h("div", { class: "livestage liveinitial", "aria-busy": "true" }),
      browserHint("Connecting to the browser…", "Preparing the live view…"))));
  loading(v.body, v.tab, `the ${tabName(v.tab)} tab`);
  try { await fn(box, v.b); }
  catch (e) {
    if (V === v && isGone(e)) { loaded(v.body); goneView(v); return; }
    box.appendChild(tabFailed(v, e, box.hasChildNodes()));
  }
  if (V !== v || seq !== v.seq || v.left || v.gone) return;
  const saved = drafts(v.body), open = typeof core.folds === "function" ? core.folds(v.body) : null;
  loaded(v.body);
  v.body.replaceChildren(box);
  restoreDrafts(v.body, saved);
  if (open) core.restoreFolds(v.body, open);
}

function needsBanners(b, here = "") {
  const out = [statusBanner(b, here)];
  if (b.archived && !here) out.push(resourcesCard(b));
  if (b.attention_kind === "handoff" && b.status !== "needs_user") out.push(h("div", { class: "banner warn", attn: bizAttn(b) }, h("div", { class: "grow" }, h("b", null, "The robot handed you the browser. "), b.attention_reason.replace(/^The robot handed you the browser:\s*/, "")),
    h("a", { class: "btn sm", href: `#/b/${b.id}/browser`, tip: "Open the live browser — do the step yourself, then give it back to the robot" }, "Open the browser")));
  const sl = b.attention_kind === "browser_session" && b.status !== "needs_user" ? b.attention_link : null;
  if (sl && sl.href) out.push(h("div", { class: "banner warn", attn: bizAttn(b) }, h("div", { class: "grow" }, h("b", null, sl.lead || ""), sl.text || b.attention_reason),
    h("a", { class: "btn sm primary", href: sl.href, tip: sl.tip }, sl.label)));
  if (b.description_proposal) out.push(h("div", { class: "banner info" }, h("div", { class: "grow" }, h("b", null, "The robot proposes a better business description. ")), h("a", { class: "btn sm", href: `#/b/${b.id}/market?show=description`, tip: "See on the Market tab what the proposed description changes, and apply or reject it" }, "Review")));
  return out.filter(Boolean);
}

function statusBanner(b, here = "") {
  const go = (href, label, tip) => href === here ? null : h("a", { class: "btn sm", href, tip }, label);
  const fl = b.flags || {};
  if (b.archived) return reviewBanner(b);
  if (!b.started) return h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("b", null, "Not started. "), "Read the description, adjust it if you like, then switch DATA and RUN on (top left)" + (b.registering ? "." : " — nothing runs or spends before that.")), h("button", { class: "btn primary sm", tip: "Switch DATA and RUN on: the robot starts with Discover, then collects data and runs menus", onclick: busy(() => act("start")) }, "Switch DATA and RUN on"));
  if (b.status === "running" && fl.hold && fl.unscheduled) return h("div", { class: "banner warn" }, h("div", { class: "grow" }, fl.hold),
    b.between && b.between.asked ? go(`#/b/${b.id}/tasks`, "Answer", "Open the robot's questions — it asked you when the next menu should be") : null,
    scheduleLink(b));
  if (b.status === "running" && fl.hold && !(fl.run && fl.run.on)) return h("div", { class: "banner info" }, h("div", { class: "grow" }, h("b", null, "RUN is off. "), fl.hold),
    h("button", { class: "btn primary sm", tip: fl.run && fl.run.tip, onclick: busy(() => flip("run", true)) }, "Switch RUN on"));
  const sess = b.attention_kind === "browser_session" && b.attention_link && b.attention_link.href ? b.attention_link : null;
  const handoff = b.attention_kind === "handoff" || !!sess;
  const m = {
    needs_user: sess
      ? ["warn", sess.lead || "", sess.text || b.attention_reason, h("a", { class: "btn sm primary", href: sess.href, tip: sess.tip }, sess.label)]
      : handoff
      ? ["warn", "The robot handed you the browser. ", b.attention_reason.replace(/^The robot handed you the browser:\s*/, ""), go(`#/b/${b.id}/browser`, "Open the browser", "Open the live browser — do the step yourself, then give it back to the robot")]
      : ["warn", "The robot needs you. ", reasonText(b), go(`#/b/${b.id}/tasks`, "Answer", "Open the robot's questions — your answer resumes it")],
    waiting_data: b.collecting && b.collecting.banner
      ? [b.collecting.state === "attention" ? "warn" : "info", "Data must be collected first. ", [b.collecting.banner, b.status_reason ? h("div", { class: "bannerwhy" }, reasonText(b)) : null],
        go(b.collecting.action.to === "data" ? `#/b/${b.id}/data` : "#/build", b.collecting.action.label, b.collecting.action.tip)]
      : ["info", "Data must be collected first. ", ["Collection keeps running and the robot retries automatically. Meanwhile, consider launching another market.", b.status_reason ? h("div", { class: "bannerwhy" }, reasonText(b)) : null], go("#/build", "Build another business", "Start another business meanwhile — bring your own market, set one up with your agent, or deploy one from the Market Store")],
    budget: ["error", "Out of token budget. ", "Every robot is paused and resumes automatically when the balance is replenished.", budgetTask()],
    paused: ["info", "Off. ", fl.line || "DATA and RUN are switched off: nothing runs for this business.", h("button", { class: "btn sm", tip: "Switch DATA and RUN on: the robot continues where it stopped", onclick: busy(() => act("resume")) }, "Switch DATA and RUN on")],
    limited: ["warn", "Limit reached. ", reasonText(b), go("#/settings", "Limits", "Open Settings to raise the spending limits (each a rolling 24 hours) or the P34 fit allowance")],
    escalated: ["error", b.escalation && b.escalation.label ? `${b.escalation.label}. ` : "Escalated to the HyperC team. ", escalationText(b), escalationActions(b)],
  }[b.status];
  if (!m) return reviewBanner(b);
  const senior = (b.status === "needs_user" && !handoff) || b.status === "escalated" ? seniorButton(b) : null;
  return h("div", { class: `banner ${m[0]}`, attn: b.status === "needs_user" ? bizAttn(b) : null }, h("div", { class: "grow" }, h("b", null, m[1]), m[2] || ""), m[3], reviewLink(b), senior);
}

const ESC_RESUME_TIP = "The robot goes back to the tables with the HyperC team's answer (if any) and the latest market kit, fixes them, then fits again";

function escalationText(b) {
  const e = b.escalation || {};
  const line = e.answer
    ? h("div", { class: "escanswer" }, h("b", null, "The HyperC team answered", e.answered_at ? ` ${ago(e.answered_at)}` : "", ": "), e.answer)
    : e.state === "closed" ? h("div", { class: "escanswer" }, "The HyperC team closed it without an answer.")
    : h("div", { class: "escanswer dim" }, e.delivered === false ? ""
      : "No answer yet — it shows here and in your notifications. You need not wait: Resume sends the robot back to the tables.");
  return h("span", null, reasonText(b), line);
}

function reasonText(b) {
  const whole = b.status_reason_full;
  if (!whole) return linkQuestions(h("span", null, b.status_reason || ""));
  const v = V;
  return h("details", { class: "reasonfull", open: !!(v && v.reasonOpen === whole),
    ontoggle: e => { if (v) v.reasonOpen = e.target.open ? whole : null; } },
  h("summary", null, linkQuestions(h("span", null, b.status_reason))), linkQuestions(h("div", { class: "reasonall" }, whole)));
}

function hypercAnswersCard(b) {
  const a = b.hyperc_answers;
  if (!a || (!a.active.length && !a.archived.length)) return null;
  const days = n => `${n} day${n === 1 ? "" : "s"}`;
  const fit = e => h("code", { title: e.fit || "" }, (e.fit || "?").slice(0, 10));
  const item = (e, live) => h("div", { class: "hcans" + (live ? "" : " old") },
    h("div", { class: "row spread", style: { gap: ".5rem" } },
      h("span", { class: "small" }, "About fit ", fit(e), ` · answered ${ago(e.answered_at || e.received_at)}`,
        live ? h("span", { class: "muted", tip: "Every robot run of this business carries this answer until then; it is also in HYPERC_ANSWERS.md in the business folder" }, ` · in the robots' context until ${when(e.until).slice(0, 10)}`)
          : h("span", { class: "muted" }, ` · archived ${ago(e.archived_at || e.received_at)}${e.archived_why ? ` (${e.archived_why})` : ""}`)),
      live ? h("button", { class: "btn sm ghost", tip: "Take this answer out of the robots' context now — it moves to the archive (nothing is deleted)",
        onclick: busy(async () => { await api(`businesses/${b.id}/hyperc-answers/${encodeURIComponent(e.id)}/forget`, { body: {} }); if (await reloadB(V)) renderTab(); }) }, "Forget") : null),
    h("div", { class: "hcanstext" }, e.answer));
  return h("div", { class: "card", style: { marginTop: "14px" } },
    h("h3", { tip: `HyperC staff answered this business's escalations. The robots carry each answer in every run for ${days(a.days)} after it arrived, at most ${a.max} at a time; older answers are archived (Clean up → rules)` },
      "HyperC team answers", a.active.length ? h("span", { class: "small muted", style: { fontWeight: 400, marginLeft: ".5rem" } }, `${a.active.length} in the robots' context`) : null),
    a.active.length ? a.active.map(e => item(e, true)) : h("div", { class: "small dim" }, "None in the robots' context now."),
    a.archived.length ? h("details", { class: "hcarch" }, h("summary", { tip: "Answers that left the robots' context — expired, beyond the limit, or forgotten. The robots can still look them up in research/hyperc-answers-archive.md" },
      `Archived (${a.archived.length}) — no longer in the robots' context`), a.archived.map(e => item(e, false))) : null);
}

function budgetTask() {
  const s = (G.usage && G.usage.budget_state) || {};
  return s.paused && s.task ? h("a", { class: "btn sm primary", href: `#/tasks?q=${s.task}` }, s.task_label) : null;
}

function escalationTask(b, cls) {
  const l = b.attention_kind === "escalated" ? b.attention_link : null;
  return l && l.task ? h("a", { class: cls, href: l.href, tip: l.tip }, l.label) : null;
}

function escalationActions(b) {
  const task = escalationTask(b, "btn sm primary");
  if (task) return task;
  return h("span", { class: "row", style: { gap: ".4rem", flexWrap: "wrap" } },
    h("button", { class: "btn sm primary", tip: ESC_RESUME_TIP, onclick: busy(() => act("resume")) }, "Resume"),
    h("button", { class: "btn sm", tip: "Submit the same tables to P34 again, unchanged — only when the HyperC team says the problem on P34's side is fixed (charged like any fit)", onclick: busy(() => act("resume", { refit: true })) }, "Fit again unchanged"));
}

function pipeline(b) {
  const track = !!(b.state && G.boot.steps);
  const stages = track ? G.boot.steps : G.boot.stages;
  const si = track ? b.state.step : b.stage_index ?? stages.findIndex(s => s.id === b.stage);
  const pct = b.stage_pct;
  let q = 0;
  return syncPhase(h("div", { class: "pipeline" + (b.working ? " working" : "") + (b.attention ? " needs" : ""), style: { marginBottom: "14px" } }, stages.map((s, i) => {
    const state = i < si ? "done" : i === si ? "cur" : "queued";
    const now = state === "cur";
    const op = track && i === stages.length - 1, no = op ? "" : `${i + 1}`;
    const word = isNum(pct) ? Math.round(pct) + "%" : b.working ? "working" : b.status === "needs_user" ? "needs you" : "now";
    const tip = `${op ? "" : no + ". "}${s.title} — ${state === "done" ? "done" : now ? (b.working ? "working now" : op ? "now" : "current step") : op ? "after setup" : "still to come"}\n${s.goal}`;
    const el = h("div", { class: `stg ${state}`, attn: now && b.status === "needs_user" ? bizAttn(b) : null, title: tip },
      now ? h("i", { class: "fill" + (isNum(pct) ? "" : " indet"), style: { width: `${isNum(pct) ? Math.max(3, pct) : 100}%` } }) : null,
      h("div", { class: "n" }, state === "done" ? `${no} · done` : now ? (op ? word : `${no} · ${word}`) : op ? "after setup" : no),
      h("div", { class: "t" }, state === "done" ? h("span", { class: "ok" }, "✓ ") : null, s.title));
    if (state === "queued") el.style.setProperty("--i", q++);
    return el;
  })));
}

function deepLine(wf) {
  const d = wf && wf.deep;
  return d && d.label ? h("p", { class: "small wf-deep " + (d.state === "attention" ? "gold" : "muted"), role: "status", tip: d.tip || null, style: { margin: "-6px 0 12px" } }, d.label) : null;
}

function stepsBlock(b, v, wf) {
  if (!(wf && wf.operating)) {
    const deep = deepLine(wf);
    return deep ? h("div", null, pipeline(b), deep) : pipeline(b);
  }
  const pipe = pipeline(b);
  pipe.style.display = v.showSetup ? "" : "none";
  const label = () => v.showSetup ? "Hide setup steps" : "Show setup steps";
  const tgl = h("button", { class: "btn sm ghost", "aria-expanded": v.showSetup ? "true" : "false", tip: "Show or hide the setup steps this business went through, from Define to Operate", onclick: () => {
    v.showSetup = !v.showSetup;
    if (V && V.bid === v.bid) V.showSetup = v.showSetup;
    pipe.style.display = v.showSetup ? "" : "none";
    tgl.setAttribute("aria-expanded", v.showSetup ? "true" : "false");
    setText(tgl, label());
  } }, label());
  return h("div", { class: "wf-steps" },
    h("div", { class: "wf-opline" }, h("span", { class: "wf-opl" }, h("i", { class: `wf-dot ${wf.operating_state || "ok"}`, "aria-hidden": "true" }), wf.operating_label || ""), tgl),
    deepLine(wf), pipe);
}

function handlingText(b, f) {
  const fh = b.fit_handling;
  return fh && fh.fit_id === f.id ? ` — ${fh.text}` : "";
}

function fitTimes(f, live) {
  return h("div", { class: "fittimes" },
    h("span", { tip: live ? "When P34 last reported a change of status, phase or progress — amber after 10 minutes without one, red after an hour" : "When P34 last changed this fit's status" },
      "Last status update ", ageWatch(p34Changed(f), { watch: live })),
    h("span", { class: "chk", tip: "When this app last asked P34 about the fit (about every 20 seconds while it runs)" }, "checked ", liveAgo(f.updated_at)));
}
const p34Changed = f => f.changed_at || f.updated_at || f.submitted_at;

const FOUNDATION = ["market", "data", "schedule"], LOOP = ["menus", "fits", "portfolios", "positions"];
const MENU_LANE = { assembling: "menus", ready: "fits", fitting: "fits", fitted: "portfolios", proposed: "portfolios" };
const CUR_LANE = { assemble: "menus", fit: "fits", execute: "portfolios" };
const curLane = b => b.menu === null ? null : (b.menu && MENU_LANE[b.menu.status]) || CUR_LANE[b.stage] || null;

function laneCard(b, l, cur = false) {
  return h("a", { class: `wf-lane s-${l.state || "off"}` + (cur ? " cur" : ""), href: `#/b/${b.id}/${l.tab}`, "aria-current": cur ? "step" : null,
      title: `Open ${l.title}` },
    h("div", { class: "wf-lh" }, h("i", { class: `wf-dot ${l.state || "off"}`, "aria-hidden": "true" }), h("span", { class: "wf-lt" }, l.title)),
    h("div", { class: "wf-ll" }, l.label),
    l.text ? h("div", { class: "wf-lx" }, l.text) : null,
    l.step ? h("div", { class: `wf-lstep s-${l.step.state}`, "data-step": l.step.n, title: l.step.tip }, h("b", null, l.step.text),
      l.step.line ? h("span", null, l.step.line) : null) : null,
    l.appl ? h("div", { class: `wf-lappl s-${l.appl.state}`, "data-appl": l.appl.state, title: l.appl.tip },
      h("b", null, l.appl.head || l.appl.text), l.appl.head ? [" ", h("span", null, l.appl.line)] : null) : null,
    l.scheme ? h("div", { class: `wf-lscheme s-${l.scheme.state}`, "data-scheme": l.scheme.state, title: l.scheme.tip },
      h("b", null, l.scheme.head || l.scheme.text), l.scheme.head ? [" ", h("span", null, l.scheme.line)] : null) : null,
    (l.numbers || []).length ? h("div", { class: "wf-ln" }, l.numbers.map(n => h("span", null, h("b", null, n.value), ` ${n.label}`))) : null);
}

function workflowMap(b, lanes, operating) {
  const by = Object.fromEntries(lanes.filter(l => l && l.id).map(l => [l.id, l]));
  const pick = ids => ids.map(id => by[id]).filter(Boolean);
  if (!operating) {
    const found = pick(["market", "data"]);
    if (!found.length) return null;
    return h("section", { class: "wf-map setup", "aria-label": "The workflow" },
      h("div", { class: "grid g2" }, found.map(l => laneCard(b, l))),
      h("p", { class: "wf-later" }, "Starts with the first menu: menus on a schedule, fit attempts, portfolios, positions"));
  }
  const cur = curLane(b);
  const found = pick(FOUNDATION), loop = pick(LOOP);
  if (!found.length && !loop.length) return null;
  return h("section", { class: "wf-map loop", "aria-label": "The workflow" },
    found.length ? h("div", { class: "wf-found" }, h("h4", { class: "wf-cap2" }, "Foundation"), h("div", { class: "wf-col" }, found.map(l => laneCard(b, l)))) : null,
    loop.length ? h("div", { class: "wf-each" }, h("h4", { class: "wf-cap2" }, "Each menu"),
      h("div", { class: "wf-row", style: { "--n": loop.length } }, loop.map((l, i) => [i ? h("span", { class: "wf-arrow", "aria-hidden": "true" }, "→") : null, laneCard(b, l, l.id === cur)])),
      loop.length > 1 ? h("div", { class: "wf-return", style: { "--n": loop.length } }, h("span", null, "held items are left out of the next cart")) : null) : null);
}

function nextWhen(x) {
  return x.timed && x.at ? [h("b", null, x.when || x.label), " · ", liveUntil(x.at, { prefix: x.prefix || "", done: x.done || "" })]
    : h("b", null, x.label);
}
const scheduleLink = b => h("a", { class: "btn sm", href: `#/b/${b.id}/schedule`, tip: "Open the Schedule tab: when menus are assembled, the market's key events, and how long each step takes" }, "Open the schedule");

function scheduleLine(b, extra = null) {
  const nm = b.next_menu;
  return h("div", { class: "row spread wf-schedline" },
    nm && nm.label ? h("span", null, "Next menu: ", nextWhen(nm)) : h("span"),
    h("div", { class: "row" }, scheduleLink(b), extra));
}

function nextCard(b, tl, sched) {
  const rows = [b.next_menu, b.next_retry].filter(x => x && x.label);
  if (!rows.length) return null;
  const card = h("div", { class: "card wf-next" },
    h("div", { class: "row spread" }, h("div", { class: "grow" }, rows.map(x => h("div", { class: "wf-nextl" }, h("span", { class: "wf-nextt" }, x.title || ""), " ", nextWhen(x)))),
      b.next_menu ? scheduleLink(b) : null));
  if (b.next_menu && tl && sched && typeof sched.timelineView === "function") {
    try {
      const tv = sched.timelineView(tl, { compact: true });
      card.appendChild(h("div", { class: "wf-nexttl" }, tl.labels && tl.labels.window ? h("div", { class: "tiny muted" }, tl.labels.window) : null, tv.el));
      lifecycle(card).every(30000, tv.moveNow);
    } catch (e) { console.warn("timeline preview", e); }
  }
  return card;
}

function assembleButton(s) {
  return h("button", { class: "btn sm primary", tip: "Assemble a fresh menu and get a new P34-scored portfolio now (the robot must be idle)",
    onclick: busy(async () => { if (await doAction("recompute", s.value())) s.clear(); }) }, "Assemble a new menu now");
}

async function tOverview(box, b) {
  const nav = PAGE.nav, v = V;
  const [fits, ds, trades, wf, tl, schedMod, ap, sc] = await Promise.all([api(`businesses/${b.id}/fits`),
    api(`businesses/${b.id}/datastream`).catch(() => null), api(`businesses/${b.id}/trades`), loadLanes(v),
    b.next_menu ? api(`businesses/${b.id}/schedule/timeline?hours=24&compact=1`).catch(() => null) : null,
    b.next_menu ? import("./schedule.js").catch(() => null) : null,
    b.started ? api(`businesses/${b.id}/applicability?only=lane`).catch(() => null) : null,
    b.started ? api(`businesses/${b.id}/scheme?only=lane`).catch(() => null) : null]);
  if (stale(nav)) return;
  if (wf && V === v) renderTabs();
  const lanes = ((wf && wf.lanes) || []).map(l => l && l.id === "data" && ds && ds.step ? { ...l, step: ds.step }
    : l && l.id === "market" ? { ...l, appl: (ap && ap.lane) || null, scheme: (sc && sc.lane) || null } : l);
  const operating = !!(wf && wf.operating);
  box.append(...needsBanners(b));
  box.appendChild(stepsBlock(b, v, wf));
  if (operating) {
    const next = nextCard(b, tl, schedMod);
    if (next) box.appendChild(next);
  } else {
    const retry = b.next_retry ? nextCard({ ...b, next_menu: null }, null, null) : null;
    if (retry) box.appendChild(retry);
  }
  const map = workflowMap(b, lanes, operating);
  if (map) box.appendChild(map);

  const main = b.active_runs.find(r => r.kind === "main") || b.active_runs[0];
  const p = b.progress && b.progress.stage === b.stage ? b.progress : null;
  const waits = main && b.robot_wait ? b.robot_wait : null;
  const robot = h("div", { class: "card" }, h("h3", null, "Robot", main && !waits ? h("span", { class: "livedot", title: "A robot is working right now" }) : null),
    waits ? h("div", null, h("div", { class: "row spread" }, h("b", null, main.title)),
      h("div", { class: "small dim", style: { margin: ".4rem 0" } }, `Waiting to start — ${waits.why}`,
        h("span", { class: "muted" }, " · queued ", liveAgo(waits.since))),
      b.active_runs.length > 1 ? h("div", { class: "small muted" }, `+ ${b.active_runs.length - 1} more queued: `, b.active_runs.filter(r => r !== main).map(r => r.title).join(", ")) : null)
    : main ? h("div", null, h("div", { class: "row spread" }, h("b", null, main.title), h("a", { href: "#", class: "small", title: "Open this robot's live thinking in the console below", onclick: e => { e.preventDefault(); openRun(main.id); } }, "watch thinking ↓")),
      h("div", { style: { margin: ".4rem 0" } }, workBar(p ? p.pct : null),
        h("div", { class: "small dim", style: { marginTop: ".3rem" } }, p ? `${Math.round(p.pct)}% — ${p.message}` : "Working — the robot reports its progress as it goes.",
          p && p.at ? h("span", { class: "muted" }, " · ", liveAgo(p.at)) : null)),
      b.active_runs.length > 1 ? h("div", { class: "small muted" }, `+ ${b.active_runs.length - 1} parallel sub-robot(s): `, b.active_runs.filter(r => r !== main).map(r => r.title).join(", ")) : null)
      : h("div", { class: "small dim" }, !b.started && !b.archived ? "Not started." : b.status === "running" ? (b.fit_wait ? fitWaitText(b.fit_wait) : b.working ? "Idle while P34 fits — the supervisor continues when the result is in." : b.between ? betweenRobot(b.between) : b.robot_idle_label || "Idle — the supervisor starts the next step, or the business waits for its cadence.")
        : b.attention_kind === "escalated" ? `${b.attention_reason}.`
        : b.attention ? `Waiting for you — ${b.attention_reason.replace(/^The robot /, "the robot ")}.` : (STATUS_TEXT[b.status] || b.status) + (b.status_reason ? ` — ${b.status_reason}` : "")),
    b.last_event ? h("div", { class: "small muted", style: { marginTop: ".5rem" } }, "Last: ", liveAgo(b.last_event.ts, { fine: false }), ` — ${b.last_event.text.slice(0, 160)}`) : null);

  let fitCard = null;
  if (!operating) {
    const f = fits[0];
    const live = f && LIVE_FIT.includes(f.status);
    const wait = b.status === "running" ? b.fit_wait : null;
    const fitLink = h("div", { class: "wf-fitdata-slot", style: { marginTop: ".5rem" } });
    import("./fitwindow.js").then(m => m.fitDataLink(fitLink, b)).catch(() => {});
    fitCard = h("div", { class: "card" }, h("h3", null, "P34", live ? h("span", { class: "livedot", title: "A fit is running" }) : null),
      wait ? h("div", { class: "small fitwait", style: { marginBottom: ".5rem" }, tip: "The business is at “P34 fit”, nothing runs, and no fit was submitted for this step. The supervisor submits it automatically; “Fit now” submits it at once." }, fitWaitText(wait)) : null,
      f ? h("div", null,
        h("div", { class: "row spread" }, h("b", null, `${wait ? "Previous fit — " : ""}${f.engine === "local" ? "Local model" : "P34"} · ${f.status}${f.phase ? " · " + f.phase : ""}`), h("span", { class: "small muted" }, "submitted ", liveAgo(f.submitted_at, { fine: false }))),
        live ? h("div", { style: { margin: ".5rem 0" } }, bar(fitPct(f), true), h("div", { class: "small dim", style: { marginTop: ".3rem" } }, fitProgressText(f))) : null,
        fitTimes(f, live),
        f.sent_label ? h("div", { class: "small dim lb-fitcount" }, f.sent_label, lateChip(f.sent_unsettled)) : null,
        f.groups_label ? h("div", { class: "small dim lb-fitcount" }, f.groups_label) : null,
        f.v2_label ? h("div", { class: "small cy-fitv2", style: { marginTop: ".3rem" } }, f.v2_label, " ", takeButton(f)) : null,
        f.context_label ? h("div", { class: "small dim cy-fitctx" }, f.context_label) : null,
        f.status === "done" && f.selection ? h("div", { class: "small", style: { marginTop: ".4rem" } }, `${f.selection.n_selected} selected of ${f.selection.n_rows} · predicted profit ${num(f.selection.predicted_profit_sum)}`) : null,
        f.status === "failed" ? h("div", { class: "small neg", style: { marginTop: ".4rem" } }, f.error_code || "failed", wait ? "" : handlingText(b, f)) : null)
        : h("div", { class: "small dim" }, "No fit yet. The robot submits the first one as soon as the tables validate."),
      fitLink,
      h("div", { class: "row", style: { marginTop: ".6rem" } }, h("a", { class: "btn sm", href: `#/b/${b.id}/menus`, tip: "Open Menus: each menu's P34 fit attempts, their timers and what they selected" }, "Menus & fit attempts"),
        ["assemble", "fit", "execute", "monitor"].includes(b.stage) ? h("button", { class: "btn sm ghost", tip: G.boot.capabilities.p34 ? (b.fit_now_tip || G.boot.fit_now_tip) : "Score the current tables with the local model now (no P34 key: nothing is charged)", onclick: busy(() => doAction("fit_now")) }, "Fit now") : null));
  }

  const u = G.usage || {};
  const cap = Number(u.limits?.daily_llm_usd_per_business) || 0;
  const today = b.spent_today || 0;
  const money = h("div", { class: "card" }, h("h3", null, "Allowance & spend"),
    allowanceBlock(u),
    h("dl", { class: "kv", style: { marginTop: ".75rem" } },
      h("dt", null, "This business"), h("dd", null, `${llmCost(today)} today · ${llmCost(b.robots_total)} total`),
      h("dt", null, "Daily cap"), h("dd", null, cap > 0 ? h("div", { tip: "This business's robots stop for the day when today's spend reaches the cap (Settings)" },
        meterBar({ label: spendOf(today, cap), right: pctText(today / cap), frac: today / cap, state: today >= cap ? "crit" : today / cap >= .75 ? "warn" : "ok", live: b.working })) : "no cap"),
      h("dt", null, "Positions"), h("dd", null, b.positions ? `${b.positions} · P&L ${signedUsd(b.pnl)}` : "none yet")));
  box.appendChild(h("div", { class: "grid " + (fitCard ? "g3" : "g2") }, robot, fitCard, money));
  const answers = hypercAnswersCard(b);
  if (answers) box.appendChild(answers);
  const pj = h("div", { class: "pj-slot" }); box.appendChild(pj);
  if (G.pj) G.pj.projectionCard(pj, b);
  else import("./projections.js").then(m => { G.pj = m; if (!stale(nav)) m.projectionCard(pj, b); })
    .catch(e => { if (!isGone(e)) pj.replaceChildren(h("div", { class: "banner error" }, String(e.message || e))); });

  if (ds && (ds.tiles || []).length) box.appendChild(h("div", { class: "grid wf-tiles wf-ovtiles" }, ds.tiles.map(statSpark)));

  const rec = [];
  const sched = b.schedule_source === "schedule";
  if (!operating && !sched && b.recommended_cadence && b.recommended_cadence !== b.cadence) rec.push(h("div", { class: "row spread" }, h("span", null, `Recommended cadence: `, h("b", null, b.recommended_cadence), b.cadence_reason ? h("span", { class: "dim" }, " — " + b.cadence_reason) : null),
    h("button", { class: "btn sm", tip: `Set the cadence to ${b.recommended_cadence} — the robot assembles a new menu at that rhythm`, onclick: busy(async () => { await api(`businesses/${b.id}`, { method: "PATCH", body: { cadence: b.recommended_cadence } }); if (await reloadB()) renderTab(); }) }, "Use it")));
  if (!operating && (sched || b.cadence) && ["execute", "monitor"].includes(b.stage)) {
    const s = steerBox(undefined, "recompute");
    if (sched) rec.push(h("div", null, scheduleLine(b, assembleButton(s)), s.el));
    else {
      rec.push(h("div", null, h("div", { class: "row spread" },
        h("span", null, b.next_menu && b.next_menu.label ? `Next menu: ${b.next_menu.label}. ` : "", `Cadence ${b.cadence}.`),
        h("div", { class: "row" }, assembleButton(s))), s.el));
    }
  }
  if (b.status === "waiting_data" && (!b.collecting || b.collecting.on)) rec.push(h("div", null, "Launch another market while this one collects data. ", h("a", { href: "#/build" }, "Build another business")));
  if (rec.length) box.appendChild(h("div", { class: "card", style: { marginTop: "14px" } }, h("h3", null, "Recommendations"), h("div", { class: "stack" }, rec)));

  if (b.funnel) box.appendChild(funnelCard(b.funnel));
  const hist = (b.stage_history || []).slice(-6).reverse();
  if (hist.length) box.appendChild(h("div", { class: "card", style: { marginTop: "14px" } }, h("h3", null, "Stage history"),
    hist.map(s => h("div", { class: "small", style: { padding: ".2rem 0" } }, h("span", { class: "muted" }, when(s.at) + " "), `${s.from} → `, h("b", null, s.to), s.why ? h("span", { class: "dim" }, " — " + s.why) : null))));
  const open = trades.trades.filter(t => READY.includes(t.status) && !t.robot_pays);
  if (open.length) box.insertBefore(h("div", { class: "banner success", attn: attnRise(`trades:${b.id}`, open.length) }, h("div", { class: "grow" }, h("b", null, `${open.length} portfolio${open.length > 1 ? "s" : ""} ready for you. `), "Place the order at the market, then mark it placed."),
    h("a", { class: "btn sm primary", href: `#/b/${b.id}/portfolios`, tip: "Open the portfolios ready for you: place the order at the market, then mark it placed" }, "Review")), box.firstChild);
}

function fitPct(f) {
  const pr = f.progress || {};
  const g = pr.progress || {};
  if (g.chunks_total) return 15 + 70 * (g.chunks_done || 0) / g.chunks_total;
  const phase = { grounding: 15, queued: 55, processing: 75 }[f.status] || 10;
  return phase;
}
function fitProgressText(f) {
  const pr = f.progress || {};
  const g = pr.progress || {};
  const bits = [f.status === "grounding" ? "Grounding your economics" : f.status === "queued" ? "Queued on the cluster" : "Fitting on the cluster"];
  if (pr.phase) bits.push(pr.phase);
  if (g.stage) bits.push(g.stage);
  if (g.chunks_total) bits.push(`${g.chunks_done || 0}/${g.chunks_total} chunks`);
  if (pr.runner && pr.runner.state) bits.push("runner " + pr.runner.state);
  return bits.join(" · ");
}

function funnelCard(fu) {
  const max = Math.max(fu.universe || 0, 1);
  const rows = [["Seen", fu.universe], ["Pre-filtered in", fu.prefiltered], ["Scored by P34", fu.scored], ["Selected", fu.selected]].filter(r => r[1] !== null && r[1] !== undefined);
  return h("div", { class: "card funnel", style: { marginTop: "14px" } }, h("h3", null, "Why we said no"),
    rows.map(([l, v]) => h("div", { class: "fl" }, h("span", { class: "fn" }, l), h("span", { class: "fb", style: { width: `${Math.max(0.5, 60 * v / max)}%` } }), h("span", { class: "fv" }, int(v)))),
    fu.reasons && Object.keys(fu.reasons).length ? h("table", { class: "t", style: { marginTop: ".6rem" } }, h("tr", null, h("th", null, "Rejected because"), h("th", { class: "num" }, "Deals")),
      Object.entries(fu.reasons).sort((a, b) => b[1] - a[1]).map(([k, v]) => h("tr", null, h("td", null, k), h("td", { class: "num" }, int(v))))) : null);
}

async function tData(box, b) {
  const nav = PAGE.nav;
  const outcomes = h("div", { class: "wf-fitwin-outcomes" });
  const plots = h("div", { class: "lb-plots" });
  const lb = h("div", { class: "lb-slot" });
  const lbDone = import("./labels.js").then(m => m.renderLabels(lb, b, { outcomes, plots })).catch(e => {
    if (isGone(e)) throw e;
    lb.replaceChildren(h("div", { class: "banner error" }, String(e.message || e)));
  });
  const saleRef = saleReference(b);
  const ws = h("div", { class: "wf-ws" });
  const wsDone = import("./datastream.js").then(m => m.renderDatastream(ws, b)).catch(e => {
    if (isGone(e)) throw e;
    ws.replaceChildren(h("div", { class: "banner error" }, String(e.message || e)));
  });
  const [d] = await Promise.all([api(`businesses/${b.id}/data`), wsDone, lbDone]);
  if (stale(nav)) return;
  box.append(plots, ws);
  const focusFit = !!(V.params && V.params.get("card") === "fit-data");
  if (focusFit) { V.params.delete("card"); history.replaceState(null, "", `#/b/${b.id}/data`); }
  const fitSlot = h("div", { class: "ds-fitdata" });
  box.appendChild(fitSlot);
  fitSlot.appendChild(fitWindowCard(b, focusFit, outcomes, saleRef));
  const r = d.reported || {}, m = d.measured || {};
  const s = steerBox(undefined, "refresh_status");
  const rf = d.refresh || {}, every = rf.auto ? b.status_refresh_hours || "" : b.status_refresh_hours ?? G.boot.settings.status_refresh_hours;
  const period = h("select", { tip: rf.tip, onchange: guard(async e => { const el = e.target; await api(`businesses/${b.id}`, { method: "PATCH", body: { status_refresh_hours: el.value === "" ? null : +el.value } }); el._typed = false; toast("Refresh period saved", "success"); }) },
    [...(rf.auto ? [["", rf.auto]] : []), [6, "every 6 h"], [12, "every 12 h"], [24, "daily"], [48, "every 2 days"], [168, "weekly"], ...(rf.auto ? [] : [[0, "never"]])].map(([v, l]) => h("option", { value: v, selected: String(every) === String(v) || null }, l)));
  box.appendChild(h("div", { class: "card" },
    h("div", { class: "row spread" }, h("div", null, h("h3", { style: { margin: 0 } }, "Collection status ", r.phase ? h("span", { class: "badge plain" }, r.phase) : null),
      h("div", { class: "small muted" }, d.reported_at ? `reported by the robot ${ago(d.reported_at)}` : "not reported yet", rf.checked_at ? ` · checked by the app ${ago(rf.checked_at)}` : "", d.measured_at ? ` · files measured ${ago(d.measured_at)}` : "")),
      h("div", { class: "row" }, h("span", { class: "small muted" }, "Data check"), period, h("button", { class: "btn sm primary", tip: "A robot re-checks every source and reports the collection status now", onclick: busy(async () => { if (await doAction("refresh_status", s.value())) s.clear(); }) }, "Update now"))),
    r.summary ? h("p", { style: { marginTop: ".6rem" } }, r.summary) : h("p", { class: "muted", style: { marginTop: ".6rem" } }, "The robot reports collection status in a fixed format once discovery has found the sources."), s.el,
    d.last_error ? h("div", { class: "banner error", style: { marginTop: ".6rem" } }, h("div", null, h("b", null, "Last status report was rejected (the robot is asked to fix it): "), h("pre", { class: "small", style: { whiteSpace: "pre-wrap", margin: 0 } }, d.last_error))) : null));
  const mh = m.history || {}, mc = m.current || {}, ms = m.sales || {};
  const un = d.unsettled || {}, ut = un.tiles || {};
  const joined = (...parts) => parts.filter(Boolean).join(" · ");
  const tipped = (line, part) => part && ut.tip ? h("span", { tip: ut.tip, "data-unsettled": "1" }, line) : line;
  const rowsLine = `files: ${int(mh.rows)} · T ${mh.T_min ?? "—"}…${mh.T_max ?? "—"}`;
  const qtyLine = ut.qty || `best quantity: ${int(mh.max_labeled_rows_one_qty)} labelled`;
  const featLine = r.features?.from ? `${String(r.features.from).slice(0, 16)} → ${String(r.features.to || "").slice(0, 16)}` : (m.features?.names || []).slice(0, 4).join(", ");
  box.appendChild(h("div", { class: "grid g4", style: { marginTop: "14px" } },
    stat("Historical menus", int(r.menus?.historical_menus ?? mh.menus),
      tipped(joined(`files: ${int(mh.menus)}`, ut.menus), ut.menus)),
    stat("History rows", int(r.menus?.historical_rows ?? mh.rows), tipped(joined(rowsLine, ut.rows), ut.rows)),
    stat("Labelled rows", int(r.menus?.labeled_rows ?? mh.labeled_rows),
      tipped(joined(qtyLine, ut.labeled), ut.labeled || ut.qty)),
    stat("Keys (historical)", int(r.keys?.historical ?? mh.keys), `${int(r.keys?.with_sales)} with sales`),
    stat("Features", int(r.features?.count ?? m.features?.count), d.feature_columns ? [featLine, h("div", { class: "ds-p34cols", tip: d.feature_columns.tip }, d.feature_columns.text)] : featLine),
    stat("Sales datapoints", int(r.sales?.rows ?? ms.rows), `${int(r.sales?.keys ?? ms.keys)} keys`),
    stat("Last history update", r.menus?.last_history_update ? ago(r.menus.last_history_update) : "—", r.menus?.last_date ? `last tick ${String(r.menus.last_date).slice(0, 16)}` : ""),
    stat("Current menu (T=0)", int(r.current_menu?.rows ?? mc.rows), r.current_menu?.updated_at ? `updated ${ago(r.current_menu.updated_at)}${r.current_menu.valid_until ? " · valid until " + String(r.current_menu.valid_until).slice(11, 16) : ""}` : `${int(mc.keys)} keys`)));
  const lv = d.last_validate;
  box.appendChild(h("div", { class: "grid g2", style: { marginTop: "14px" } },
    h("div", { class: "card" }, h("h3", null, "Ready for P34?"),
      h("table", { class: "t" }, (m.readiness || []).map(c => h("tr", null, h("td", null, c.state === "pass" ? h("span", { class: "pos" }, "✓") : c.state === "warn" ? h("span", { class: "gold" }, "!") : h("span", { class: "neg" }, "✗")),
        h("td", { class: "rdy" }, c.check), h("td", { class: "small dim" }, c.detail)))),
      un.line ? h("p", { class: "small dim ds-unsettled", "data-unsettled": "1", style: { marginTop: ".5rem" } }, unsettledChip({ unsettled: true, until: un.until, past: !!un.past, tip: un.tip || "" }, un.block, { small: true }), " ", un.line) : null,
      un.pending ? h("p", { class: "small dim ds-unsettled-pending", "data-unsettled": "1", style: { marginTop: ".5rem" } }, un.pending) : null,
      d.history_check && (d.history_check.rows || []).length ? h("div", { style: { marginTop: ".6rem" } },
        h("div", { class: "small muted" }, `${d.history_check.title} · counted ${ago(d.history_check.at)}`,
          d.history_check.held_words ? h("b", { class: "neg" }, ` — ${d.history_check.held_words}`) : null),
        h("table", { class: "t" }, d.history_check.rows.map(c => h("tr", null, h("td", null, c.state === "pass" ? h("span", { class: "pos" }, "✓") : c.state === "warn" ? h("span", { class: "gold" }, "!") : h("span", { class: "neg" }, "✗")),
          h("td", { class: "rdy" }, c.check), h("td", { class: "small dim" }, c.detail))))) : null,
      lv ? h("p", { class: "small", style: { marginTop: ".6rem" } }, `Last /validate ${ago(lv.at)}: `, lv.ok ? h("b", { class: "pos" }, "ok") : h("b", { class: "neg" }, "not ok"),
        (lv.errors || []).length ? h("ul", { class: "small" }, lv.errors.map(e => h("li", null, `${e.code || e.check || ""}: ${e.detail || ""}`))) : null,
        (d.validate_warnings || []).length ? h("ul", { class: "small" }, d.validate_warnings.map(w => h("li", null, h("span", { class: "gold" }, "! "), `${w.code || ""}: ${w.detail || ""}`, w.at ? h("span", { class: "dim" }, ` (from P34's /validate ${ago(w.at)})`) : null))) : null,
        un.validate ? h("div", { class: "small dim", "data-unsettled": un.block ? "1" : null, style: { marginTop: ".3rem" } }, un.block && un.validate_tip ? [unsettledChip(
          { unsettled: true, until: un.validate_until || "", past: !!un.validate_past, tip: un.validate_tip },
          un.validate_learned === undefined ? un.block : { ...un.block, learned: !!un.validate_learned }, { small: true }), " "] : null, `${un.validate}.`,
          un.validate_check ? h("div", { class: "ds-validate-check" }, un.validate_check) : null) : null) : null),
    h("div", { class: "card" }, h("h3", null, "Sources"),
      (r.sources || []).length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tr", null, ["Source", "Kind", "Status", "Rows", "Last run"].map(x => h("th", null, x))),
        r.sources.map(s => h("tr", null, h("td", null, safeUrl(s.url) ? h("a", { href: safeUrl(s.url), target: "_blank", rel: "noopener noreferrer" }, s.name) : s.name, s.error ? h("div", { class: "tiny neg" }, s.error) : null, s.notes ? h("div", { class: "tiny muted" }, s.notes) : null),
          h("td", { class: "small" }, s.kind), h("td", null, h("span", { class: "badge " + (s.status === "ok" ? "NEW" : s.status === "failed" ? "HARD" : "plain") }, s.status)), h("td", { class: "num" }, int(s.rows)), h("td", { class: "small" }, ago(s.last_run)))))) :
        h("p", { class: "muted" }, "No sources reported yet."),
      (r.issues || []).length ? h("div", null, h("h4", { style: { marginTop: ".8rem" } }, "Issues"), h("ul", { class: "small" }, r.issues.map(x => h("li", null, x)))) : null,
      (r.next_steps || []).length ? h("div", null, h("h4", null, "Next steps"), h("ul", { class: "small" }, r.next_steps.map(x => h("li", null, x)))) : null)));
  const lab = d.labels || {};
  box.appendChild(h("div", { class: "card", style: { marginTop: "14px" } }, h("h3", null, "Collectors (run by the scheduler, no LLM)"),
    d.collectors.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tr", null, ["Name", "Every", "Last run", "Exit", "Memory", lab.volume || "", "Next", ""].map(x => h("th", { tip: x && x === lab.volume ? lab.volume_tip : null }, x))),
      d.collectors.map(c => h("tr", null, h("td", null, h("b", null, c.name), h("div", { class: "tiny muted mono" }, c.command),
        c.last_output ? h("details", null, h("summary", { class: "tiny muted", tip: "Show what this collector printed last time" }, "last output"), h("pre", { class: "tiny", style: { whiteSpace: "pre-wrap" } }, c.last_output)) : null),
        h("td", { class: "small" }, `${num(c.every_minutes)} min`), h("td", { class: "small" }, ago(c.last_at)), h("td", null, c.last_exit === null ? "—" : c.last_exit === 0 ? h("span", { class: "pos" }, "0") : h("span", { class: "neg" }, String(c.last_exit))),
        h("td", { class: "small" }, c.memory ? h("span", { class: { warn: "gold", bad: "neg" }[c.memory.level] || "", tip: c.memory.tip }, c.memory.text) : "—"),
        h("td", { class: "small wf-colvol" }, c.volume ? [miniSpark(c.volume.series, { w: 84, h: 20, label: c.volume.label }), h("div", { class: c.volume.series.length ? "" : "muted", tip: c.volume.tip }, c.volume.label)] : "—"),
        h("td", { class: "small" }, c.status === "paused" ? "paused" : ago(c.next_at), c.overdue && c.status !== "paused" ? h("div", { class: "tiny gold" }, c.overdue) : null),
        h("td", null, h("div", { class: "row" }, h("button", { class: "btn sm ghost", tip: "Run this collector once now, outside its schedule (no LLM, no robot spend)", onclick: busy(async () => { const r = await api(`collectors/${c.id}/run`, { body: {} }); toast(r && r.note || "Queued"); }) }, "Run now"),
          h("button", { class: "btn sm ghost", tip: c.status === "paused" ? "Put this collector back on its schedule" : "Stop running this collector on its schedule until you resume it", onclick: busy(async () => { const r = await api(`collectors/${c.id}/${c.status === "paused" ? "resume" : "pause"}`, { body: {} }); if (r && r.note) toast(r.note); renderTab(); }) }, c.status === "paused" ? "Resume" : "Pause"))))))) :
      h("p", { class: "muted" }, "No collectors registered yet — the robot writes them in the Collect stage.")));
  box.appendChild(h("h2", { style: { marginTop: "22px" } }, "Improve the data"));
  box.appendChild(actionGrid([
    ["add_data_sources", "Add more data sources", "Deeper history, more labelled outcomes, cost data."],
    ["add_deal_sources", "Add more deal sources", "More opportunities on the current menu."],
    ["prefilter_deals", "Pre-filter deals", "Hard constraints before scoring (budget, categories, logistics) — reported as “why we said no”."],
    ["add_features", "Add more features", "The robot looks for facts P34 cannot get from your tables (outside sources, figures of the wider market, more about each item, texts), tests them on past menus and adds what is worth it."],
  ]));
  box.appendChild(lb);
}

function fitWindowCard(b, focus = false, outcomes = null, saleRef = null) {
  const slot = h("div", { class: "wf-fitwin-slot" });
  import("./fitwindow.js").then(m => m.renderFitWindow(slot, b, { focus, outcomes, saleRef })).catch(e => {
    if (!isGone(e)) slot.replaceChildren(h("div", { class: "banner error" }, String(e.message || e)));
  });
  return slot;
}

function saleReference(b) {
  const slot = h("div", { class: "wf-saleref-slot" });
  import("./salereference.js").then(m => m.renderSaleReference(slot, b)).catch(() => slot.replaceChildren());
  return slot;
}

function actionGrid(items) {
  return h("div", { class: "grid g2" }, items.map(([action, title, desc]) => {
    const s = steerBox(undefined, action);
    return h("div", { class: "actbtn" }, h("div", { class: "row spread" }, h("b", null, title),
      h("button", { class: "btn sm primary", tip: `Start a robot on this now: ${title.toLowerCase()} (uses robot tokens; add a comment to steer it)`, onclick: busy(async () => { if (await doAction(action, s.value())) s.clear(); }) }, "Go")),
      h("div", { class: "desc" }, desc), s.el);
  }));
}

async function tCatalog(box, b) {
  const nav = PAGE.nav;
  const st = { table: V.params.get("table") || "catalog", q: V.params.get("q") || "", offset: 0, limit: 50 };
  const sel = h("select", { style: { width: "auto" }, tip: "Which table to show: the unit catalogue, or one of the P34 tables exactly as they will be submitted", onchange: guard(e => { st.table = e.target.value; st.offset = 0; return load(); }) },
    [["catalog", "Unit catalog (keys)"], ["current_menu", "Current menu (T=0)"], ["menus", "Historical menus"], ["sales", "Sales tape"]].map(([v, l]) => h("option", { value: v, selected: st.table === v || null }, l)));
  const q = h("input", { type: "search", placeholder: "Search text columns…", value: st.q, style: { maxWidth: "320px" } });
  q.addEventListener("input", debounce(guard(() => { st.q = q.value; st.offset = 0; return load(); }), 300));
  const info = h("span", { class: "small muted" });
  const pager = h("div", { class: "row" });
  const wrap = h("div", { class: "tablewrap" });
  box.append(h("div", { class: "card" }, h("div", { class: "row spread", style: { marginBottom: ".7rem" } }, h("div", { class: "row" }, sel, q), h("div", { class: "row" }, info, pager)), wrap,
    h("p", { class: "tiny muted", style: { marginTop: ".5rem" } }, "Click a key to see every row the robot collected for it. The catalog table (data/catalog.*) carries the human-readable descriptions; the others are the P34 tables exactly as they will be submitted.")));
  let seq = 0;
  async function load() {
    const my = ++seq;
    const res = await api(`businesses/${b.id}/table/${st.table}?offset=${st.offset}&limit=${st.limit}&q=${encodeURIComponent(st.q)}`);
    if (my !== seq || stale(nav)) return;
    info.textContent = res.file ? `${int(res.total)} rows · ${res.file}` : "no file yet";
    wrap.innerHTML = "";
    if (!res.columns.length) { wrap.appendChild(h("div", { class: "empty" }, `No ${st.table} table yet — the robot writes data/${st.table}.parquet.`)); pager.innerHTML = ""; return; }
    const t = h("table", { class: "t" }, h("tr", null, res.columns.map(c => h("th", null, c))));
    for (const row of res.rows) t.appendChild(h("tr", null, res.columns.map(c => {
      const v = row[c];
      if (c === "key") return h("td", null, h("a", { href: "#", title: "Show every row collected for this key", onclick: e => { e.preventDefault(); guard(keyDrawer)(b, v); } }, String(v)));
      if (safeUrl(v)) return h("td", { class: "small" }, h("a", { href: safeUrl(v), target: "_blank", rel: "noopener noreferrer" }, "link ↗"));
      return h("td", { class: typeof v === "number" ? "num" : "small" }, v === null ? "" : typeof v === "number" ? num(v) : String(v).slice(0, 140));
    })));
    wrap.appendChild(t);
    pager.innerHTML = "";
    pager.append(h("button", { class: "btn sm ghost", tip: "Show the previous page of rows", disabled: st.offset === 0 || null, onclick: busy(() => { st.offset = Math.max(0, st.offset - st.limit); return load(); }) }, "‹ Prev"),
      h("span", { class: "small muted" }, `${st.offset + 1}–${Math.min(st.offset + st.limit, res.total)}`),
      h("button", { class: "btn sm ghost", tip: "Show the next page of rows", disabled: st.offset + st.limit >= res.total || null, onclick: busy(() => { st.offset += st.limit; return load(); }) }, "Next ›"));
  }
  await load();
}

export async function keyDrawer(b, key) {
  const parts = await Promise.all(["catalog", "current_menu", "menus", "sales"].map(t => api(`businesses/${b.id}/table/${t}?key=${encodeURIComponent(key)}&limit=200`).then(r => [t, r])));
  modal(h("div", null, h("h2", null, "Key ", h("code", null, String(key))),
    parts.map(([t, r]) => h("div", { style: { marginBottom: "1rem" } }, h("h4", null, `${t} — ${r.total} rows`),
      r.rows.length ? h("div", { class: "tablewrap", style: { maxHeight: "260px" } }, h("table", { class: "t" }, h("tr", null, r.columns.map(c => h("th", null, c))),
        r.rows.map(row => h("tr", null, r.columns.map(c => h("td", { class: "small" }, row[c] === null ? "" : typeof row[c] === "number" ? num(row[c]) : String(row[c]).slice(0, 120))))))) : h("p", { class: "muted small" }, "none")))), { wide: true });
}

const READY = ["proposed", "cart_ready"];
const TRADE_STATUS = {
  proposed: ["s-gold", "proposed", "Proposed by the robot — waiting for you"], cart_ready: ["s-gold", "cart ready", "The cart is built — open it, pay, then mark the trade placed"],
  committed: ["s-blue", "placed", "You placed this trade; the robot monitors it"], open: ["s-blue", "open", "Placed and open on the market"],
  settled: ["s-green", "settled", "Settled — the outcome is known"], cancelled: ["s-grey", "discarded", "Discarded — the robot does not pursue it"],
  expired: ["s-grey", "expired", "Expired — the cart or proposal went stale (its market session passed); it is kept for the record"],
};
const POS_STATUS = {
  open: ["s-blue", "open", "Open on the market; the robot's monitor tracks it"], settled: ["s-green", "settled", "Settled — the result is final"],
  closed: ["s-grey", "closed", "Closed"], pending: ["s-grey", "pending", "Waiting for the market to confirm it"], cancelled: ["s-grey", "cancelled", "Cancelled"],
  stale: ["s-amber", "stale", "Stale — its settlement passed and the market sent no update; the robot's trade monitor is asked to reconcile it"],
};
const statusBadge = (map, s) => { const [cls, label, tip] = map[s] || ["s-grey", s, s]; return h("span", { class: `badge ${cls}`, title: tip }, label); };
const OLD_POSITION_S = 30 * 86400;
const oldPosition = p => ["settled", "closed", "stale"].includes(p.status) && ageOf(p.updated_at) > OLD_POSITION_S;

async function tTrades(box, b) {
  const nav = PAGE.nav;
  const [fits, tr] = await Promise.all([api(`businesses/${b.id}/fits`), api(`businesses/${b.id}/trades`)]);
  if (stale(nav)) return;
  const s = steerBox(undefined, "recompute");
  if (b.schedule_source === "schedule") box.appendChild(h("div", { class: "card" }, h("h3", null, "Schedule"), scheduleLine(b, assembleButton(s)), s.el));
  else {
    const cad = h("input", { type: "text", value: b.cadence || "", placeholder: b.recommended_cadence || "e.g. 1d, 10h, weekly", style: { width: "150px" }, "data-draft": "cadence", "aria-label": "Cadence" });
    box.appendChild(h("div", { class: "card" }, h("div", { class: "row spread" },
      h("div", null, h("h3", { style: { margin: 0 } }, "Next menu"), h("div", { class: "small muted" }, b.recommended_cadence ? `Robot recommends ${b.recommended_cadence}${b.cadence_reason ? " — " + b.cadence_reason : ""}` : "The robot recommends a cadence once it knows how this market executes.")),
      h("div", { class: "row" }, h("span", { class: "small muted" }, "Cadence"), cad, h("button", { class: "btn sm", tip: "Save the cadence — how often the robot assembles a new menu (15m, 2h, 1d, weekly…)", onclick: busy(async () => { await api(`businesses/${b.id}`, { method: "PATCH", body: { cadence: cad.value } }); cad._typed = false; toast("Saved", "success"); await reloadB(); }) }, "Save"),
        assembleButton(s))), s.el));
  }

  const open = tr.trades.filter(t => READY.includes(t.status));
  box.appendChild(h("div", { class: "card" + (open.length ? " readycard" : "") }, h("h3", null, "Trades ready for you", open.length ? h("span", { class: "count", attn: attnRise(`trades:${b.id}`, open.length) }, open.length) : null),
    open.length ? open.map(t => tradeBlock(t)) : h("p", { class: "muted" }, "None waiting. When P34 selects deals, the robot prepares the cart or the order sheet here and in the checklist.")));

  const pos = tr.positions;
  const totals = pos.reduce((a, p) => { a.pnl += (p.realized_pnl ?? p.pnl_so_far ?? 0); a.open += p.status === "open" ? 1 : 0; a.stale += p.status === "stale" ? 1 : 0; return a; }, { pnl: 0, open: 0, stale: 0 });
  const recent = pos.filter(p => !oldPosition(p)), older = pos.filter(oldPosition);
  const posRow = p => h("tr", { class: p.status === "stale" ? "stale" : "" }, h("td", { class: "small mono" }, p.id, p.market_ref ? h("div", { class: "tiny muted" }, p.market_ref) : null), h("td", null, statusBadge(POS_STATUS, p.status)), h("td", { class: "num" }, num(p.qty)), h("td", { class: "num" }, usd(p.cost_basis)),
    h("td", { class: "num " + ((p.pnl_so_far || 0) >= 0 ? "pos" : "neg") }, usd(p.pnl_so_far)), h("td", { class: "num " + ((p.realized_pnl || 0) >= 0 ? "pos" : "neg") }, p.realized_pnl === null ? "—" : usd(p.realized_pnl)),
    h("td", { class: "small" }, p.settles_at || "—"), h("td", { class: "small" }, ago(p.updated_at)));
  const head = h("tr", null, ["Position", "Status", "Qty", "Cost basis", "P&L so far", "Realized", "Settles", "Updated"].map(x => h("th", { class: ["Qty", "Cost basis", "P&L so far", "Realized"].includes(x) ? "num" : "" }, x)));
  const olderBody = h("tbody", { hidden: true }, older.map(posRow));
  const olderBtn = older.length ? h("button", { class: "btn sm ghost", tip: `Show ${older.length} settled, closed or stale position${older.length > 1 ? "s" : ""} last updated more than 30 days ago`, onclick: () => {
    olderBody.hidden = !olderBody.hidden;
    setText(olderBtn, olderBody.hidden ? `Show older positions (${older.length})` : "Hide older positions");
    setTip(olderBtn, olderBody.hidden ? `Show ${older.length} position${older.length > 1 ? "s" : ""} last updated more than 30 days ago` : "Hide the positions last updated more than 30 days ago");
  } }, `Show older positions (${older.length})`) : null;
  box.appendChild(h("div", { class: "card" }, h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, "Positions"),
      pos.length ? h("span", { class: "small" }, `${totals.open} open · P&L `, h("b", { class: totals.pnl >= 0 ? "pos" : "neg" }, signedUsd(totals.pnl)), totals.stale ? h("span", { class: "gold" }, ` · ${totals.stale} stale`) : null) : null),
    pos.length ? h("div", { class: "tablewrap", style: { marginTop: ".6rem" } }, h("table", { class: "t" }, h("thead", null, head), h("tbody", null, recent.map(posRow)), olderBody)) :
      h("p", { class: "muted", style: { marginTop: ".5rem" } }, "No positions yet. After you place a trade, the robot's monitor tracks it here."),
    pos.length && !recent.length ? h("p", { class: "small muted", style: { marginTop: ".5rem" } }, "Every position is older than 30 days.") : null,
    olderBtn ? h("div", { style: { marginTop: ".5rem" } }, olderBtn) : null));

  const done = tr.trades.filter(t => !READY.includes(t.status));
  if (done.length) box.appendChild(h("div", { class: "card" }, h("h3", null, "Trade history"), done.map(t => tradeBlock(t))));

  box.appendChild(h("div", { class: "card" }, h("h3", null, "P34 fits"), fits.length ? fits.map(f => fitRow(f)) : h("p", { class: "muted" }, "No fit yet.")));
  const last = fits.find(f => f.status === "done");
  if (last) {
    const full = await api(`fits/${last.id}`);
    if (stale(nav)) return;
    const sel = full.selection;
    box.appendChild(h("div", { class: "card" }, h("h3", null, `Latest selection — ${sel.n_selected} of ${sel.n_rows} options`, sel.engine === "local" ? h("span", { class: "badge HARD" }, "local model, not P34") : null),
      predictionNote(full.prediction_notice || sel.prediction_notice, b.id),
      sel.summary ? h("p", { class: "small dim" }, typeof sel.summary === "string" ? sel.summary : JSON.stringify(sel.summary).slice(0, 400)) : null,
      sel.selected.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tr", null, h("th", null, "Key"), h("th", { class: "num" }, "Qty"), h("th", { class: "num" }, "Predicted profit")),
        sel.selected.slice(0, 300).map(r => h("tr", null, h("td", { class: "mono small" }, h("a", { href: "#", title: "Show every row collected for this key", onclick: e => { e.preventDefault(); guard(keyDrawer)(b, r.key); } }, String(r.key))), h("td", { class: "num" }, num(r.qty)), h("td", { class: "num" }, num(r.profit)))))) :
        h("p", { class: "muted" }, "P34 chose not to trade on this menu. The robot collects more data and features automatically.")));
  }
  if (b.funnel) box.appendChild(funnelCard(b.funnel));
}

function tradeBlock(t) {
  const ready = READY.includes(t.status);
  const checkout = safeUrl(t.checkout_url), cart = safeUrl(t.cart_url);
  const go = cartHref(t) || checkout || cart;
  const W = t.words, ghost = !!(ready && W && !W.in_sync), place = ready && W && W.place;
  return h("div", { class: "task trade" + (t.status === "expired" ? " expired" : ""), attn: ready ? `trade:${t.id}` : null },
    h("div", { style: { padding: ".7rem .85rem" } },
      h("div", { class: "row spread" }, h("div", null, h("b", null, `#${t.id} ${t.title}`), " ", statusBadge(TRADE_STATUS, t.status),
        confidenceLabel(t.confidence, t.confidence_value),
        W ? h("div", { class: "small dim" }, W.line) :
          h("div", { class: "small dim" }, `${t.lines.length} line${t.lines.length === 1 ? "" : "s"} · capital ${usd(t.capital)} · expected profit ${usd(t.expected_profit)}${t.committed_at ? " · placed " + ago(t.committed_at) : ""}${t.status === "expired" ? " · expired " + ago(t.updated_at) : ""}`),
        W && W.summary ? h("div", { class: "small" }, W.summary) : null,
        W && W.warn ? h("div", { class: "small gold" }, W.warn) : null,
        W && W.cart ? h("div", { class: "small" + (W.in_sync ? "" : " gold") }, W.cart) : null),
        h("div", { class: "row" },
          ghost && (checkout || cart) ? h("a", { class: "btn sm ghost", href: go, target: "_blank", rel: "noopener noreferrer", tip: W.link_tip }, W.link_label) : null,
          ready && checkout && !ghost ? h("a", { class: "btn sm primary", href: go, target: "_blank", rel: "noopener noreferrer", tip: "Open the market's checkout in a new tab — pay there yourself, then come back and press “I placed this trade”" }, "Open cart ↗") : null,
          ready && cart && !checkout && !ghost ? h("a", { class: "btn sm", href: go, target: "_blank", rel: "noopener noreferrer", tip: "Open the cart on the market in a new tab" }, "Cart ↗") : null,
          !ready && (checkout || cart) && !["expired", "cancelled"].includes(t.status) ? h("a", { class: "btn sm ghost", href: checkout || cart, target: "_blank", rel: "noopener noreferrer", tip: "Open this trade's page on the market in a new tab" }, "Market page ↗") : null,
          place ? h("a", { class: "btn sm", href: `#/b/${t.business_id}/portfolios?p=${t.id}`, tip: place.tip }, place.label) : null,
          ready && !place ? h("button", { class: "btn sm", tip: "Tell the robot you paid / placed this trade — it starts monitoring the position", onclick: busy(async () => { await api(`trades/${t.id}/commit`, { body: {} }); toast("Marked as placed — the robot monitors it now", "success"); renderTab(); }) }, "I placed this trade") : null,
          ready ? h("button", { class: "btn sm ghost", tip: "Discard this proposed trade — the robot will not pursue it", onclick: busy(async () => { await api(`trades/${t.id}/cancel`, { body: {} }); renderTab(); }) }, "Discard") : null)),
      predictionNote(t.prediction_notice, t.business_id),
      t.note ? h("p", { class: "small" + (t.status === "expired" ? " muted" : ""), style: { marginTop: ".4rem" } }, t.note) : null,
      h("details", null, h("summary", { class: "small muted", tip: "Show the lines of this trade" }, "lines"), h("table", { class: "t" }, h("tr", null, ["Key", "Title", "Qty", "Unit cost", "Expected profit"].map(x => h("th", null, x))),
        t.lines.slice(0, 200).map(l => h("tr", null, h("td", { class: "mono small" }, String(l.key)), h("td", { class: "small" }, safeUrl(l.url) ? h("a", { href: safeUrl(l.url), target: "_blank", rel: "noopener noreferrer" }, l.title || "link") : (l.title || "")),
          h("td", { class: "num" }, num(l.qty)), h("td", { class: "num" }, num(l.unit_cost)), h("td", { class: "num" }, num(l.expected_profit))))))));
}

function takeButton(f) {
  if (!f || !f.can_take) return null;
  return h("button", { class: "btn sm", style: { marginTop: ".4rem", marginRight: ".4rem" }, tip: "Stop P34's calculation now and use the portfolio it has served so far — later updates would only add trades; asks to confirm",
    onclick: busy(async () => {
      if (!await confirmAction({ title: "Use the portfolio so far?", text: "P34 stops its deeper analysis; the trades it served go on to Execute. Stopped analysis is not charged.", okText: "Use it", okTip: "Stop the calculation and take the portfolio", steer: false })) return;
      const r = await api(`fits/${f.id}/stop`, { body: {} });
      toast(r.said, "success");
      renderTab();
    }) }, "Use the portfolio so far");
}

export function lateChip(m, block = null) {
  if (!m || !m.unsettled) return null;
  const words = (block && block.words) || (m.chip ? { chip: m.chip } : {});
  return unsettledChip(m, { learned: !!m.learned, words }, { small: true });
}

function fitRow(f) {
  const live = LIVE_FIT.includes(f.status);
  const fold = "Show or hide this fit's details";
  return h("details", { class: "task fitrow", open: live || null }, h("summary", { title: fold, "data-tip": fold },
    h("span", { class: "badge " + (f.status === "done" ? "NEW" : f.status === "failed" ? "HARD" : "UPDATED") }, f.status),
    h("span", { class: "q" }, `${f.engine === "local" ? "local model" : f.engine} · ${f.model || ""} · ${f.id}`),
    live ? h("span", { class: "small", title: "Last status update from P34 — amber after 10 minutes without one, red after an hour" }, "updated ", ageWatch(p34Changed(f)))
      : h("span", { class: "small muted" }, liveAgo(f.submitted_at, { fine: false }))),
    h("div", { class: "body" },
      live ? h("div", null, bar(fitPct(f), true), h("div", { class: "small dim", style: { margin: ".3rem 0" } }, fitProgressText(f), " · submitted ", liveAgo(f.submitted_at, { fine: false }))) : null,
      fitTimes(f, live),
      f.sent_label ? h("p", { class: "small dim lb-fitcount" }, f.sent_label, lateChip(f.sent_unsettled)) : null,
      f.groups_label ? h("p", { class: "small dim lb-fitcount" }, f.groups_label) : null,
      f.v2_label ? h("p", { class: "small cy-fitv2" }, f.v2_label) : null,
      f.context_label ? h("p", { class: "small dim cy-fitctx" }, f.context_label) : null,
      predictionNote(f.prediction_notice, f.business_id || (V && V.b && V.b.id)),
      takeButton(f),
      live ? h("button", { class: "btn sm ghost", style: { marginTop: ".4rem" }, tip: "Stop this fit at P34 — the grounding work done so far is still charged; asks to confirm", onclick: busy(async () => { if (await confirmAction({ title: "Cancel this fit?", text: "Grounding work done so far is still charged.", okText: "Cancel fit", okTip: "Stop the fit at P34", danger: true, steer: false })) { await api(`fits/${f.id}/cancel`, { body: {} }); renderTab(); } }) }, "Cancel fit") : null,
      f.selection ? h("p", { class: "small" }, `${f.selection.n_selected} selected · predicted profit ${num(f.selection.predicted_profit_sum)}`) : null,
      f.error_code ? h("p", { class: "small neg" }, f.error_code) : null,
      f.diagnosis_side ? h("p", { class: "small" }, h("b", null, `Robot's diagnosis: ${f.diagnosis_side === "self" ? "our input" : "P34 side"}. `), f.diagnosis || "") : null,
      f.feedback ? h("details", null, h("summary", { class: "small muted", tip: "Show P34's own feedback on this fit" }, "P34 feedback"), h("div", { class: "md small", html: md(f.feedback) })) : null,
      f.request && f.request.parse_report ? h("details", null, h("summary", { class: "small muted", tip: "Show how P34 read the tables" }, "parse report"), h("pre", { class: "tiny", style: { whiteSpace: "pre-wrap" } }, JSON.stringify(f.request.parse_report, null, 1))) : null));
}

function addItemRow(b, W) {
  const title = h("input", { type: "text", placeholder: W.add_placeholder || "Add your own item…", "data-draft": "checklist:add" });
  let adding = false;
  const add = async () => {
    if (!title.value.trim() || adding) return;
    adding = true;
    try { await api(`businesses/${b.id}/tasks`, { body: { list: "checklist", title: title.value } }); title.value = ""; title._typed = false; renderTab(); }
    finally { adding = false; }
  };
  title.addEventListener("keydown", e => { if (e.key === "Enter") guard(add)(); });
  return h("div", { class: "row tl-add" }, h("div", { class: "grow" }, title),
    h("button", { class: "btn", tip: W.add_tip || "Add your own item to this checklist (the robot sees it too)", onclick: busy(add) }, W.add || "Add"));
}

async function tTasks(box, b) {
  const nav = PAGE.nav, v = V;
  const q = ((v.params && v.params.get("q")) || "").trim();
  const st = v.tq && v.tq.bid === b.id ? v.tq : (v.tq = { bid: b.id, q: null, shown: 0, scrolled: null, atChecklist: false });
  if (st.q !== q) Object.assign(st, { q, shown: 0, scrolled: null });
  const base = `tasks/history?bid=${encodeURIComponent(b.id)}`, qs = q ? `&q=${encodeURIComponent(q)}` : "";
  const closedUrl = (limit, before) => `${base}&status=${q ? "all" : "closed"}${qs}&limit=${limit}${before ? `&before=${before}` : ""}`;
  const [open, closed, plan, wf, T] = await Promise.all([q ? null : api(`${base}&status=open&limit=200`),
    api(closedUrl(Math.min(200, Math.max(50, st.shown)))),
    q ? null : api(`tasks/plan?bid=${encodeURIComponent(b.id)}`).catch(e => { if (isGone(e)) throw e; return null; }),
    q ? null : loadLanes(v), import("./tasks.js")]);
  if (stale(nav)) return;
  const W = closed.words || {}, PW = (plan && plan.words) || v.planWords || {};
  if (plan && plan.words) v.planWords = plan.words;
  if (!q) box.append(...needsBanners(b, `#/b/${b.id}/tasks`), stepsBlock(b, v, wf));
  if (b.answer_words && b.answer_words.intro) box.appendChild(h("p", { class: "dim tl-intro" }, b.answer_words.intro));
  box.appendChild(searchBar(W, q, nq => {
    setQuery(nq);
    renderTab().then(() => { const i = v.body && v.body.querySelector("input.tq-q"); if (i && V === v) i.focus({ preventScroll: true }); });
  }));
  const f = closed.found;
  if (f && f.text) box.appendChild(h("div", { class: "banner " + (f.ok ? "info" : "warn") + " tq-found", role: "status" },
    h("div", { class: "grow" }, f.text), f.link ? h("a", { class: "btn sm", href: f.link.href }, f.link.label, " →") : null));
  const item = t => taskItem(t, () => renderTab(), false, true, { found: !!(f && f.ok && t.id === f.id) });
  if (!q) {
    const list = h("div", { class: "tq-list tl" });
    box.append(T.legend(PW), list);
    T.drawTimeline(list, { cards: [...(open.portfolios || []).map(p => T.portfolioCard(p)), ...T.urgentFirst(open.tasks.filter(t => !T.withAgent(t))).map(item)],
      agent: open.tasks.filter(T.withAgent).map(item), told: open.tasks.filter(T.onlySays).length,
      plan, words: PW, after: [addItemRow(b, PW)],
      failed: !plan });
  }
  const rows = h("div", { class: "tq-rows" });
  let page = closed;
  const older = h("button", { class: "btn sm ghost tq-older", tip: W.older_tip });
  const drawOlder = () => {
    older.style.display = page.more ? "" : "none";
    setText(older, String(W.older || "").replace("{n}", int(page.more || 0)));
  };
  older.onclick = busy(async () => {
    const r = await api(closedUrl(50, page.before));
    if (stale(nav)) return;
    rows.append(...r.tasks.map(item));
    st.shown = rows.querySelectorAll(":scope > details.task").length;
    page = r; drawOlder();
  });
  if (closed.tasks.length) {
    if (!q) box.appendChild(h("h3", { class: "tq-head tl-head", style: { marginTop: "18px" }, title: W.closed_tip }, W.closed_head));
    rows.append(...closed.tasks.map(item));
    box.append(rows);
  } else if (q && !(f && f.text)) box.appendChild(h("div", { class: "empty" }, String(W.no_match || "").replace("{q}", q)));
  st.shown = closed.tasks.length;
  drawOlder();
  box.appendChild(h("div", { class: "row tq-more" }, older));
  const hit = f && f.ok ? box.querySelector(`details.task[data-tid="${f.id}"]`) : null;
  if (hit && st.scrolled !== f.id) { st.scrolled = f.id; whenOnPage(hit, nav, () => scrollToCard(hit)); }
  else if (!hit && v.tab === "checklist" && !st.atChecklist) {
    st.atChecklist = true;
    const ck = box.querySelector("details.task[data-list='checklist']:not(.done)") || box.querySelector(".tl-add");
    if (ck) whenOnPage(ck, nav, () => scrollToCard(ck));
  }
}

function scrollToCard(el) {
  let sc = el.parentElement;
  while (sc && sc !== document.body && !/(auto|scroll)/.test(getComputedStyle(sc).overflowY)) sc = sc.parentElement;
  const area = sc && sc !== document.body ? sc.getBoundingClientRect() : { top: 0, bottom: innerHeight, left: 0, right: innerWidth };
  const top = Math.max(area.top, 0), bottom = Math.min(area.bottom, innerHeight);
  let cover = 0;
  const x = Math.round((Math.max(area.left, 0) + Math.min(area.right, innerWidth)) / 2);
  for (const o of document.elementsFromPoint(x, top + 1)) {
    if (o === el || o.contains(el) || el.contains(o)) continue;
    const pos = getComputedStyle(o).position;
    if (pos === "sticky" || pos === "fixed") cover = Math.max(cover, o.getBoundingClientRect().bottom - top);
  }
  const room = bottom - top - cover;
  if (el.getBoundingClientRect().height <= room) { el.scrollIntoView({ block: "center" }); return; }
  el.style.scrollMarginTop = `${Math.max(0, Math.round(cover)) + 8}px`;
  el.scrollIntoView({ block: "start" });
}

function whenOnPage(el, nav, fn, n = 0) {
  if (stale(nav)) return;
  if (el.isConnected) { fn(); return; }
  if (n < 300) requestAnimationFrame(() => whenOnPage(el, nav, fn, n + 1));
}

export function searchBar(W, q, go, extra = null) {
  const inp = h("input", { type: "search", class: "tq-q", value: q, maxlength: 200, placeholder: W.search_placeholder || "",
    "aria-label": W.search_label || null, title: W.search_tip || null, spellcheck: false, autocomplete: "off" });
  let went = false;
  const send = nq => { inp._typed = false; go(nq); };
  const run = () => { const nq = inp.value.trim(); if (nq !== q && !went) { went = true; setTimeout(() => { went = false; }, 300); send(nq); } };
  inp.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); run(); } });
  inp.addEventListener("search", () => { if (!inp.value.trim() && q) run(); });
  return h("div", { class: "tq-bar" }, extra, h("div", { class: "grow tq-qbox" }, inp),
    h("button", { class: "btn sm", tip: W.search_tip, onclick: run }, W.search_button || ""),
    q ? h("button", { class: "btn sm ghost", tip: W.clear_tip, onclick: () => send("") }, W.clear) : null);
}

function setQuery(q) {
  const [path, qs] = location.hash.replace(/^#\/?/, "").split("?");
  const p = new URLSearchParams(qs || "");
  if (q) p.set("q", q); else p.delete("q");
  const s = p.toString();
  history.replaceState(null, "", `#/${path}${s ? "?" + s : ""}`);
  if (V) V.params = p;
}

function blocking(t) {
  if (["done", "answered", "dismissed"].includes(t.status)) return false;
  if (typeof t.blocking === "boolean") return t.blocking;
  if (["browser_handoff", "browser_session"].includes(t.category)) return true;
  const biz = (G.businesses || []).find(x => x.id === t.business_id) || (V && V.b && V.b.id === t.business_id ? V.b : null);
  if (!biz) return false;
  if (t.list === "question") return blockedOnMember(biz);
  return t.list === "checklist" && biz.attention && ["registration", "execution", "register_need"].includes(t.category);
}

const TASK_OPEN = new Map();
const EX_FOLDED = new Set();

function explainParts(t, card, refresh) {
  const ex = t.explanation;
  if (!ex || !ex.button) return { btn: null, box: null };
  const running = ex.state === "running";
  const ask = async () => {
    card().open = true;
    EX_FOLDED.delete(t.id);
    const r = await api(`tasks/${t.id}/explain`, { body: {} });
    if (r && r.said) toast(r.said, "success");
    refresh();
  };
  const spin = () => h("span", { class: "tex-spin", "aria-hidden": "true" });
  const btn = h("button", { class: "btn sm ghost texpl" + (running ? " running" : ""), tip: ex.button_tip, disabled: running || null,
    "aria-label": ex.button,
    onclick: busy(async e => {
      e.preventDefault(); e.stopPropagation();
      if (ex.text && ex.state === "done") {
        const el = card(); el.open = true; EX_FOLDED.delete(t.id);
        const box = el.querySelector(".texbox"); if (box) { box.open = true; box.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
        return;
      }
      await ask();
    }), onkeydown: e => e.stopPropagation(), onkeyup: e => e.stopPropagation() },
    running ? spin() : h("span", { class: "tex-ic", "aria-hidden": "true" }, "?"), ex.button);
  if (!ex.text && !running && !ex.error) return { btn, box: null };
  const status = running ? h("p", { class: "small texrun", role: "status" }, spin(), ex.status) : null;
  const error = ex.error ? h("p", { class: "small neg texerr", role: "status" }, ex.error, " ",
    h("button", { class: "btn sm", onclick: busy(ask) }, ex.retry)) : null;
  if (!ex.text) return { btn, box: h("div", { class: "texbox texwait", "aria-live": "polite" }, status, error) };
  const f = ex.footer;
  const box = h("details", { class: "texbox", open: EX_FOLDED.has(t.id) ? null : true, "aria-live": "polite",
    ontoggle: e => { if (e.target !== box) return; if (box.open) EX_FOLDED.delete(t.id); else EX_FOLDED.add(t.id); } },
    h("summary", { class: "texhead", tip: ex.hide_tip }, h("b", null, ex.head),
      h("span", { class: "tiny muted" }, ` · ${ex.written}`, ex.at ? ` · ${ago(ex.at)}` : "")),
    status, error,
    linkQuestions(h("div", { class: "md small texmd", html: md(ex.text) })),
    f ? h("p", { class: "small texfoot" }, f.text, safeUrl(f.href, { hash: true }) ? h("a", { href: f.href }, f.link) : f.link, f.after) : null,
    running ? null : h("div", { class: "row texacts" }, h("button", { class: "btn sm ghost", tip: ex.again_tip, onclick: busy(ask) }, ex.again)));
  return { btn, box };
}

const QMODE = new Map();
const QVIEW = new Map();
const isRiskSetup = t => t.category === "risk" && t.list === "question" && t.status === "open" && !!t.business_id
  && (!t.ref || String(t.ref).startsWith("proposal:"));
function riskModePick(t) {
  const bid = t.business_id, box = h("div", { class: "tmode small", "data-task": String(t.id), hidden: true,
    style: { margin: ".5rem 0 .2rem" } });
  let view = QVIEW.get(bid) || null;
  const stored = () => ((view && view.strategy) || {}).mode || null;
  const draw = () => {
    const s = (view && view.strategy) || {}, opts = (s.options || []).filter(o => o && o.label);
    if (!view || !(view.can && view.can.mode) || opts.length < 2 || !opts.some(o => o.id === s.mode)) { box.hidden = true; box.replaceChildren(); return; }
    if (QMODE.get(t.id) === s.mode || !opts.some(o => o.id === QMODE.get(t.id))) QMODE.delete(t.id);
    const at = QMODE.get(t.id) || s.mode, name = (view.words || {})["strategy.title"] || "";
    const dot = key => (key && typeof core.helpDot === "function" ? core.helpDot(`qmode:${t.id}:${key}`, (view.help || {})[key]) : null);
    box.hidden = false;
    box.replaceChildren(
      h("div", { class: "row", style: { gap: ".1rem", marginBottom: ".3rem" } }, h("b", null, name), dot(s.help)),
      h("div", { class: "row tmodes", role: "group", "aria-label": name, style: { gap: ".4rem .6rem" } }, opts.map(o =>
        h("span", { class: "tmodeopt", style: { display: "inline-flex", alignItems: "center", minWidth: 0 } },
          h("button", { type: "button", class: "chip" + (o.id === at ? " on" : ""), "data-mode": o.id, "aria-pressed": o.id === at ? "true" : "false",
            "data-tip": o.label, disabled: o.disabled ? true : null,
            onclick: () => { if (o.id === "auto" && o.id !== s.mode) { consent(); return; } if (o.id === s.mode) QMODE.delete(t.id); else QMODE.set(t.id, o.id); draw(); } }, o.label),
          dot(o.help)))));
  };
  const took = v => { view = v; QVIEW.set(bid, v); draw(); };
  const load = async () => {
    let v = null;
    try { v = await api(`businesses/${bid}/risk`); } catch { v = null; }
    if (!(v && v.strategy)) return null;
    took(v);
    return v;
  };
  const consent = async () => {
    let dialog = null;
    try { dialog = (await import("./riskauto.js")).riskAutoDialog; } catch { dialog = null; }
    if (typeof dialog !== "function" || !(await dialog(bid))) return;
    QMODE.delete(t.id);
    ready = load();
    await ready;
  };
  if (view) draw();
  let ready = load();
  const put = mode => api(`businesses/${bid}/risk`, { method: "PUT", body: { levers: { mode }, base: view.seq ?? 0 } });
  const send = async () => {
    const mode = QMODE.get(t.id);
    if (!mode) return;
    if (!(await ready)) { ready = load(); if (!(await ready)) { QMODE.delete(t.id); return; } }
    if (mode === stored()) { QMODE.delete(t.id); return; }
    let r;
    try { r = await put(mode); }
    catch (e) {
      if (!(e && e.status === 409) || !(await (ready = load()))) throw e;
      if (mode === stored()) { QMODE.delete(t.id); return; }
      r = await put(mode);
    }
    QMODE.delete(t.id);
    if (r && r.view && r.view.strategy) took(r.view);
    if (r && r.said) toast(r.said, "success");
  };
  return { box, send };
}

export function taskItem(t, refresh, showBiz = false, showRef = false, { found = false } = {}) {
  const isQ = t.list === "question";
  const done = ["done", "answered", "dismissed"].includes(t.status);
  const action = !done && t.action && safeUrl(t.action.url, { hash: true }) ? t.action : null;
  const more = !done && action && t.action_more && safeUrl(t.action_more.url, { hash: true }) ? t.action_more : null;
  const ask = isAsk(t), freeText = !(isQ && (t.vault_name || t.pick_only || ask));
  const ans = h("textarea", { rows: 2, placeholder: "Your answer…", "data-draft": `answer:${t.id}` });
  const mode = isRiskSetup(t) && !(G.boot && G.boot.viewer && G.boot.viewer.guest) ? riskModePick(t) : null;
  const read = t.stamp ? { read: t.stamp } : {};
  const send = async (op, body) => { try { return await api(`tasks/${t.id}/${op}`, { body: { ...body, ...read } }); } catch (e) { if (t.stamp && e && e.status === 409) refresh(); throw e; } };
  const answer = async text => { if (mode) await mode.send(); const r = await send("answer", { answer: text }); ans.value = ""; const p = r.routed && r.routed.propose; if (!p) toast(r.said, r.asked_again ? "info" : "success"); refresh(); await runProposal(t.business_id, p); };
  const fold = isQ ? "Show or hide this question" : "Show or hide this item's details";
  const link = l => {
    const inApp = safeUrl(l.url, { hash: true }) && String(l.url).startsWith("#/"), url = safeUrl(l.url, { hash: true, mailto: true });
    if (!url) return h("span", { class: "muted" }, l.title || l.url, " ");
    return inApp ? h("a", { href: url }, l.title, " →") : h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, l.title, " ↗");
  };
  const src = t.source || null;
  const guest = !!(G.boot && G.boot.viewer && G.boot.viewer.guest), svcDown = !done && t.wait === "service_down";
  const blk = blocking(t) && !(guest && svcDown), alarm = svcDown && !guest && !(src && src.recovering);
  const ownerOnly = guest && ["ugs_trust", "ugs_health", "prediction_recalculation", "browser_link", "browser_access", "cost_structure", "risk"].includes(t.category)
    || guest && (!!t.own || !!t.owner_only);
  const acts = !done && !guest && Array.isArray(t.actions) ? t.actions : [];
  const reg = !guest && t.registration ? t.registration : null, regOn = !done && isOpen(reg), offer = !done && !guest && !regOn && t.offer ? t.offer : null;
  if (guest && svcDown && src && src.guest_title) t = { ...t, title: src.guest_title, wait_label: src.guest_wait || t.wait_label };
  if (guest && t.registration && t.registration.line) t = { ...t, wait_label: t.registration.line };
  const keep = e => e.stopPropagation();
  const srcLink = (text, cls) => h("a", { class: cls, href: src.href, tip: src.tip, onclick: keep, onkeydown: keep, onkeyup: keep }, text);
  const where = !src ? (showBiz && t.business_name ? h("span", { class: "small muted" }, t.business_name) : null)
    : showBiz ? srcLink(src.label, "tsrc") : showRef && src.ref_label ? srcLink(src.ref_label, "tsrc tref") : null;
  const numEl = t.number_label ? h("span", { class: "tnum", title: t.number_tip || null }, t.number_label) : null;
  const title = ask ? h("span", { class: "q" }, plain(t.title)) : linkQuestions(h("span", { class: "q" }, t.title));
  const key = `${t.id}:${done ? 1 : 0}`, dflt = (!done && (isQ || acts.length > 0 || !!reg)) || (!!reg && (reg.actions || []).some(a => a.main)) || found, pref = TASK_OPEN.get(key);
  let el = null;
  const ex = ask ? { btn: null, box: null } : explainParts(t, () => el, refresh);
  el = h("details", { class: "task" + (done ? " done" : "") + (blk ? " blocking" : "") + (found ? " found" : ""), attn: blk ? `task:${t.id}` : null,
    open: (pref === undefined ? dflt : pref) || null, "data-tid": String(t.id), "data-list": t.list || null,
    ontoggle: e => {
      if (e.target !== el) return;
      if (el.open === dflt) TASK_OPEN.delete(key);
      else { TASK_OPEN.set(key, el.open); if (TASK_OPEN.size > 2000) TASK_OPEN.delete(TASK_OPEN.keys().next().value); }
    } },
    h("summary", { title: fold, "data-tip": fold },
      isQ ? h("span", { class: "badge " + (done ? "plain" : "PROMOTED") }, done ? t.status : "question")
        : ownerOnly ? h("span", { class: "cbx" + (done ? " on" : ""), style: { cursor: "default", opacity: ".45" }, title: "Only the owner of this app decides this", "aria-hidden": "true" }, done ? "✓" : "")
        : regOn ? dot(reg)
        : acts.length ? h("span", { class: "badge PROMOTED" }, "to do")
        : h("button", { class: "cbx" + (done ? " on" : ""), "aria-label": done ? "Mark not done" : "Mark done", tip: done ? "Mark this item not done again" : "Mark this item done — the robot sees it",
          onclick: busy(async e => { e.preventDefault(); try { said(await api(`tasks/${t.id}/${done ? "reopen" : "done"}`, { body: done ? {} : { shown: t.title, ...(t.listing ? { content: t.listing.sha } : {}) } })); } finally { refresh(); } }) }, done ? "✓" : ""),
      showBiz ? where : null, numEl, title, showBiz ? null : where,
      ex.btn ? h("span", { class: "texrow" }, ex.btn) : null,
      h("span", { class: "tiny muted tago" }, ago(t.created_at))),
    h("div", { class: "body" },
      done && t.answered_label ? h("p", { class: "small dim tby" }, t.answered_label, t.answered_at ? ` · ${ago(t.answered_at)}` : "") : null,
      !done && t.wait_label && !(regOn && reg.line) ? h("div", { class: "twait" + (blk ? " blocking" : "") }, t.wait_label) : null,
      !done && t.reassess_line ? linkQuestions(h("p", { class: "small troute" }, t.reassess_line)) : null,
      t.body && !hasForm(t) ? (ask ? h("div", { class: "small rg-text" }, plain(t.body)) : linkQuestions(h("div", { class: "md small", html: md(t.body) }))) : null,
      reg ? regBox(t, refresh) : null,
      action || offer ? h("div", { class: "row" + (offer ? " rg-offers" : ""), style: { margin: ".4rem 0" } },
        action ? h("a", { class: `btn sm ${regOn ? "ghost" : "primary"} taskaction`, href: action.url, tip: action.tip }, action.label, " →") : null,
        more ? h("a", { class: "btn sm ghost taskaction2", href: more.url, tip: more.tip }, more.label, " →") : null,
        offer ? offerBtn(t, refresh) : null) : null,
      !done && !guest && t.quiet_line ? h("p", { class: "small dim rg-quiet" }, t.quiet_line) : null,
      !done && !guest && t.listing ? later(import("./listingbox.js").then(m => m.listingBox(t.listing))) : null,
      acts.length ? h("div", { class: "row topts tacts" }, acts.map(a => actBtn(a, refresh, regOn ? { cls: "ghost" } : {}))) : null,
      t.links && t.links.length ? h("div", { class: "linklist small" }, t.links.filter(l => (!action || l.url !== action.url) && (!more || l.url !== more.url) && (!ask || String(l.url).startsWith("#/"))).map(link)) : null,
      t.answer && (isQ || done) ? h("p", { class: "small tans" }, h("b", null, `${t.answer_head || "Your answer:"} `), t.answer) : null,
      isQ && done && t.reopen && !ownerOnly ? h("div", { class: "row", style: { margin: ".4rem 0" } },
        h("button", { class: "btn sm", tip: t.reopen.tip, onclick: busy(async () => { try { await api(`tasks/${t.id}/reopen`, { body: { question_review: true } }); } catch (e) { toast(e.message, "error"); } refresh(); }) }, t.reopen.label)) : null,
      isQ && t.routed_label ? h("p", { class: "small dim troute" }, t.routed_label) : null,
      ex.box,
      isQ && !done ? h("div", null,
        mode ? mode.box : null,
        t.options && t.options.length && !ownerOnly ? h("div", { class: "row topts", style: { margin: ".4rem 0" } }, t.options.map((o, i) => {
          const dot = Array.isArray(t.option_help) && typeof core.helpDot === "function" ? core.helpDot(`option:${t.id}:${i}`, t.option_help[i]) : null;
          const tip = (t.option_tips || [])[i];
          const btn = h("button", { class: i === t.option_main ? "btn sm primary" : "btn sm", ...(dot ? { "data-tip": tip || o, title: tip || null } : { tip }), onclick: busy(() => answer(o)) }, o);
          return dot ? h("span", { class: "topt" }, btn, dot) : btn;
        })) : null,
        freeText && !ownerOnly ? ans : null, ownerOnly ? null : h("div", { class: "row", style: { marginTop: ".4rem" } },
          freeText ? h("button", { class: "btn sm primary", tip: t.answer_tip, onclick: busy(async () => { if (!ans.value.trim()) return; await answer(ans.value); }) }, "Answer") : null,
          t.stays ? null : h("button", { class: "btn sm ghost", tip: t.dismiss_tip, onclick: busy(async () => { await send("dismiss", {}); refresh(); }) }, "Dismiss"))) : null));
  if (alarm) el.classList.add("alarm");
  return el;
}

function later(part) {
  const box = h("div");
  part.then(el => box.append(el)).catch(() => {});
  return box;
}

async function tRobots(box, b) {
  const nav = PAGE.nav;
  const [runs, mons, notes] = await Promise.all([api(`runs?business_id=${b.id}&include_closed=true&limit=80`), api(`businesses/${b.id}/monitors`),
    api(`businesses/${b.id}/notes`).catch(e => ({ error: e }))]);
  if (stale(nav)) return;
  box.appendChild(h("p", { class: "dim" }, "Two robots work every business: the execution robot (an AI coding agent — HyperC's default, or the one you chose in Settings → Agents) does the work, with full access to this business's folder; the supervisor (a fixed state machine with a fast-model judge) checks its output on every run end and on a timer, and decides the next step. Sub-robots run in parallel — data monitoring, trade status, research."));
  box.appendChild(seniorBar(b));
  box.appendChild(reviewsCard(b));
  box.appendChild(notesCard(b, notes));
  const role = h("select", { style: { width: "auto" }, tip: "What the sub-robot does: research, watch the data collection, or watch trade status" }, ["research", "data_monitor", "trade_monitor"].map(r => h("option", { value: r }, r.replace("_", " "))));
  const title = h("input", { type: "text", placeholder: "Title" });
  const prompt = h("textarea", { rows: 3, placeholder: "What should the sub-robot do? It reads AGENTS.md and works in the same folder." });
  box.appendChild(h("div", { class: "card" }, h("h3", null, "Spawn a parallel sub-robot"), h("div", { class: "row" }, role, h("div", { class: "grow" }, title)), prompt,
    h("button", { class: "btn primary", style: { marginTop: ".5rem" }, tip: "The robot starts a parallel sub-robot for this task (uses robot tokens); a new thinking tab opens", onclick: busy(async () => {
      const r = await api(`businesses/${b.id}/action`, { body: { action: "steer", steer: `Spawn a parallel sub-robot with \`hcb subtask spawn --role ${role.value} --title "${title.value.replace(/"/g, "'")}" --prompt "..."\` for: ${prompt.value}` } });
      title.value = ""; prompt.value = "";
      toast("The robot is spawning it", "success"); if (r.run_id) openRun(r.run_id);
    }) }, "Spawn")));
  box.appendChild(h("div", { class: "card" }, h("h3", null, "Runs (thinking processes)"), h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("tr", null, ["Run", "Kind", "Status", "Started", "Billed tokens in/out", "Cost", "Outcome"].map(x => h("th", null, x))),
    runs.map(r => h("tr", null, h("td", null, h("a", { href: "#", title: "Open this run's thinking in the console", onclick: e => { e.preventDefault(); openRun(r.id); } }, r.title)), h("td", { class: "small" }, r.kind + (r.role ? "/" + r.role : "")),
      h("td", null, ["running", "queued"].includes(r.status) ? h("span", { class: "runst" }, h("span", { class: "livedot" }), r.status) : h("span", null, r.status)), h("td", { class: "small" }, ago(r.started_at || r.created_at)),
      h("td", { class: "small" }, r.tokens_in ? `${int(r.tokens_in)} / ${int(r.tokens_out)}` : "—", r.context_label ? h("div", { class: "dim" }, r.context_label) : null), h("td", { class: "small" }, r.cost_usd ? runCost(r, 3) : "—"),
      linkQuestions(h("td", { class: "small dim" }, (r.signal ? r.signal + ": " : "") + clipWords(r.summary || "", 140)))))))));
  box.appendChild(h("div", { class: "card" }, h("h3", null, "Monitors"), mons.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tr", null, ["Name", "Kind", "Every", "How", "Last", ""].map(x => h("th", null, x))),
    mons.map(m => h("tr", null, h("td", null, m.name), h("td", null, m.kind), h("td", null, `${num(m.every_minutes)} min`), h("td", { class: "small mono" }, m.script || "robot: " + (m.prompt || "").slice(0, 60)),
      h("td", { class: "small" }, `${ago(m.last_at)}${m.last_exit !== null && m.last_exit !== undefined ? " · exit " + m.last_exit : ""}`),
      h("td", null, h("div", { class: "row" }, h("button", { class: "btn sm ghost", tip: m.script ? "Run this check once now, outside its schedule" : "Run this check once now (a robot does it — uses robot tokens)", onclick: busy(async () => { await api(`monitors/${m.id}/run`, { body: {} }); toast("Queued"); }) }, "Run now"),
        h("button", { class: "btn sm ghost", tip: m.status === "paused" ? "Put this monitor back on its schedule" : "Stop running this monitor until you resume it", onclick: busy(async () => { await api(`monitors/${m.id}/${m.status === "paused" ? "resume" : "pause"}`, { body: {} }); renderTab(); }) }, m.status === "paused" ? "Resume" : "Pause"))))))) :
    h("p", { class: "muted" }, "No monitors yet — the robot registers a trade-status monitor once trades are committed.")));
}

function notesCard(b, d) {
  const el = h("div", { class: "card notescard" });
  let said = "";
  const draw = d => {
    if (!d || d.error) { el.replaceChildren(h("p", { class: "small neg" }, String((d && d.error && d.error.message) || "—"))); return; }
    const w = d.words || {};
    const pending = d.notes.filter(n => n.status === "pending"), done = d.notes.filter(n => n.status !== "pending");
    const item = n => h("div", { class: "noteitem " + n.status, "data-note": n.id },
      h("div", { class: "row spread", style: { gap: ".5rem", flexWrap: "nowrap", alignItems: "flex-start" } },
        h("span", { class: "small" + (n.status === "pending" ? "" : " muted") }, `#${n.id} · ${n.line} · ${ago(n.at)}`),
        n.can_withdraw ? h("button", { class: "btn sm ghost", tip: w.withdraw_tip, onclick: busy(async () => {
          const r = await api(`businesses/${b.id}/notes/${n.id}/withdraw`, { body: {} });
          toast(r.said, "success"); await reload();
        }) }, w.withdraw) : null),
      h("div", { class: "notetext" }, n.text));
    const text = h("textarea", { rows: 3, maxlength: d.limits.text_max, placeholder: w.placeholder, "aria-label": w.title, "data-draft": `note:${b.id}` });
    const add = h("button", { class: "btn primary", tip: w.add_tip, onclick: busy(async () => {
      if (!text.value.trim()) { text.focus(); return; }
      const r = await api(`businesses/${b.id}/notes`, { body: { text: text.value } });
      text.value = ""; text._typed = false;
      said = r.said || "";
      toast(r.said, "success"); await reload();
    }) }, w.add);
    el.replaceChildren(...[
      h("h3", null, w.title, d.pending_label ? h("span", { class: "small muted", style: { fontWeight: 400, marginLeft: ".5rem" } }, d.pending_label) : null),
      h("p", { class: "small dim" }, w.about),
      pending.length ? h("div", { class: "notelist" }, pending.map(item)) : done.length ? null : h("p", { class: "small muted noteempty" }, w.empty),
      done.length ? h("details", { class: "hcarch" }, h("summary", null, d.recent_label), h("div", { class: "notelist" }, done.map(item))) : null,
      d.can_add.ok ? h("div", { class: "noteadd" }, text, h("div", { class: "row", style: { marginTop: ".4rem" } }, add),
        said ? h("p", { class: "small dim noterouted", role: "status" }, said) : null)
        : h("p", { class: "small muted" }, d.can_add.why)].filter(Boolean));
  };
  const reload = async () => {
    const nd = await api(`businesses/${b.id}/notes`);
    if (!el.isConnected) return;
    const saved = drafts(el);
    draw(nd);
    restoreDrafts(el, saved);
  };
  draw(d);
  return el;
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
const SPECIAL_KEYS = new Set(["Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
  "Home", "End", "PageUp", "PageDown", "Insert", "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12"]);

function browserHint(message, detail) {
  return h("div", { class: "livehint", role: "status", "aria-live": "polite", "aria-atomic": "true" },
    h("span", { class: "live-spinner", "aria-hidden": "true" }),
    h("strong", { class: "livehint-title" }, message), h("span", { class: "livehint-detail" }, detail));
}

async function tBrowser(box, b) {
  const nav = PAGE.nav;
  if (b.archived && b.archive && b.archive.browser) { box.appendChild(h("div", { class: "banner info" }, h("div", { class: "grow" }, b.archive.browser))); return; }
  const [st, qs] = await Promise.all([api(`businesses/${b.id}/browser/state`), api(`businesses/${b.id}/tasks?list=question`).catch(() => [])]);
  if (stale(nav)) return;
  const handoffBox = h("div");
  box.appendChild(handoffBox);
  const gateBox = h("div", { class: "banner warn", role: "status", "data-gate": "google", hidden: true });
  box.insertBefore(gateBox, handoffBox);
  const drawGate = w => { gateBox.hidden = !w; gateBox.textContent = w || ""; };
  drawGate(st.google_gate);
  let sess = st.session || null, words = st.words || {}, link = st.link || {};
  const driving = () => (V && V.live && V.live.bid === b.id ? V.live.who : st.control.who) === "human";
  let opened = st.control.who === "human";
  const held = () => !opened && !driving() && !!sess && sess.state === "deferred";
  const setSess = next => {
    const was = sess;
    sess = next || null;
    if (sess && sess.state === "deferred" && !(was && was.state === "deferred" && was.task === sess.task)) opened = driving();
  };
  const startSession = async task => {
    let r;
    try {
      r = await api(`businesses/${b.id}/browser/session`, { body: { task } });
    } catch (e) {
      V.browserRefresh && V.browserRefresh();
      throw e;
    }
    if (r.said) toast(r.said, "success");
    setSess(r.session);
    drawHandoff(lastQs);
    try { loadTabsSoon(); } catch {  }
  };
  let recSt = st.recording || null;
  let recBtns = [];
  const paintRec = () => {
    const w = (recSt && recSt.words) || {};
    for (const x of recBtns) {
      setText(x, recSt && recSt.off ? (w.rec_on_again || "") : (w.rec_off || ""));
      setTip(x, w.rec_notice || "");
      x.setAttribute("aria-pressed", String(!!(recSt && recSt.off)));
      x.hidden = !recSt || !w.rec_off || (x.dataset.rec === "bar" && !(recSt.on || recSt.off || driving()));
    }
  };
  const recBtn = where => {
    if (!recSt || !recSt.words) return null;
    const btn = h("button", { class: "btn sm ghost rec-off", type: "button", "data-rec": where, onclick: busy(async () => {
      const r = await api(`businesses/${b.id}/browser/recording`, { body: { on: !!(recSt && recSt.off) } });
      recSt = { ...(recSt || {}), ...r };
      paintRec();
    }) });
    recBtns = [...recBtns.filter(x => x.dataset.rec !== where), btn];
    return btn;
  };
  let lastQs = qs;
  const drawHandoff = list => {
    lastQs = list;
    const ho = (list || []).find(t => t.category === "browser_handoff" && t.status === "open");
    if (ho) {
      handoffBox.replaceChildren(h("div", { class: "banner warn bb-need", attn: `task:${ho.id}` }, h("div", { class: "grow" }, h("b", null, "The robot needs you here. "), ho.title.replace(/^Browser:\s*/, ""),
        ho.number_label ? [" (", h("a", { class: "qlink", href: `#/b/${b.id}/tasks?q=${ho.id}`, title: ho.number_tip || null }, ho.number_label), ")"] : null,
        h("div", { class: "small dim" }, "Do it on the page below, then press “Give back to the robot” — it continues by itself.")),
        recBtn("banner"),
        words.later ? h("button", { class: "btn sm ghost", tip: words.later_tip, onclick: busy(async () => {
          const r = await api(`businesses/${b.id}/browser/session/later`, { body: { task: ho.id } });
          if (r.said) toast(r.said, "success");
          opened = false;
          V.browserRefresh && V.browserRefresh();
        }) }, words.later) : null));
      paintRec();
      return;
    }
    if (!sess) { handoffBox.replaceChildren(); return; }
    const deferred = sess.state === "deferred";
    const instead = deferred && link.instead && safeUrl(link.instead.url, { hash: true })
      ? h("a", { class: "btn sm ghost bl-instead", href: link.instead.url, tip: link.instead.tip || null }, link.instead.label) : null;
    handoffBox.replaceChildren(h("div", { class: `banner ${deferred ? "warn" : "info"}`, attn: deferred ? `task:${sess.task}` : null, "data-session": sess.state },
      h("div", { class: "grow" }, h("b", null, sess.title), h("div", { class: "small dim" }, sess.text)),
      deferred && sess.button ? h("button", { class: "btn sm primary", tip: sess.button_tip, onclick: busy(() => startSession(sess.task)) }, sess.button) : null,
      instead));
  };
  drawHandoff(qs);
  const linkBox = h("div", { class: "bl-banner", hidden: true });
  box.appendChild(linkBox);
  const blMod = import("./browserlink.js");
  const drawLink = l => { link = l || {}; return blMod.then(m => m.offerBanner(linkBox, link)).catch(() => {  }); };
  drawLink(st.link);
  const backendLine = h("p", { class: "small muted bb-status", role: "status", hidden: true });
  box.appendChild(backendLine);
  const bbMod = import("./browserbackend.js");
  const privacy = h("span", { class: "bb-privacy" });
  const profileLine = h("p", { class: "small muted bb-noprofile", role: "note", hidden: true });
  box.appendChild(profileLine);
  const drawBackend = bk => {
    privacy.textContent = (bk && bk.note) ? ` ${bk.note}` : "";
    const noProfile = !!(bk && bk.profile === false && bk.no_profile_short);
    profileLine.hidden = !noProfile;
    profileLine.textContent = noProfile ? bk.no_profile_short : "";
    if (noProfile && bk.no_profile) profileLine.title = bk.no_profile; else profileLine.removeAttribute("title");
    return bbMod.then(m => m.statusLine(backendLine, bk)).catch(() => {  });
  };
  drawBackend(st.backend);
  if (V.live) V.live.alive = false;
  const L = V.live = { bid: b.id, seq: 0, alive: true, who: st.control.who, w: 0, h: 0, ctl: null };
  let lg = null;
  const onVis = () => { if (document.hidden && L.ctl) L.ctl.abort(); };
  document.addEventListener("visibilitychange", onVis);
  onLeave(() => { L.alive = false; if (L.ctl) L.ctl.abort(); clearTimeout(tabsT); document.removeEventListener("visibilitychange", onVis); });
  let chain = Promise.resolve();
  const send = (type, extra = {}) => (chain = chain.then(async () => {
    opened = true;
    try {
      const r = await api(`businesses/${b.id}/browser/input`, { body: { type, ...extra } });
      setWho(r.control.who);
      if (["open", "nav", "tab", "tab_new", "close_tab", "mouse", "key"].includes(type)) loadTabsSoon();
      return r.result;
    } catch (e) {
      failed(e);
      const pf = type === "open" && e && e.status === 409 && /^portfolio:(\d+)$/.exec(extra.url || "");
      if (pf && L.alive) location.hash = `#/b/${b.id}/portfolios?p=${pf[1]}`;
    }
  }));
  const badge = h("span", { class: "badge plain" });
  const ctlBtn = h("button", { class: "btn sm", tip: "Drive the browser yourself — the robot's page-changing commands wait until you give it back" }, "Take control");
  const setWho = who => {
    L.who = who || "robot";
    badge.textContent = L.who === "human" ? "You are driving" : "Robot drives";
    badge.className = "badge " + (L.who === "human" ? "PROMOTED" : "plain");
    setText(ctlBtn, L.who === "human" ? "Give back to the robot" : "Take control");
    setTip(ctlBtn, L.who === "human" ? "Hand the browser back — the robot continues, and its open hand-off question is answered" : "Drive the browser yourself — the robot's page-changing commands wait until you give it back");
    stage.classList.toggle("human", L.who === "human");
    if (lg) lg.driving(L.who);
    paintRec();
  };
  ctlBtn.onclick = busy(async () => {
    flush(); await chain;
    if (L.who !== "human") opened = true;
    const c = await api(`businesses/${b.id}/browser/control`, { body: { who: L.who === "human" ? "robot" : "human" } });
    setWho(c.who); if (c.who === "human") stage.focus({ preventScroll: true }); else V.browserRefresh && V.browserRefresh();
  });

  const url = h("input", { type: "text", placeholder: "Type a URL and press Enter", spellcheck: false, autocomplete: "off", style: { flex: "1 1 260px", minWidth: "0" } });
  url.addEventListener("keydown", e => { if (e.key === "Enter" && url.value.trim()) { send("open", { url: url.value.trim() }); stage.focus({ preventScroll: true }); } });
  const tabsSel = h("select", { style: { width: "auto", maxWidth: "240px" }, tip: "Switch to another open tab of this browser", onchange: () => send("tab", { i: +tabsSel.value }) });
  const loadTabs = async () => {
    if (held()) { tabsSel.style.display = "none"; return; }
    try {
      const t = await api(`businesses/${b.id}/browser/tabs`);
      tabsSel.replaceChildren(...t.tabs.map(x => h("option", { value: x.i, selected: x.active || null }, `${x.i + 1}. ${(x.title || x.url || "blank").slice(0, 48)}`)));
      tabsSel.style.display = t.tabs.length > 1 ? "" : "none";
    } catch { tabsSel.style.display = "none"; }
  };
  let tabsT = null;
  const loadTabsSoon = () => { clearTimeout(tabsT); tabsT = setTimeout(loadTabs, 700); };
  const title = h("span", { class: "small muted statusline", style: { maxWidth: "50ch" } });
  const vpSel = h("select", { style: { width: "auto" }, tip: "Page size: a desktop window or a phone screen", onchange: () => send("viewport", { preset: vpSel.value }) },
    h("option", { value: "desktop" }, "Desktop"), h("option", { value: "phone" }, "Phone"));
  const img = h("img", { alt: "", draggable: false, style: { visibility: "hidden" } });
  const hint = browserHint("", "");
  const hintTitle = hint.querySelector(".livehint-title"), hintDetail = hint.querySelector(".livehint-detail"), spinner = hint.querySelector(".live-spinner");
  const stage = h("div", { class: "livestage", tabindex: 0, role: "application", "aria-busy": "true", "aria-label": "Live browser — keys go to the page; Shift+Escape leaves this view",
    title: "Click to interact. While this view is focused, your keystrokes go to the page. Shift+Escape leaves it." }, img);
  const loginSlot = h("span", { hidden: true });
  const showHint = (message, detail, pending = true) => {
    hint.style.display = "";
    hintTitle.textContent = message;
    hintDetail.textContent = detail || "";
    spinner.hidden = !pending;
    stage.setAttribute("aria-busy", String(pending));
    img.style.visibility = "hidden";
  };
  const blankPage = () => !L.url || /^about:blank(?:[#?]|$)/i.test(L.url);
  const showWaiting = () => {
    if (held() || (sess && sess.state === "ready" && sess.held)) {
      showHint(sess.stage || sess.title, sess.text, false);
    } else if (L.url !== undefined && blankPage()) {
      showHint(L.who === "human" ? "Open a page to get started" : (sess && sess.title) || "Waiting for a page…",
        (sess && sess.text) || "The browser is connected. The robot can open a page, or you can enter an address above.", L.who !== "human");
    } else {
      showHint((sess && sess.state === "ready" && sess.title) || (st.backend && st.backend.starting) || "Connecting to the browser…",
        "The live view will appear here as soon as the page is ready.");
    }
  };
  showWaiting();
  const pos = e => { const r = img.getBoundingClientRect(); return { fx: Math.min(Math.max((e.clientX - r.left) / r.width, 0), 1), fy: Math.min(Math.max((e.clientY - r.top) / r.height, 0), 1) }; };
  img.addEventListener("click", e => {
    if (Date.now() < suppressClickUntil) return;
    stage.focus({ preventScroll: true }); flush();
    send("mouse", { ...pos(e), action: (e.detail || 1) >= 2 ? "dbl2" : "click" });
  });
  img.addEventListener("contextmenu", e => { e.preventDefault(); flush(); send("mouse", { ...pos(e), action: "click", button: "right" }); });
  let wheel = { dy: 0, dx: 0, t: null, at: null };
  stage.addEventListener("wheel", e => {
    if (L.who !== "human") return;
    e.preventDefault(); flush();
    wheel.dy += e.deltaY; wheel.dx += e.deltaX; wheel.at = pos(e);
    if (!wheel.t) wheel.t = setTimeout(() => { const w = wheel; wheel = { dy: 0, dx: 0, t: null, at: null }; send("wheel", { dy: Math.round(w.dy), dx: Math.round(w.dx), ...w.at }); }, 140);
  }, { passive: false });
  let buf = "", bufT = null;
  const flush = () => { clearTimeout(bufT); bufT = null; if (buf) { const t = buf; buf = ""; send("keys", { text: t }); } };
  stage.addEventListener("keydown", e => {
    if (e.isComposing) return;
    if (e.key === "Escape" && e.shiftKey) { flush(); stage.blur(); return; }
    const altGr = e.getModifierState && e.getModifierState("AltGraph");
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "v") { flush(); return; }
    if (e.key.length === 1 && (!(e.ctrlKey || e.metaKey) || altGr)) { e.preventDefault(); buf += e.key; clearTimeout(bufT); bufT = setTimeout(flush, 150); return; }
    const mods = [e.ctrlKey || e.metaKey ? "Control" : null, e.altKey ? "Alt" : null].filter(Boolean);
    if (SPECIAL_KEYS.has(e.key) || (mods.length && /^[a-zA-Z0-9]$/.test(e.key))) {
      e.preventDefault(); flush();
      if (e.shiftKey) mods.push("Shift");
      send("key", { key: [...mods, e.key.length === 1 ? e.key.toLowerCase() : e.key].join("+") });
    }
  });
  let touch = null, suppressClickUntil = 0;
  img.addEventListener("pointerdown", e => { if (e.pointerType === "touch" && L.who === "human") touch = { x: e.clientX, y: e.clientY, lx: e.clientX, ly: e.clientY, moved: false }; });
  img.addEventListener("pointermove", e => {
    if (!touch || e.pointerType !== "touch") return;
    const r = img.getBoundingClientRect(), k = (L.w || 1280) / r.width;
    if (Math.hypot(e.clientX - touch.x, e.clientY - touch.y) > 8) touch.moved = true;
    if (!touch.moved) return;
    wheel.dy += (touch.ly - e.clientY) * k; wheel.dx += (touch.lx - e.clientX) * k; wheel.at = pos(e);
    touch.lx = e.clientX; touch.ly = e.clientY;
    if (!wheel.t) wheel.t = setTimeout(() => { const w = wheel; wheel = { dy: 0, dx: 0, t: null, at: null }; send("wheel", { dy: Math.round(w.dy), dx: Math.round(w.dx), ...w.at }); }, 120);
  });
  img.addEventListener("pointerup", e => { if (touch && touch.moved) suppressClickUntil = Date.now() + 400; touch = null; });
  stage.addEventListener("paste", e => { const t = (e.clipboardData || window.clipboardData).getData("text"); if (t) { e.preventDefault(); flush(); send("keys", { text: t }); } });
  const typeBox = h("input", { type: "text", placeholder: "Text for the focused field — sent as keystrokes, never stored", autocomplete: "off", spellcheck: false, style: { flex: "1 1 220px", minWidth: "0" } });
  const sendType = async enter => { if (typeBox.value) await send("keys", { text: typeBox.value }); typeBox.value = ""; if (enter) await send("key", { key: "Enter" }); };
  typeBox.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); sendType(true); } });

  const viewport = h("div", { class: "liveviewport" }, stage, hint);
  box.appendChild(h("div", { class: "livebrowser" },
    h("div", { class: "livebar" },
      h("button", { class: "btn sm ghost", "aria-label": "Back", tip: "Back: the previous page in this tab", onclick: () => send("nav", { op: "back" }) }, "←"),
      h("button", { class: "btn sm ghost", "aria-label": "Forward", tip: "Forward: the next page in this tab", onclick: () => send("nav", { op: "forward" }) }, "→"),
      h("button", { class: "btn sm ghost", "aria-label": "Reload", tip: "Reload this page", onclick: () => send("nav", { op: "reload" }) }, "⟳"),
      url, tabsSel,
      h("button", { class: "btn sm ghost", "aria-label": "New tab", tip: "Open a new browser tab", onclick: () => send("tab_new", {}) }, "+"),
      h("button", { class: "btn sm ghost", "aria-label": "Close this tab", tip: "Close this browser tab", onclick: () => send("close_tab", {}) }, "×"),
      loginSlot, vpSel, recBtn("bar"), badge, ctlBtn),
    viewport,
    h("div", { class: "livebar" }, typeBox,
      h("button", { class: "btn sm", tip: "Type the text into the page's focused field (sent as keystrokes, never stored)", onclick: () => sendType(false) }, "Type"),
      h("button", { class: "btn sm", tip: "Type the text, then press Enter on the page", onclick: () => sendType(true) }, "Type + Enter"),
      h("button", { class: "btn sm ghost", tip: "Press Tab on the page (next field)", onclick: () => send("key", { key: "Tab" }) }, "Tab"),
      h("button", { class: "btn sm ghost", tip: "Press Escape on the page", onclick: () => send("key", { key: "Escape" }) }, "Esc"),
      h("button", { class: "btn sm ghost", tip: "Scroll the page up one screen", onclick: () => send("key", { key: "PageUp" }) }, "PgUp"),
      h("button", { class: "btn sm ghost", tip: "Scroll the page down one screen", onclick: () => send("key", { key: "PageDown" }) }, "PgDn"),
      title)));
  const recNotice = h("span", { "data-rec": "notice" }, (recSt && recSt.words && recSt.words.rec_notice) || "Whatever you type goes straight to the page and is not logged.");
  box.appendChild(h("p", { class: "tiny muted" }, "Logins, 2FA, CAPTCHAs and payments are yours to do here — the robot hands such steps over with a question. ", recNotice, " While you drive the robot cannot see the page. Submit any form you filled before giving the browser back (the robot can read fields left on the page). Control returns to the robot when you give it back or after ", Math.round(st.human_idle_release_s / 60), " idle minutes.", privacy));
  setWho(st.control.who);
  loadTabs();
  import("./loginbubble.js").then(m => {
    if (!L.alive || !V || V.live !== L) return;
    lg = m.loginCard(b.id, viewport);
    loginSlot.replaceWith(lg.button);
    onLeave(() => { if (lg) lg.destroy(); lg = null; });
    lg.driving(L.who);
    lg.update(L.url !== undefined ? L.url : ((st.frame && st.frame.url) || ""));
  }).catch(() => {  });
  const sessionTask = V.params && V.params.get("session");
  if (sessionTask) {
    V.params.delete("session");
    history.replaceState(null, "", `#/b/${b.id}/browser`);
    startSession(+sessionTask || null).catch(failed);
  }
  const openUrl = V.params && V.params.get("open");
  if (openUrl) {
    const task = V.params.get("task");
    V.params.delete("open"); V.params.delete("task");
    history.replaceState(null, "", `#/b/${b.id}/browser`);
    url.value = openUrl;
    send("open", { url: openUrl, ...(task ? { task } : {}) });
  }

  const gallery = h("div");
  box.appendChild(h("h3", { style: { marginTop: "18px" } }, "Robot screenshots"));
  box.appendChild(gallery);
  const drawShots = async () => {
    let shots;
    try { shots = await api(`businesses/${b.id}/screenshots`); } catch { return; }
    if (!shots.length) { gallery.replaceChildren(h("div", { class: "empty" }, "No screenshots yet.")); return; }
    gallery.replaceChildren(h("div", { class: "shots" }, shots.map(s => {
      const im = h("img", { src: `api/screenshots/${s.id}`, alt: s.title || "screenshot", loading: "lazy", title: "Open the screenshot full size" });
      im.onclick = () => modal(h("div", null, h("p", { class: "small" }, safeUrl(s.url) ? h("a", { href: safeUrl(s.url), target: "_blank", rel: "noopener noreferrer" }, s.url) : s.url || ""), h("img", { src: im.src, style: { width: "100%" } })), { wide: true });
      return h("figure", null, im, h("figcaption", null, `${ago(s.ts)} · ${s.title || s.url}`));
    })));
  };
  drawShots();
  V.browserRefresh = async () => {
    drawShots();
    try { const s2 = await api(`businesses/${b.id}/browser/state`); if (s2.recording) recSt = s2.recording; setWho(s2.control.who); drawBackend(s2.backend); drawLink(s2.link); setSess(s2.session); drawGate(s2.google_gate); words = s2.words || words; if (held() || blankPage()) showWaiting(); } catch { }
    try { drawHandoff(await api(`businesses/${b.id}/tasks?list=question`)); } catch { }
    if (lg) lg.refresh();
  };

  (async () => {
    let shown = null, wasHeld = false;
    for (let i = 0; i < 100 && L.alive && !img.isConnected; i++) await sleep(50);
    while (L.alive) {
      if (!img.isConnected || !V || V.live !== L) { L.alive = false; break; }
      if (document.hidden) { await sleep(1000); continue; }
      if (held()) { wasHeld = true; showWaiting(); await sleep(700); continue; }
      if (wasHeld) {
        wasHeld = false;
        showWaiting();
      }
      try {
        L.ctl = new AbortController();
        const r = await fetch(`api/businesses/${b.id}/browser/frame?after=${L.seq}`, { cache: "no-store", signal: L.ctl.signal });
        if (!L.alive || !V || V.live !== L || !img.isConnected) break;
        if (held()) { await r.arrayBuffer(); continue; }
        if (r.status === 200) {
          const seq = +r.headers.get("X-Frame-Seq");
          if (r.headers.get("X-Control")) setWho(r.headers.get("X-Control"));
          if (seq !== L.seq) {
            const u = URL.createObjectURL(await r.blob());
            try {
              img.src = u;
              await img.decode();
            } catch (e) {
              if (shown) { img.src = shown; await img.decode().catch(() => {}); }
              URL.revokeObjectURL(u);
              throw e;
            }
            if (!L.alive || !V || V.live !== L || !img.isConnected) { URL.revokeObjectURL(u); break; }
            if (shown) URL.revokeObjectURL(shown); shown = u; L.seq = seq;
            const fw = +r.headers.get("X-Frame-W") || 1280, fh = +r.headers.get("X-Frame-H") || 900;
            if (fw !== L.w || fh !== L.h) {
              L.w = fw; L.h = fh;
              img.style.aspectRatio = `${fw} / ${fh}`;
              img.style.maxWidth = `min(100%, calc((100vh - 54px - var(--console-h, 300px) - 100px) * ${(fw / fh).toFixed(4)}))`;
              vpSel.value = fw < 600 ? "phone" : "desktop";
            }
            const fu = decodeURIComponent(r.headers.get("X-Frame-Url") || "");
            if (fu !== L.url) { L.url = fu; loadTabsSoon(); if (lg) lg.update(fu); }
            if (document.activeElement !== url) url.value = fu === "about:blank" ? "" : fu;
            title.textContent = decodeURIComponent(r.headers.get("X-Frame-Title") || "");
          } else { await r.arrayBuffer(); }
          if (held() || blankPage()) showWaiting();
          else { hint.style.display = "none"; img.style.visibility = ""; stage.setAttribute("aria-busy", "false"); }
        } else if (r.status === 204) { await sleep(600); }
        else {
          let t = await r.text();
          try { const d = JSON.parse(t).detail; if (typeof d === "string") t = d; } catch {  }
          if (r.status === 403 && t) { showHint(t, "", false); await sleep(4000); continue; }
          showHint("Waiting for the browser — retrying…", `Browser unavailable (${r.status}): ${t.slice(0, 200)}`); await sleep(4000);
        }
      } catch (e) {
        if (e.name !== "AbortError" && L.alive && V && V.live === L) {
          showHint("Reconnecting to the browser…", "The live view was interrupted. Retrying automatically…");
          await sleep(2000);
        }
      }
    }
    if (shown) URL.revokeObjectURL(shown);
  })();
}

function resourcesCard(b) {
  const card = h("div", { class: "card rescard", "aria-busy": "true" });
  api(`businesses/${b.id}/resources`).then(r => { card.removeAttribute("aria-busy"); paintResources(card, b, r); })
    .catch(e => card.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e))));
  return card;
}

function paintResources(card, b, r) {
  const row = x => h("tr", null, h("td", { class: "small", tip: x.tip || null }, x.label), h("td", { class: "num small" }, x.value));
  const a = r.archive || {};
  const d = r.disk || {}, m = r.memory || {}, c = r.cost || {};
  const inFolder = (d.rows || []).filter(x => x.where === "folder"), app = (d.rows || []).filter(x => x.where !== "folder");
  const sub = text => h("tr", null, h("td", { class: "tiny muted", colspan: 2 }, text));
  card.replaceChildren(...[
    h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, r.title),
      h("button", { class: "btn sm" + (a.archived ? " primary" : ""), disabled: a.refusal ? true : null, tip: a.tip,
        onclick: busy(async () => { if (await archiveFlow(b.id)) await refreshPage(); }) }, a.label)),
    h("p", { class: "small dim" }, r.note),
    a.refusal ? h("p", { class: "small gold" }, a.refusal) : null,
    h("div", { class: "grid g3" },
      h("div", null, h("h4", null, `${d.heading}: ${d.label}`), h("div", { class: "tiny muted" }, d.measured),
        h("table", { class: "t" }, inFolder.length ? sub(d.folder_heading) : null, inFolder.map(row),
          app.length ? sub(d.app_heading) : null, app.map(row))),
      h("div", null, h("h4", null, m.heading), h("table", { class: "t" }, (m.rows || []).map(row))),
      h("div", null, h("h4", null, c.heading), h("table", { class: "t" }, (c.rows || []).map(row))))].filter(Boolean));
}

async function setAutopilot(on) {
  if (on) {
    if (!(await autopilotDialog(V.bid))) return;
    if (await reloadB()) { renderHead(); renderTab(); }
    return;
  }
  try { await api(`businesses/${V.bid}`, { method: "PATCH", body: { autopilot: false } }); toast("Autopilot off", "success"); if (await reloadB()) { renderHead(); renderTab(); } } catch (e) { failed(e); }
}

function autopayLine(box, b) {
  const line = h("div", { class: "small dim apo-settings", style: { marginTop: ".5rem" } });
  box.appendChild(line);
  const nav = V;
  api(`businesses/${b.id}/autopay`).then(v => {
    if (!v || !v.line || V !== nav) return;
    const dlg = v.dialog ? h("button", { class: "btn sm", style: { marginLeft: ".5rem" }, tip: v.dialog.tip, onclick: busy(async () => {
      if (await autopilotDialog(b.id) && await reloadB()) renderTab();
    }) }, v.dialog.label) : null;
    const stop = v.button && v.button.consent === false ? h("button", { class: "btn sm ghost", style: { marginLeft: ".5rem" }, tip: v.button.tip, onclick: busy(async () => {
      const r = await api(`businesses/${b.id}/autopay`, { body: { consent: false } });
      toast(r.said || "", "success");
      if (await reloadB()) renderTab();
    }) }, v.button.label) : null;
    line.replaceChildren(...[h("span", null, v.line), dlg, stop].filter(Boolean));
  }).catch(() => {});
}

async function cloneBiz(steer = "") {
  const res = await confirmAction({ title: "Clone this business?", text: "A new business on the same market starts with a copy of the data, research, collectors and memory — another attempt, its own robot.", okText: "Clone & start", okTip: "Create the copy and start its robot" });
  if (!res) return;
  try {
    const nb = await api(`businesses/${V.bid}/clone`, { body: { steer: res.steer || steer } });
    openCreatedBusiness(nb.id);
  } catch (e) { failed(e); }
}

async function deleteBiz() {
  const note = V.b.license_note && V.b.license_note.text ? `\n\n${V.b.license_note.text}` : "";
  const res = await confirmAction({ title: `Delete “${V.b.name}”?`, text: "Every robot stops, the business disappears from your list and its folder is moved to the app's trash. To start from scratch, claim the market again." + note, okText: "Delete", okTip: "Stop every robot and remove this business", danger: true, steer: false });
  if (!res) return;
  const v = V;
  let r;
  try { r = await api(`businesses/${v.bid}`, { method: "DELETE" }); } catch (e) { failed(e); return; }
  if (r && r.license && r.license.text) toast(r.license.text, "info", 10000);
  v.left = true;
  location.hash = "#/";
  refreshBusinesses().catch(() => {});
}

const MM_WAIT_MS = 2500;
async function tSettings(box, b) {
  const global = await api("settings");
  if (!V || V.bid !== b.id || V.tab !== "settings") return;
  box.appendChild(h("div", { class: "card" }, h("h3", null, "P34"),
    h("p", { class: "small dim" }, "Choose the model and API mode for this market. Use the global setting to follow future changes in global Settings. Changes apply to new fits."),
    p34Settings(b.meta, global, patch => api(`businesses/${b.id}`, { method: "PATCH", body: patch }), { inherit: true })));
  const nm = h("input", { type: "text", value: b.name, maxlength: 80, "aria-label": "Business name" });
  const saveName = async () => {
    const v = nm.value.trim();
    if (v === b.name) { toast("The name is unchanged"); return; }
    if (await rename(v)) { renderHead(); renderTab(); }
  };
  nm.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); saveName(); } });
  box.appendChild(h("div", { class: "card" }, h("h3", null, "Name"),
    h("div", { class: "row" }, h("div", { class: "grow", style: { maxWidth: "520px" } }, nm),
      h("button", { class: "btn primary", tip: "Save the new name — the sidebar, Home and the robot's instructions use it", onclick: busy(saveName) }, "Save")),
    h("div", { class: "hint" }, "Up to 80 characters, one line. The market stays the same; only how this business is called changes.")));
  const AW = b.autopilot_words || {};
  const enter = h("div", { class: "apo-sw", "data-sw": "enter" }, h("h4", null, AW.enter || ""),
    h("p", { class: "small dim" }, "Off: the robot prepares carts and checklists; you click pay. On: the robot may commit trades through the market's own flow, within limits — you watch it work."),
    sw(AW.enter_state || "", !!b.autopilot, v => setAutopilot(v).then(() => { if (V && V.b && !!V.b.autopilot !== v) renderTab(); }),
      b.autopilot ? "Switch autopilot off: the robot goes back to preparing carts for you to pay (your consent is dropped)" : "Switch autopilot on: shows everything the robot may do, the limit and what it needs — your consent, asked once"));
  const exitSlot = h("div", { class: "apo-sw", "data-sw": "exit" });
  const apCard = h("div", { class: "card apo-card" }, h("h3", null, "Autopilot"), enter, exitSlot);
  box.appendChild(apCard);
  autopayLine(enter, b);
  if (V.params && V.params.get("autopilot")) {
    V.params.delete("autopilot");
    history.replaceState(null, "", `#/b/${b.id}/settings`);
    autopilotDialog(b.id).then(async ok => { if (ok && await reloadB()) renderTab(); }).catch(failed);
  }
  const navS = V;
  import("./exit.js").then(m => m.exitSwitch(b, () => { if (V === navS) reloadB().then(ok => { if (ok) { renderHead(); renderTab(); } }); }))
    .then(el => { if (el && V === navS) exitSlot.replaceChildren(el); }).catch(() => {});
  const modelSlot = h("div", { class: "rm-slot" });
  box.appendChild(modelSlot);
  import("./robotmodels.js").then(rm => rm.businessCard(b)).then(c => modelSlot.replaceChildren(c)).catch(() => {});
  const browserSlot = h("div", { class: "bb-slot" });
  box.appendChild(browserSlot);
  import("./browserbackend.js").then(m => m.businessCard(b)).then(c => browserSlot.replaceChildren(c)).catch(() => {});
  const vaultSlot = h("div", { class: "bv-slot" });
  box.appendChild(vaultSlot);
  import("./bizvault.js").then(m => m.businessCard(b)).then(c => vaultSlot.replaceChildren(c)).catch(() => {});
  if (b.schedule_source === "schedule") box.appendChild(h("div", { class: "card" }, h("h3", null, "Schedule"), scheduleLine(b)));
  else {
    const cad = h("input", { type: "text", value: b.cadence || "", placeholder: "e.g. 1d" });
    box.appendChild(h("div", { class: "card" }, h("h3", null, "Cadence"),
      h("div", { class: "grid g3" }, h("div", { class: "field" }, h("label", null, "New menu every"), cad, h("div", { class: "hint" }, b.recommended_cadence ? `robot recommends ${b.recommended_cadence}` : "15m, 2h, 1d, weekly…")),
        h("div", { class: "field" }, h("label", null, "Runs while"), h("div", { class: "small dim", style: { paddingTop: ".45rem" } }, (b.archived && b.archive && b.archive.runs_while) || "RUN is on — the switch at the top left of this page")),
        h("div", { class: "field" }, h("label", null, " "), h("button", { class: "btn", tip: "Save the cadence — how often the robot assembles a new menu", onclick: busy(async () => { await api(`businesses/${b.id}`, { method: "PATCH", body: { cadence: cad.value } }); cad._typed = false; toast("Saved", "success"); }) }, "Save cadence")))));
  }
  const mmCards = Promise.all([
    import("./mymarkets.js").then(mm => Promise.all([mm.publishCard(b).catch(() => null), mm.shareCard(b).catch(() => null)]))
      .catch(() => [null, null]),
    import("./sharing.js").then(sh => sh.mergeCard(b)).catch(() => null)]).then(([cards, merge]) => [...cards, merge]);
  const mmNow = await Promise.race([mmCards, new Promise(r => setTimeout(() => r(null), MM_WAIT_MS))]);
  if (mmNow) mmNow.forEach(c => { if (c) box.appendChild(c); });
  else {
    const slots = [h("div", { class: "mm-slot" }), h("div", { class: "mm-slot" }), h("div", { class: "mm-slot" })];
    slots.forEach(s => box.appendChild(s));
    mmCards.then(cs => cs.forEach((c, i) => { if (c) slots[i].replaceChildren(c); else slots[i].remove(); }));
  }
  box.appendChild(resourcesCard(b));
  const rs = steerBox("Which direction? e.g. 'use eBay sold listings instead of auction archives'", "rework");
  const ss = steerBox(undefined, "simplify");
  box.appendChild(h("div", { class: "card" }, h("h3", null, "Rework, simplify, clone, delete"),
    h("div", { class: "grid g2" },
      h("div", { class: "actbtn" }, h("div", { class: "row spread" }, h("b", null, "Rework"), h("button", { class: "btn sm", tip: "Restart from Discover in a new direction — valid data is kept, the rest archived", onclick: busy(async () => { if (await doAction("rework", rs.value())) rs.clear(); }) }, "Rework")), h("div", { class: "desc" }, "Restart from discovery with a new direction; valid data is kept, the rest archived."), rs.el),
      h("div", { class: "actbtn" }, h("div", { class: "row spread" }, h("b", null, "Simplify"), h("button", { class: "btn sm", tip: "Cut down to the smallest thing that can trade (back to First menu)", onclick: busy(async () => { if (await doAction("simplify", ss.value())) ss.clear(); }) }, "Simplify")), h("div", { class: "desc" }, "Cut down to the smallest thing that can trade: one source, fewest features."), ss.el),
      h("div", { class: "actbtn" }, h("div", { class: "row spread" }, h("b", null, "Clone"), h("button", { class: "btn sm", tip: "Start another attempt in parallel from a copy of this business — asks to confirm", onclick: busy(() => cloneBiz()) }, "Clone")), h("div", { class: "desc" }, "Another attempt in parallel, starting from a copy of this one.")),
      h("div", { class: "actbtn" }, h("div", { class: "row spread" }, h("b", null, "Delete"), h("button", { class: "btn sm danger", tip: "Stop every robot and remove this business (folder to the trash) — asks to confirm", onclick: busy(() => deleteBiz()) }, "Delete")), h("div", { class: "desc" }, "Stop everything and remove it. Start from scratch by claiming the market again.")))));
  box.appendChild(h("div", { class: "card" }, h("h3", null, "Where it lives"), h("dl", { class: "kv" }, h("dt", null, "Folder"), h("dd", { class: "mono" }, b.folder), h("dt", null, "Market"), h("dd", null, `${b.market_name} (${b.market_id})`), h("dt", null, "Created"), h("dd", null, when(b.created_at)))));
}
