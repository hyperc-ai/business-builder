import { $, api, h, md, toast, modal, confirmAction, steerBox, levelPips, badges, sw, ago, when,
  num, int, isNum, STATUS_TEXT, debounce, bus, setBilling, billingMode, credits, llmCost, liveAgo, setText, setTip,
  applyTip, ring, orbitLayer, meterBar, popover, closePopover, pctText, spendOf, compact, signedUsd, workBar, bar, syncPhase,
  PAGE, stale, leavePage, busy, guard, safeUrl, attnRise, patchChildren, drafts, restoreDrafts, redrawWhenFree,
  motionPref, setMotionPref, systemReducesMotion, liveUntil, linkQuestions, linkPortfolios, failed, lifecycle } from "./core.js";
import { stepsEditor, newEntryDialog, testPanel } from "./signinsteps.js";
import { phoneForm, askRow, openAsk } from "./phonebox.js";
import { initConsole, onEvent as consoleEvent, onRunsChanged, openRun } from "./console.js";
import { renderBusiness, onBusinessState, DEFAULT_TAB, failWords } from "./business.js";
import { solSetting } from "./senior.js";
import { backToTask } from "./taskact.js";
import { p34Settings } from "./p34-settings.js";
import { initItemInvestigations } from "./item-investigations.js";
import { initAlerts, refreshAlerts } from "./alerts.js";

export const G = { boot: null, businesses: [], listed: false, catalog: null, usage: null, route: "", view: null, shared: null, ideas: null, chat: null };
export const LIVE_FIT = ["grounding", "queued", "processing"];
const TOPUP_URL = "https://api.hyperc.com/app/";
export const bizAttn = b => `biz:${b.id}:${b.attention_kind || b.status || ""}:${b.attention_reason || b.status_reason || ""}`;
export const tasksUrgent = b => {
  const t = b && b.tab_counts && b.tab_counts.tasks;
  if (t && typeof t === "object") return Number(t.urgent) || 0;
  return b && b.open_questions && (["needs_user", "handoff", "browser_session", "instrument"].includes(b.attention_kind) || b.status === "needs_user") ? 1 : 0;
};
export const countedQuestions = b => (b && b.status !== "paused" && Number(b.open_questions)) || 0;
export const pfReady = b => (b && !b.archived && Number((b.metrics || {}).trades_ready)) || 0;
export const pfIds = b => (pfReady(b) && Array.isArray((b.metrics || {}).trades_ready_ids) ? b.metrics.trades_ready_ids : []);
export const pfWords = n => `${n} portfolio${n === 1 ? "" : "s"} ready to place`;

async function pollReady() {
  if (!document.hidden) return;
  let r;
  try { r = await api("portfolios/ready"); } catch { return; }
  const shown = new Set(liveBusinesses().flatMap(pfIds).map(String)), now = ((r && r.ids) || []).map(String);
  if (now.length !== shown.size || now.some(i => !shown.has(i))) refreshBusinesses();
}

function syncBilling() { setBilling(G.boot && G.boot.capabilities.llm_provider === "byok" ? "byok" : "credits"); }

async function boot() {
  G.boot = await api("bootstrap");
  initItemInvestigations();
  syncBilling();
  await initConsole();
  startStream();
  window.addEventListener("hashchange", route);
  await refreshBusinesses();
  refreshUsage();
  setInterval(refreshUsage, 60000);
  setInterval(() => { if (!document.hidden && G.businesses.some(b => b.collecting)) refreshBusinesses(); }, 300000);
  setInterval(pollReady, 60000);
  $("#bell").onclick = busy(showNotifications);
  applyTip($("#bell"), "Notifications: what the robots and the supervisor told you, newest first");
  import("./ops.js").then(m => m.initOps && m.initOps()).catch(e => console.warn("ops bar", e));
  import("./datatotals.js").then(m => m.initDataTotals && m.initDataTotals({ refit: renderNav })).catch(e => console.warn("data total", e));
  import("./support.js").then(m => m.initSupport && m.initSupport()).catch(e => console.warn("support badge", e));
  initAlerts({ guest: () => !!(G.boot && G.boot.viewer && G.boot.viewer.guest) });
  if (!(G.boot.viewer && G.boot.viewer.guest))
    import("./bizchat.js").then(m => m.initChat && m.initChat({ G, refit: renderNav, defaultTab: DEFAULT_TAB })).catch(e => console.warn("chat", e));
  if (G.boot.sharing && (G.boot.sharing.available || G.boot.sharing.sidebar))
    import("./sharing.js").then(m => m.initSharing && m.initSharing({ redrawSidebar: renderSidebar })).catch(e => console.warn("sharing", e));
  if (G.boot.build && G.boot.build.ideas)
    import("./ideas.js").then(m => m.initIdeas && m.initIdeas({ redrawSidebar: renderSidebar })).catch(e => console.warn("ideas", e));
  const first = location.hash.replace(/^#\/?/, "").split("?")[0];
  if (!location.hash || location.hash === "#") history.replaceState(null, "", "#/tasks");
  route();
  const nav = PAGE.nav;
  if (G.boot.build && G.boot.build.drafts && G.boot.capabilities.logged_in && (first === "" || first === "home"))
    import("./build.js").then(b => b.offerPendingDraft(nav)).catch(e => console.warn("pending idea", e));
}

const STREAM = { es: null, lastId: 0, shared: false, leader: false, release: null, queued: null, bc: null,
  tries: 0, timer: 0, soon: 0, down: false, broke: false, pill: null, hiddenAt: 0 };
const BACKOFF_S = [1, 2, 5, 10, 30];
const CHANNEL = "hcb-stream:" + location.pathname;

function streamEvent(ev, relayed) {
  if (!ev || !(ev.id > STREAM.lastId)) return;
  STREAM.lastId = ev.id;
  if (STREAM.leader && !relayed) STREAM.bc.postMessage({ ev });
  consoleEvent(ev);
  if (ev.kind === "state") onState(ev);
}

function setDown(on) {
  clearTimeout(STREAM.soon);
  STREAM.down = on;
  if (STREAM.pill) STREAM.pill.hidden = !on;
  if (STREAM.leader) STREAM.bc.postMessage({ down: on });
}

function openStream() {
  clearTimeout(STREAM.timer);
  if (STREAM.es) return;
  const es = STREAM.es = new EventSource("api/stream" + (STREAM.lastId ? `?after=${STREAM.lastId}` : ""));
  es.onopen = () => {
    STREAM.tries = 0;
    setDown(false);
    if (STREAM.broke) { STREAM.broke = false; resync(); }
  };
  es.onmessage = m => { let ev; try { ev = JSON.parse(m.data); } catch { return; } streamEvent(ev, false); };
  es.onerror = () => {
    STREAM.broke = true;
    if (es.readyState === EventSource.CLOSED) {
      closeStream();
      setDown(true);
      const s = BACKOFF_S[Math.min(STREAM.tries++, BACKOFF_S.length - 1)];
      STREAM.timer = setTimeout(() => { if (STREAM.leader || !STREAM.shared) openStream(); }, s * 1000);
    } else if (!STREAM.down && !STREAM.soon) {
      STREAM.soon = setTimeout(() => { STREAM.soon = 0; if (STREAM.es && STREAM.es.readyState !== EventSource.OPEN) setDown(true); }, 2000);
    }
  };
}

function closeStream() {
  clearTimeout(STREAM.timer);
  if (STREAM.es) { STREAM.es.close(); STREAM.es = null; }
}

function resync() {
  if (STREAM.leader) STREAM.bc.postMessage({ resync: true });
  for (const text of [...SUMMARY_STATES, "support", "resources", "agents", "market", "instrument", "datastream", "attempts", "dashboard"]) onState({ kind: "state", text, business_id: null, synthetic: true });
}

function elect() {
  if (STREAM.leader || STREAM.queued || document.hidden) return;
  const ac = STREAM.queued = new AbortController();
  navigator.locks.request(CHANNEL, { signal: ac.signal }, () => new Promise(release => {
    STREAM.queued = null;
    if (document.hidden) { release(); return; }
    STREAM.leader = true; STREAM.release = release;
    openStream();
  })).catch(() => { if (STREAM.queued === ac) STREAM.queued = null; });
}

function onVisibility() {
  if (document.hidden) {
    STREAM.hiddenAt = Date.now();
    if (STREAM.queued) { STREAM.queued.abort(); STREAM.queued = null; }
    if (STREAM.leader) {
      closeStream();
      STREAM.leader = false;
      const r = STREAM.release; STREAM.release = null;
      if (r) r();
    } else if (!STREAM.shared) closeStream();
    return;
  }
  const away = STREAM.hiddenAt && Date.now() - STREAM.hiddenAt > 10000;
  STREAM.hiddenAt = 0;
  if (STREAM.shared) elect(); else openStream();
  if (away) resync();
}

function startStream() {
  STREAM.pill = h("span", { class: "connpill", hidden: true, role: "status",
    tip: "The live connection to this app dropped — it reconnects by itself; until then pages may show old data" }, "Reconnecting…");
  $(".topright").prepend(STREAM.pill);
  document.addEventListener("visibilitychange", onVisibility);
  if (document.hidden) STREAM.hiddenAt = Date.now();
  STREAM.shared = !!(navigator.locks && typeof BroadcastChannel === "function");
  if (!STREAM.shared) { if (!document.hidden) openStream(); return; }
  const bc = STREAM.bc = new BroadcastChannel(CHANNEL);
  bc.onmessage = ({ data: d }) => {
    if (!d || typeof d !== "object") return;
    if (d.ev) streamEvent(d.ev, true);
    else if ("down" in d) { if (!STREAM.leader && STREAM.pill) { STREAM.down = !!d.down; STREAM.pill.hidden = !d.down; } }
    else if (d.resync) { if (!STREAM.leader) resync(); }
    else if (d.hello && STREAM.leader) bc.postMessage({ down: STREAM.down });
  };
  elect();
  bc.postMessage({ hello: true });
}

const refreshSidebarSoon = debounce(() => refreshBusinesses(), 600);
const SUMMARY_STATES = ["businesses", "business", "runs", "tasks", "usage", "fits", "trades", "checklist", "data",
  "menus", "portfolios", "positions", "schedule", "instrument", "exit", "process", "costs", "risk", "alerts"];
function onState(ev) {
  bus.dispatchEvent(new CustomEvent("state", { detail: ev }));
  if (!ev.business_id && ["tasks", "resources", "browser_link"].includes(ev.text)) refreshBootSoon();
  if (SUMMARY_STATES.includes(ev.text)) refreshSidebarSoon();
  if (ev.text === "runs") onRunsChanged();
  if (ev.text === "usage") refreshUsageSoon();
  if (ev.text === "alerts") refreshAlertsSoon();
  if (G.view && G.view.onState) G.view.onState(ev);
  onBusinessState(ev);
}
const refreshUsageSoon = debounce(() => refreshUsage(), 3000);
const refreshAlertsSoon = debounce(() => refreshAlerts(), 400);

let bizSeq = 0, bizLatest = null;
export function refreshBusinesses() {
  const seq = ++bizSeq;
  const p = api("businesses").then(list => {
    if (seq !== bizSeq) return bizLatest;
    G.businesses = list; G.listed = true;
    renderNav(); renderSidebar();
    if (G.view && G.view.home) G.view.redraw();
    renderMeters();
  });
  bizLatest = p;
  return p;
}

export function openCreatedBusiness(bid) {
  location.hash = `#/b/${encodeURIComponent(bid)}/tasks`;
  refreshBusinesses().catch(() => {});
}

async function refreshUsage() {
  try { G.usage = await api("usage"); } catch { return; }
  renderMeters();
  const bs = G.usage.budget_state || {};
  if (bs.paused && !G._budgetWarned) { G._budgetWarned = true; toast("Token budget exhausted — robots paused; they resume automatically when it is replenished.", "error", 12000); }
  if (!bs.paused) G._budgetWarned = false;
}

const ALLOW_STATE = { ok: "ok", no_grant: "ok", warn: "warn", low: "low", payg: "warn", empty: "empty" };

export function allowanceMeter(a, { cls = "" } = {}) {
  if (!a || !(a.state in ALLOW_STATE) || !a.words) return null;
  const w = a.words;
  return meterBar({ label: w.label, right: w.right, frac: a.state === "no_grant" ? 0 : a.used_pct, sub: w.sub,
    state: ALLOW_STATE[a.state], cls });
}

function allowanceTip(a) {
  return (a && a.words && a.words.tip) || "";
}

function allowanceDetails(a) {
  const w = a.words || {};
  const box = document.querySelector(".tiermeters"), inv = document.querySelector(".invpill");
  const hidden = el => !el || el.offsetParent === null;
  const plan = planSection(G.usage && G.usage.tier, { meters: hidden(box), invites: hidden(inv), robots: hidden(document.querySelector(".meter.robots.plan")) });
  return h("div", { class: "allowpop" },
    h("h4", null, w.title),
    allowanceMeter(a, { cls: "lg" }),
    h("dl", { class: "kv", style: { marginTop: ".7rem" } },
      ...(w.rows || []).flatMap(([dt, dd, note], i) => [h("dt", null, dt),
        h("dd", null, i === (w.rows.length - 1) ? h("b", null, dd) : dd, note ? h("div", { class: "tiny muted" }, note) : null)])),
    h("div", { class: "row", style: { marginTop: ".8rem" } },
      h("a", { class: "btn sm primary", href: TOPUP_URL, target: "_blank", rel: "noopener", tip: w.topup_tip }, w.topup)),
    h("p", { class: "tiny muted", style: { margin: ".7rem 0 0" } }, w.foot),
    plan);
}

export function allowanceBlock(u) {
  const a = (u && u.allowance) || {};
  if (a.state === "free") return h("div", { class: "nowallet" }, h("b", null, "Free key — no wallet. "), "Robots run on your own DeepSeek key. ",
    h("a", { href: G.boot.register_url, target: "_blank", rel: "noopener" }, "Register for a wallet ↗"));
  if (a.state === "local") return h("div", { class: "nowallet" }, h("b", null, "Local testing — no P34 wallet. "), "Robots run on your own DeepSeek key.");
  if (a.state === "unavailable" || !a.words) return h("div", { class: "nowallet" }, h("b", null, "Wallet unavailable. "), h("span", { class: "small muted" }, a.error || ""));
  const w = a.words;
  const el = h("div", { class: "allowblock" }, allowanceMeter(a, { cls: "lg" }),
    h("div", { class: "row small", style: { marginTop: ".35rem", gap: ".4rem .8rem" } },
      h("span", { class: "muted" }, w.short, w.pending ? ` · ${w.pending}` : ""),
      h("a", { href: TOPUP_URL, target: "_blank", rel: "noopener", tip: w.topup_tip }, w.topup)));
  return el;
}

export function robotsMeter(u, { cls = "" } = {}) {
  const r = (u && u.robots_today) || {};
  const st = { ok: "ok", warn: "warn", low: "low", crit: "crit", paused: "paused" }[r.state] || "ok";
  return meterBar({ label: "Robots today", right: r.state === "paused" ? "budget paused" : r.cap > 0 ? pctText(r.used_pct) : "no cap",
    frac: r.cap > 0 ? r.used_pct : 0, sub: spendOf(r.spent || 0, r.cap), state: st, cls,
    live: G.businesses.some(b => b.working) });
}

const PACE_STATE = { ok: "ok", warn: "warn", paced: "paced", used: "crit", lifted: "ok" };
const FITS_STATE = { ok: "ok", low: "warn", empty: "crit" };
const DATA_STATE = { ok: "ok", warn: "warn", full: "crit" };

function paceMeter(r, { cls = "" } = {}) {
  if (!r) return null;
  const el = meterBar({ label: r.label, right: r.right, frac: isNum(r.pct) ? r.pct / 100 : 0, sub: r.sub,
    state: PACE_STATE[r.state] || "ok", cls: `pace ${cls}`.trim() });
  if (isNum(r.line_pct) && r.state !== "lifted")
    el.querySelector(".mtr-bar").append(h("b", { class: "pace-tick", "aria-hidden": "true", style: { left: `${Math.max(0, Math.min(100, r.line_pct))}%` } }));
  return el;
}

function dataMeter(d, { cls = "" } = {}) {
  if (!d) return null;
  return meterBar({ label: d.label, right: d.right, frac: isNum(d.pct) ? d.pct / 100 : 0, sub: d.sub,
    state: DATA_STATE[d.level] || "ok", cls: `data ${cls}`.trim() });
}

function fitsMeter(f, { lg = false } = {}) {
  if (!f) return null;
  return h("div", { class: `mtr fitsm ${FITS_STATE[f.state] || "ok"}${lg ? " lg" : ""}` },
    h("div", { class: "mtr-top" }, h("span", { class: "mtr-l" }, f.label), lg ? null : h("span", { class: "mtr-r" }, f.short)),
    lg ? h("div", { class: "fit-sum" }, f.sub || f.right) : null);
}

function invitesButton(p, { cls = "" } = {}) {
  if (!p || (G.boot && G.boot.viewer && G.boot.viewer.guest)) return null;
  const open = guard(async () => { const m = await import("./invites.js"); closePopover(); return m.openInvites({ onChange: refreshUsage }); });
  return h("button", { class: `btn sm invbtn ${p.state === "none" ? "none" : ""} ${cls}`.trim(), type: "button", tip: p.tip, "aria-label": p.label, onclick: open },
    h("span", { class: "invicon", "aria-hidden": "true", html: '<svg viewBox="0 0 24 24" width="15" height="15"><path d="M15 19v-1.5a3.5 3.5 0 0 0-3.5-3.5h-5A3.5 3.5 0 0 0 3 17.5V19M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM19 8v6M22 11h-6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>' }),
    h("span", { class: "invlabel" }, p.label), h("span", { class: "invnum", "aria-hidden": "true" }, String(p.left)));
}

function planSection(t, { meters = true, invites = true, robots = true } = {}) {
  if (!t) return null;
  const parts = [robots ? paceMeter(t.robots, { cls: "lg" }) : null, meters ? fitsMeter(t.fits, { lg: true }) : null,
    meters ? dataMeter(t.data, { cls: "lg" }) : null].filter(Boolean);
  const inv = invites ? invitesButton(t.invites) : null;
  if (!parts.length && !inv) return null;
  return h("div", { class: "planpop" }, h("h4", null, t.heading), ...parts, inv ? h("div", { class: "row" }, inv) : null);
}

function renderTierBar(t) {
  const right = $(".topright"), m = $("#meters");
  if (!right || !m) return;
  right.querySelectorAll(".tiermeters, .invpill").forEach(e => e.remove());
  const sig = JSON.stringify([t && t.data && t.data.right, t && t.fits && t.fits.short, t && t.invites && t.invites.label]);
  const rows = [t && t.data ? h("div", { class: "meter data", tip: t.data.tip }, dataMeter(t.data)) : null,
    t && t.fits ? h("div", { class: "meter fits", tip: t.fits.tip }, fitsMeter(t.fits)) : null].filter(Boolean);
  let box = null;
  if (rows.length) {
    box = h("div", { class: "tiermeters" }, ...rows);
    m.after(clickable(box, () => {
      if (document.querySelector(".popover.planpop-pop")) closePopover();
      else popover(box, planSection(t, { robots: false, invites: false }), { cls: "planpop-pop" });
    }));
  }
  const pill = t && t.invites ? invitesButton(t.invites, { cls: "invpill" }) : null;
  if (pill) (box || m).after(pill);
  if (sig !== G._tierSig) { G._tierSig = sig; renderNav(); }
}

export function clickable(el, onclick) {
  el.setAttribute("role", "button");
  el.tabIndex = 0;
  el.addEventListener("click", onclick);
  el.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onclick(e); } });
  return el;
}

function renderMeters() {
  const u = G.usage; const m = $("#meters");
  if (!m) return;
  m.innerHTML = "";
  if (!u) { renderTierBar(null); return; }
  const a = u.allowance || {};
  if (a.state === "free") {
    m.append(h("span", { class: "meter pill", tip: "This free P34 key has no account, so it has no wallet: robots run on your own DeepSeek key and P34 fits are limited. Register to get a wallet with a monthly token allowance." }, "Free key — no wallet"),
      h("a", { class: "btn sm primary", href: G.boot.register_url, target: "_blank", rel: "noopener", tip: "Register on hyperc.com (new tab): your key becomes an account with a wallet and a monthly token allowance" }, "Register ↗"));
  } else if (a.state === "local") {
    m.append(h("span", { class: "meter pill", tip: "Local testing: no P34 key, so no wallet. Robots run on your own DeepSeek key (dollars); fits are scored by the local naive model." }, "Local testing — no P34 wallet"));
  } else if (a.state === "unavailable") {
    m.append(clickable(h("div", { class: "meter allowance", tip: `P34 did not report your wallet (${a.error || "no answer"}). Click to open Settings.` },
      ring(0, { size: 26, stroke: 3, cls: "allow idle" }), meterBar({ label: "Allowance", right: "—", sub: "wallet unavailable", state: "idle" })), () => { location.hash = "#/settings"; }));
  } else if (a.state) {
    const el = h("div", { class: "meter allowance", tip: allowanceTip(a) },
      ring(a.used_pct, { size: 26, stroke: 3, cls: "allow " + (ALLOW_STATE[a.state] || "ok") }), allowanceMeter(a));
    m.append(clickable(el, () => { if (document.querySelector(".popover.allow")) closePopover(); else popover(el, allowanceDetails(a), { cls: "allow" }); }));
  }
  const r = u.robots_today || {}, t = u.tier || {};
  const pace = t.robots && t.robots.state !== "lifted" ? t.robots : null;
  if (pace) m.append(clickable(h("div", { class: "meter robots plan", tip: pace.tip }, paceMeter(pace)), () => { location.hash = "#/settings"; }));
  else m.append(clickable(h("div", { class: "meter robots", tip: `Robot spend today across all businesses (rolling 24 h): ${spendOf(r.spent || 0, r.cap)}${r.cap > 0 ? " — the install's daily cap" : " (no daily cap)"}. Robots stop for the day at the cap. Click to change it in Settings.` },
    robotsMeter(u)), () => { location.hash = "#/settings"; }));
  renderTierBar(t);
}

function renderNav() {
  const glob = (G.boot && G.boot.open_global_questions) || 0;
  const alarm = (G.boot && G.boot.alarm_global_questions) || 0;
  const globBlocking = G.boot && typeof G.boot.blocking_global_questions === "number" ? G.boot.blocking_global_questions : glob;
  const live = liveBusinesses();
  const open = live.reduce((a, b) => a + countedQuestions(b), 0) + glob;
  const blocked = globBlocking > 0 || live.some(b => countedQuestions(b) > 0 && tasksUrgent(b) > 0);
  const pf = live.reduce((a, b) => a + pfReady(b), 0), ids = live.flatMap(pfIds);
  const storeUrl = G.boot && G.boot.store_url;
  const bl = G.boot && G.boot.browser_link;
  const blItem = bl && bl.label && safeUrl(bl.href, { hash: true }) ? [[bl.href, bl.label, 0, "browserlink", false, true, { tip: bl.tip, dot: ["online", "offline"].includes(bl.state) ? bl.state : "" }]] : [];
  const exitN = b => (b && !b.archived && Number((b.exit || {}).waiting)) || 0;
  const posEx = live.reduce((a, b) => a + exitN(b), 0), posN = pf + posEx;
  const posAttn = posN ? attnRise("nav:positions", posN) + "|pos:" + ids.join(",") + "|" + live.filter(b => exitN(b) > 0).map(b => `${b.id}:${exitN(b)}`).join(",") : null;
  const posTip = posN ? [pf ? pfWords(pf) : "", posEx ? `${posEx} position action${posEx === 1 ? "" : "s"} waiting for you` : ""].filter(Boolean).join(" · ") + " — open Positions" : "";
  const items = [...(storeUrl ? [[storeUrl, "Market Store", 0, "store", true]] : []), ["#/tasks", "Tasks", open + pf], ["#/positions", "Positions", posN],
    ["#/vault", "Passwords & Keys", 0, "vault", false, true], ...blItem, ["#/mymarkets", "Create & Earn", 0, "mymarkets", false, true],
    ["#/settings", "Settings", 0, "settings", false, true], ["#/support", "Support", 0, "support", false, true]];
  const attn = pf ? attnRise("nav:tasks", open + pf) + "|pf:" + ids.join(",")
    : blocked ? attnRise("nav:tasks", open) + live.filter(b => tasksUrgent(b) > 0).map(bizAttn).join("|") : null;
  const qWords = n => `${n} open question${n > 1 ? "s" : ""}`;
  const blockTip = (G.boot && G.boot.nav_tasks_tip) || "";
  const countTip = [alarm ? (G.boot && G.boot.alarm_tip) || "" : "", pf ? [pfWords(pf) + " — it expires unplaced with its menu", blocked ? blockTip : "", open ? qWords(open) : ""].filter(Boolean).join(" · ")
    : blocked ? blockTip : qWords(open)].filter(Boolean).join(" · ");
  const nav = $("#mainnav"); nav.innerHTML = "";
  if (G.listed) nav.dataset.listed = "1";
  const ON = { tasks: ["tasks"], settings: ["settings", "agents"], mymarkets: ["mymarkets", "royalties", "services"] };
  const sep = which => h("span", { class: "navsep", "data-sep": which, "aria-hidden": "true" });
  for (const [href, label, count, id, ext, minor, more] of items) {
    const key = id || href.slice(2);
    const on = (ON[key] || [key]).some(k => G.route === k || G.route.startsWith(k + "?") || G.route.startsWith(k + "/"));
    if (minor && !nav.querySelector('.navsep[data-sep="minor"]')) nav.appendChild(sep("minor"));
    const dot = more && more.dot ? h("span", { class: `bl-navdot ${more.dot}`, "data-dot": more.dot, "aria-hidden": "true",
      style: { display: "inline-block", width: "7px", height: "7px", borderRadius: "50%", marginLeft: ".35rem", verticalAlign: "middle",
        background: more.dot === "online" ? "var(--green)" : "var(--ink3)" } }) : null;
    nav.appendChild(h("a", { href, class: (on ? "on" : "") + (minor ? " minor" : ""), "data-nav": key, tip: (more && more.tip) || null, target: ext ? "_blank" : null, rel: ext ? "noopener noreferrer" : null }, label, dot, ext ? " ↗" : null,
      key === "positions" ? (count ? h("span", { class: "count alarm", attn: posAttn, title: posTip, "data-alarm": String(count),
        "data-pos-pf": String(pf), "data-pos-exit": String(posEx) }, count) : null)
      : count ? h("span", { class: "count" + (alarm ? " alarm" : pf ? " pf" : blocked ? "" : " quiet"), attn, title: countTip,
        "data-q": String(open), "data-pf": String(pf), "data-pf-ids": ids.join(","), "data-alarm": alarm ? String(alarm) : null }, count) : null));
    if (key === "store") nav.appendChild(sep("store"));
  }
  const brand = document.querySelector(".brand");
  if (brand) { if (G.route === "" || G.route === "home" || G.route.startsWith("home?")) brand.setAttribute("aria-current", "page"); else brand.removeAttribute("aria-current"); }
  fitNav(nav);
}

let acctSig = "", acctMenu = null;
function personIcon() {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("width", "14"); s.setAttribute("height", "14");
  s.innerHTML = '<circle cx="12" cy="8" r="4" fill="currentColor"/><path d="M4 21a8 8 0 0 1 16 0z" fill="currentColor"/>';
  return s;
}
function closeAcct() {
  if (!acctMenu) return;
  acctMenu.remove(); acctMenu = null;
  const b = $("#acct .acctbtn");
  if (b) b.setAttribute("aria-expanded", "false");
}
async function localSignOut() {
  closeAcct();
  try { await api("logout", { body: {} }); } catch (e) { failed(e); return; }
  G.boot = await api("bootstrap");
  syncBilling();
  if (location.hash === "#/login") route();
  else location.hash = "#/login";
}
function renderAccount() {
  const box = $("#acct"), on = !!(G.boot && G.boot.capabilities && G.boot.capabilities.logged_in);
  const a = on ? G.boot.account : null;
  if (!box) return;
  const sig = JSON.stringify(a || null);
  if (sig === acctSig && box.firstChild) return;
  acctSig = sig; closeAcct();
  box.replaceChildren();
  if (!a) return;
  const initial = (a.name || "").replace(/^@/, "").slice(0, 1).toUpperCase();
  const btn = h("button", { class: "acctbtn", type: "button", "aria-haspopup": "menu", "aria-expanded": "false",
      "aria-label": a.line ? `${a.button_tip} — ${a.line}` : a.button_tip, title: a.line || a.button_tip, "data-tip": a.button_tip },
    h("span", { class: "acctav" + (initial ? "" : " anon"), "aria-hidden": "true" }, initial || personIcon()),
    h("span", { class: "acctnm" }, a.button), h("span", { class: "acctcar", "aria-hidden": "true" }, "▾"));
  btn.onclick = e => {
    e.stopPropagation();
    if (acctMenu) { closeAcct(); btn.focus(); return; }
    const r = btn.getBoundingClientRect();
    const items = a.items.map(it => h("a", { role: "menuitem", href: it.href, title: it.tip, "data-acct": it.id,
      target: it.ext ? "_blank" : null, rel: it.ext ? "noopener noreferrer" : null, onclick: () => closeAcct() },
      it.label, it.ext ? " ↗" : null));
    const so = a.signout;
    const out = !so ? null : so.local
      ? h("button", { type: "button", role: "menuitem", class: "acctout", "data-acct": "signout", title: so.tip, "data-tip": so.tip, onclick: guard(localSignOut) }, so.label)
      : h("a", { role: "menuitem", class: "acctout", "data-acct": "signout", href: so.href, title: so.tip }, so.label);
    acctMenu = h("div", { class: "navmenu acctmenu", role: "menu", "aria-label": a.button_tip,
        style: { top: `${Math.round(r.bottom + 6)}px`, right: `${Math.max(8, Math.round(window.innerWidth - r.right))}px` },
        onkeydown: ev => {
          const all = [...acctMenu.querySelectorAll("[role=menuitem]")], i = all.indexOf(document.activeElement);
          const to = k => { ev.preventDefault(); all[(k + all.length) % all.length].focus(); };
          if (ev.key === "Escape") { ev.preventDefault(); closeAcct(); btn.focus(); }
          else if (ev.key === "Tab") { ev.preventDefault(); closeAcct(); btn.focus(); }
          else if (ev.key === "ArrowDown") to(i + 1);
          else if (ev.key === "ArrowUp") to(i < 0 ? -1 : i - 1);
          else if (ev.key === "Home") to(0);
          else if (ev.key === "End") to(all.length - 1);
        } },
      a.line ? h("div", { class: "accthead" }, a.line) : null, ...items,
      out ? h("div", { class: "acctsep", role: "separator" }) : null, out);
    acctMenu.addEventListener("focusout", ev => {
      if (acctMenu && ev.relatedTarget && !acctMenu.contains(ev.relatedTarget) && ev.relatedTarget !== btn) closeAcct();
    });
    document.body.appendChild(acctMenu);
    btn.setAttribute("aria-expanded", "true");
    const first = acctMenu.querySelector("[role=menuitem]");
    if (first) first.focus({ preventScroll: true });
    setTimeout(() => document.addEventListener("click", function off(ev) {
      if (!acctMenu || !acctMenu.contains(ev.target)) { closeAcct(); document.removeEventListener("click", off); }
    }), 0);
  };
  box.appendChild(btn);
}
window.addEventListener("hashchange", closeAcct);
function acctButtons(a) {
  if (!a) return null;
  const con = a.items.find(it => it.id === "console"), so = a.signout;
  return h("div", { class: "row acctrow", style: { marginTop: ".6rem" } },
    a.line ? h("span", { class: "small dim grow" }, a.line) : null,
    con ? h("a", { class: "btn sm", href: con.href, target: "_blank", rel: "noopener noreferrer", tip: con.tip, "data-acct": "console" }, con.label, " ↗") : null,
    !so ? null : so.local ? h("button", { class: "btn sm", tip: so.tip, "data-acct": "signout", onclick: guard(localSignOut) }, so.label)
      : h("a", { class: "btn sm", href: so.href, tip: so.tip, "data-acct": "signout" }, so.label));
}

const NAV_SPILL = ["browserlink", "mymarkets", "vault", "settings", "positions", "store"];
let navMenu = null;
function closeNavMenu() { if (navMenu) { navMenu.remove(); navMenu = null; } }
function fitNav(nav) {
  const bar = nav.closest(".topbar");
  if (bar) bar.classList.remove("navtight");
  spillNav(nav);
  if (clearFade(nav) < -0.5 && bar) {
    bar.classList.add("navtight");
    clearFade(nav);
  }
}
function clearFade(nav) {
  nav.style.removeProperty("--navfade");
  const c = nav.querySelector('a[data-nav="tasks"] .count');
  if (!c || !nav.clientWidth || nav.scrollWidth <= nav.clientWidth + 1) return Infinity;
  const room = nav.getBoundingClientRect().right - c.getBoundingClientRect().right;
  if (room < 28) nav.style.setProperty("--navfade", `${Math.max(0, Math.floor(room))}px`);
  return room;
}
function spillNav(nav) {
  closeNavMenu();
  nav.querySelectorAll(".navmore").forEach(e => e.remove());
  if (!nav.clientWidth || nav.scrollWidth <= nav.clientWidth + 1) return;
  const more = h("button", { class: "navmore", "aria-haspopup": "menu", "aria-expanded": "false", tip: "More pages" }, "More ▾");
  nav.appendChild(more);
  const moved = [];
  for (const id of NAV_SPILL) {
    if (nav.scrollWidth <= nav.clientWidth + 1) break;
    const a = nav.querySelector(`a[data-nav="${id}"]`);
    if (a && !a.classList.contains("on")) { moved.push(a); a.remove(); }
  }
  if (!moved.length) { more.remove(); return; }
  if (!nav.querySelector("a.minor")) nav.querySelectorAll('.navsep[data-sep="minor"]').forEach(e => e.remove());
  if (!nav.querySelector('a[data-nav="store"]')) nav.querySelectorAll('.navsep[data-sep="store"]').forEach(e => e.remove());
  const order = ["store", "positions", "vault", "browserlink", "mymarkets", "settings"];
  moved.sort((x, y) => order.indexOf(x.dataset.nav) - order.indexOf(y.dataset.nav));
  more.onclick = e => {
    e.stopPropagation();
    if (navMenu) { closeNavMenu(); more.setAttribute("aria-expanded", "false"); return; }
    const r = more.getBoundingClientRect();
    navMenu = h("div", { class: "navmenu", role: "menu", style: { top: `${Math.round(r.bottom + 6)}px`, left: `${Math.round(Math.min(r.left, window.innerWidth - 200))}px` } },
      moved.map(a => { a.setAttribute("role", "menuitem"); a.onclick = () => closeNavMenu(); return a; }));
    document.body.appendChild(navMenu);
    more.setAttribute("aria-expanded", "true");
    setTimeout(() => document.addEventListener("click", function off(ev) { if (!navMenu || !navMenu.contains(ev.target)) { closeNavMenu(); more.setAttribute("aria-expanded", "false"); document.removeEventListener("click", off); } }), 0);
  };
}
if (typeof ResizeObserver === "function") {
  let lastW = 0;
  new ResizeObserver(debounce(() => { const w = document.querySelector(".topbar")?.clientWidth || 0; if (w !== lastW) { lastW = w; renderNav(); } }, 120))
    .observe(document.querySelector(".topbar"));
}
window.addEventListener("hashchange", closeNavMenu);

const collectOn = b => !!(b.collecting && b.collecting.on);
const orbitOf = b => (b.collecting && b.collecting.orbit) || null;
export const runOffOk = b => { const bd = b.flags && b.flags.badge; return bd && "calm" in bd ? !!bd.calm : collectOn(b); };
export function badgeLead(b) {
  const bd = b.flags && b.flags.badge;
  return bd && bd.mode === "paused" && bd.lead ? bd : null;
}
export function runOffWords(b, { full = false, bold = false } = {}) {
  const bd = badgeLead(b), c = b.collecting || {};
  const word = full ? bd.lead_full : bd.lead;
  return h("span", { class: "pmwords" }, h("span", { class: `pmlead ${c.state || ""}` }, bold ? h("b", null, word) : word),
    h("span", { class: "flagshort" + (runOffOk(b) ? " calm" : "") }, " · " + bd.short));
}

const betweenPlanned = b => !!(b.between && b.between.scheduled);
export const betweenNamesCollection = b => betweenPlanned(b) && !!(b.collecting && b.collecting.on);
export const betweenTip = b => [b.between.tip, betweenNamesCollection(b) ? b.collecting.tip : ""].filter(Boolean).join("\n");
export function betweenCount(x, precision = "m") {
  return x && x.at ? liveUntil(x.at, { prefix: x.prefix || "", done: x.done || "", precision }) : null;
}
export function betweenShort(x, precision = "h") {
  return h("span", { class: "bwnext" }, x.short || "", x.at ? [" ", betweenCount(x, precision)] : null);
}
export function betweenWords(b) {
  const c = b.collecting;
  return h("span", { class: "bwwords" }, c ? [h("span", { class: `pmlead ${c.state || ""}` }, c.short), " · "] : null,
    betweenShort(b.between, "h"));
}
export function betweenParts(x, dot = null) {
  return [h("i", { class: `wf-dot ${dot || x.state || "idle"}`, "aria-hidden": "true" }), h("span", { class: "bwl" }, x.label),
    x.at ? h("span", { class: "bwat" }, "· ", betweenCount(x, "m")) : null];
}
export function betweenRobot(x) {
  return [x.robot, x.at ? [" · ", betweenCount(x, "m")] : null];
}

const stageWord = b => (G.boot.stages[b.stage_index] || {}).title || b.stage;
export const stateTitle = b => (b.state && b.state.title) || stageWord(b);
export const stateLine = b => b.state ? b.state.line
  : `${stageWord(b)} · ${b.started ? STATUS_TEXT[b.status] || b.status : "Not started"}`;
const stateFactsText = b => ((b.state && b.state.detail) || []).map(d => d.text
  || (d.at ? (liveUntil(d.at, { prefix: d.prefix || "", done: d.done || "", precision: "h" }).textContent) : "")).filter(Boolean).join(" · ");
function stateFacts(b) {
  const ds = (b.state && b.state.detail) || [];
  if (!ds.length) return null;
  return ds.flatMap((d, i) => [i ? " · " : null, d.at ? liveUntil(d.at, { prefix: d.prefix || "", done: d.done || "", precision: "h" }) : d.text]);
}

export function bizRing(b, size = 30, stroke = 3) {
  const clock = !!(b.flags && b.flags.badge && b.flags.badge.centre === "clock");
  const centre = b.state ? b.state.centre : clock ? "clock" : String((b.stage_index ?? 0) + 1);
  const digit = /^\d+$/.test(centre);
  const cls = [b.started ? b.status : "idle", b.attention ? "attention" : "", b.attention_kind === "trades" && pfReady(b) ? "pf" : ""].join(" ");
  return ring(b.state ? b.state.arc : b.progress_overall, { size, stroke, cls, busy: !!b.working || orbitOf(b) === "robot",
    orbit: !b.working && orbitOf(b) === "data" ? "data" : null, attn: b.attention ? bizAttn(b) : null,
    icon: digit ? null : centre, label: digit ? centre : "" });
}

export function bizMark(b, size = 30, stroke = 3) {
  const mode = (b.flags && b.flags.badge && b.flags.badge.mode) || "stage";
  if (mode === "stage") return bizRing(b, size, stroke);
  const spin = b.working || orbitOf(b) === "robot" ? "" : orbitOf(b) === "data" ? "data" : null;
  const el = h("span", { class: `pausemark ${mode === "paused" ? (runOffOk(b) ? "data" : "") : "still"}`.trim(), "aria-hidden": "true",
    style: { width: `${size}px`, height: `${size}px` } }, h("i"), h("i"));
  el.style.setProperty("--pm-bar", `${Math.max(2, Math.round(size * 0.11))}px`);
  return mode === "paused" && spin !== null
    ? h("span", { class: "ringw pmw", style: { width: `${size}px`, height: `${size}px` }, "aria-hidden": "true" }, el, orbitLayer(size, spin))
    : el;
}
function badgeMode(b) { return (b.flags && b.flags.badge && b.flags.badge.mode) || "stage"; }
function badgeShort(b) { return (b.flags && b.flags.badge && b.flags.badge.short) || ""; }

const signedNum = v => (v > 0 ? "+" : v < 0 ? "−" : "") + num(Math.abs(v), 2);

function badgeChips(b) {
  const m = b.metrics || {}, out = [];
  const chip = (text, tip, cls = "") => h("span", { class: "mc " + cls, tip }, text);
  const short = m.trades_ready_short || `${m.trades_ready} ready`;
  if (m.trades_ready) out.push(chip(short, b.trades_ready_label || m.trades_ready_label || "", /\bready\b/.test(short) ? "pf" : "gold"));
  if (isNum(m.pnl)) out.push(chip(`P&L ${signedNum(m.pnl)}`, `Profit and loss of this business's positions so far: ${signedUsd(m.pnl)} (market money)`, m.pnl >= 0 ? "pos" : "neg"));
  if (m.positions) out.push(chip(`${m.positions} open`, `${m.positions} open position${m.positions > 1 ? "s" : ""} the robot monitors`));
  if (LIVE_FIT.includes(m.last_fit_status)) out.push(chip(m.last_fit_status === "grounding" ? "fit grounding" : "fit running", "A P34 fit is running for this business", "gold"));
  else if (!isNum(m.pnl) && isNum(m.history_rows) && m.history_rows > 0) out.push(chip(`${compact(m.history_rows)} rows`,
    `${int(m.history_rows)} history rows collected${isNum(m.labeled_rows) ? `, ${int(m.labeled_rows)} with a known outcome` : ""}`));
  else if (!isNum(m.pnl) && m.last_fit_status) out.push(chip(`fit ${m.last_fit_status}`, `The last P34 fit ${m.last_fit_status === "done" ? "finished" : m.last_fit_status}`, m.last_fit_status === "failed" ? "neg" : ""));
  if (m.spent_today > 0) out.push(chip(`${llmCost(m.spent_today, 2, true)} today`, `Robot spend on this business today (rolling 24 h): ${llmCost(m.spent_today)}`));
  return out.slice(0, 3);
}

function badgeTitle(b) {
  const lead = badgeLead(b), btip = b.flags && b.flags.badge ? b.flags.badge.tip : "";
  const where = b.state ? b.state.head : `step ${(b.stage_index ?? 0) + 1} of ${G.boot.stages.length}: ${stageWord(b)}`;
  return [`${b.name} — ${where}`, b.variant_label || "",
    b.menu && b.menu.label ? b.menu.label : "", stateFactsText(b), lead ? btip : "",
    lead && lead.instead_of_status ? [lead.at_work || (b.robot_wait ? "a robot run waits to start: " + b.robot_wait.why : ""), b.status_reason || ""].filter(Boolean).join(" — ")
      : `${STATUS_TEXT[b.status] || b.status}${b.working ? " — working now" : b.robot_wait ? " — a robot run waits to start: " + b.robot_wait.why : ""}${b.status_reason ? ": " + b.status_reason : ""}`,
    betweenPlanned(b) ? b.between.tip : "",
    b.progress_label || "", lead ? "" : btip,
    b.collecting && !lead ? b.collecting.label : "", b.collecting ? b.collecting.tip : "",
    b.resources ? b.resources.line : "",
    b.attention ? "Needs you now — " + b.attention_reason : ""].filter(Boolean).join("\n");
}

export function families(bs) {
  const fam = new Map();
  for (const b of bs) {
    const k = b.family_id || b.id;
    if (!fam.has(k)) fam.set(k, []);
    fam.get(k).push(b);
  }
  return [...fam.entries()].map(([k, list]) => {
    const root = list.find(b => b.id === k) || list[0];
    return { root, variants: list.filter(b => b !== root) };
  });
}

export const liveBusinesses = () => G.businesses.filter(b => !b.archived);

export async function archiveFlow(bid) {
  const v = await api(`businesses/${bid}/archive`);
  if (v.refusal) { toast(v.refusal, "error", 10000); return false; }
  const c = v.confirm || {};
  const ok = await confirmAction({ title: c.title, text: c.text, okText: c.ok, okTip: c.ok_tip, danger: !!c.danger, steer: false });
  if (!ok) return false;
  const r = await api(`businesses/${bid}/${v.op}`, { body: {} });
  toast(r.said, "success", 8000);
  await refreshBusinesses();
  return true;
}

function archivedItem(b, cur) {
  const a = b.archive || {};
  return h("div", { class: "sbitem archived" + (cur === b.id ? " on" : ""), title: b.tip || "" },
    h("a", { class: "grow", href: `#/b/${b.id}` }, h("span", { class: "nm" }, b.name), h("span", { class: "st" }, b.line || "")),
    h("button", { class: "btn sm ghost unarch", tip: a.tip, onclick: busy(() => archiveFlow(b.id)) }, a.label || ""));
}

function archivedBadge(b) {
  const a = b.archive || {};
  return h("div", { class: "archbadge", role: "listitem", title: b.tip || "" },
    h("a", { href: `#/b/${b.id}`, class: "grow" }, h("b", null, b.name), h("span", { class: "tiny muted" }, b.line || "")),
    h("button", { class: "btn sm unarch", tip: a.tip, onclick: busy(() => archiveFlow(b.id)) }, a.label || ""));
}

function sbItem(b, cur, { variant = false, label = false } = {}) {
  const chips = badgeChips(b);
  const q = countedQuestions(b);
  const urgent = (q > 0 && tasksUrgent(b) > 0) || (!q && ["needs_user", "handoff", "browser_session", "escalated", "instrument", "exit", "process"].includes(b.attention_kind));
  const qtip = q && b.tab_counts && b.tab_counts.tasks && b.tab_counts.tasks.label;
  const pf = pfReady(b), ids = pfIds(b);
  const pfTip = pf ? [pfWords(pf) + (b.trades_ready_label ? ` — ${b.trades_ready_label}` : ""), qtip || (q ? `${q} open question${q > 1 ? "s" : ""}` : "")].filter(Boolean).join(" · ") : "";
  const badge = pf ? h("span", { class: "badge plain qn pf", attn: `pf:${b.id}:${ids.join(",")}`, title: pfTip,
      "data-q": String(q), "data-pf": String(pf), "data-pf-ids": ids.join(",") }, q + pf)
    : q || b.attention ? h("span", { class: "badge plain qn" + (q ? "" : " bang"), attn: urgent ? bizAttn(b) : null, title: qtip || (b.attention ? b.attention_reason : `${q} open question${q > 1 ? "s" : ""} for you`), "data-q": String(q) }, q || "!") : null;
  const mode = badgeMode(b), short = badgeShort(b), lead = badgeLead(b);
  const stage = stateTitle(b), line = stateLine(b), facts = stateFacts(b), c = b.collecting;
  return h("a", { class: "sbitem" + (variant ? " variant" : "") + (cur === b.id ? " on" : "") + (b.attention ? " needs" : "") + (pf ? " pfready" : "") + (mode === "off" ? " off" : mode === "paused" ? " runoff" : ""), href: `#/b/${b.id}`, title: badgeTitle(b) },
    variant ? bizMark(b, 24, 2.5) : bizMark(b),
    h("div", { class: "grow" }, h("div", { class: "nm" }, b.name),
      label && b.variant_label ? h("div", { class: "vl" }, b.variant_label) : null,
      h("div", { class: "st" }, mode === "off" ? `${stage} · ${short}`
        : lead ? (lead.instead_of_status ? stage : line)
        : `${line}${short ? " · " + short : ""}`),
      lead ? h("div", { class: `stc ${(c && c.state) || ""}` }, runOffWords(b))
        : betweenPlanned(b) ? h("div", { class: "stc between" }, betweenWords(b), facts ? [" · ", facts] : null)
        : facts ? h("div", { class: "stc facts" }, c ? [h("span", { class: `pmlead ${c.state || ""}` }, c.short), " · "] : null, facts)
        : c ? h("div", { class: `stc ${c.state || ""}` }, c.short) : null,
      chips.length ? h("div", { class: "sbm" }, chips) : null),
    badge);
}

function ideasOn() {
  const v = G.ideas && G.ideas.box && G.ideas.view;
  return !!(v && v.on && ((v.ideas || []).length || v.searching));
}

function renderSidebar() {
  const cur = (G.route.match(/^b\/([^/]+)/) || [])[1];
  const bw = (G.boot && G.boot.build) || {};
  patchChildren($("#sidebar"), [
    { key: "add", sig: JSON.stringify([bw.button, bw.tip]), make: () => h("button", { class: "sbbuild", tip: bw.tip || null, onclick: () => openBuild() },
      h("span", { class: "sbplus", "aria-hidden": "true" }, "+"), h("span", { class: "sblabel" }, bw.button || "Build a business")) },
    ...(ideasOn() ? [{ key: "ideas", sig: JSON.stringify(G.ideas.view), make: G.ideas.box }] : []),
    { key: "h1", sig: "", make: () => h("h4", null, "Claimed markets") },
    ...(G.businesses.length ? [] : [{ key: "none", sig: "", make: () => h("p", { class: "small muted", style: { padding: "0 8px" } }, "No business yet. Build one: bring your own market, set one up with your agent, or deploy one from the Market Store.") }]),
    ...families(liveBusinesses()).flatMap(f => [f.root, ...f.variants].map((b, i) => {
      const o = { variant: i > 0, label: f.variants.length > 0 };
      return { key: "b:" + b.id, sig: JSON.stringify([b, cur === b.id, o]), make: () => sbItem(b, cur, o) };
    })),
    ...G.businesses.filter(b => b.archived).map(b => ({ key: "a:" + b.id, sig: JSON.stringify([b, cur === b.id]),
      make: () => archivedItem(b, cur) })),
    ...(sharedGroups().length ? [{ key: "shared", sig: JSON.stringify([G.shared, sharedCollapsed()]), make: sharedSection }] : []),
    { key: "h2", sig: "", make: () => h("h4", null, "Shortcuts") },
    { key: "s1", sig: "", make: () => h("a", { class: "sbitem", href: "#/existing" }, h("span", { class: "nm" }, "Implement in my business")) },
    ...(bw.levels && safeUrl(bw.levels.url) ? [{ key: "s2", sig: JSON.stringify(bw.levels), make: () => h("a", { class: "sbitem", href: safeUrl(bw.levels.url), target: "_blank", rel: "noopener noreferrer", tip: bw.levels.tip || null }, h("span", { class: "nm" }, bw.levels.label)) }] : []),
    { key: "s3", sig: "", make: () => h("a", { class: "sbitem", href: "#/positions", title: "Every position of every business, and the items held out of new carts" }, h("span", { class: "nm" }, "Positions across businesses")) }]);
}

const SHARED_KEY = "hcb.shared.collapsed";
let sharedFolded = null;
function sharedGroups() {
  const s = G.boot && G.boot.sharing;
  return s && s.sidebar && !(G.boot.viewer && G.boot.viewer.guest) && Array.isArray(G.shared) ? G.shared.filter(g => (g.badges || []).length) : [];
}
function sharedCollapsed() {
  if (sharedFolded !== null) return sharedFolded;
  try { return localStorage.getItem(SHARED_KEY) === "1"; } catch { return false; }
}
function setSharedCollapsed(on) {
  sharedFolded = on;
  try { localStorage.setItem(SHARED_KEY, on ? "1" : "0"); } catch {  }
}
function sharedSection() {
  const s = G.boot.sharing || {};
  const folded = sharedCollapsed();
  const body = h("div", { class: "sbshared", hidden: folded || null },
    sharedGroups().map(g => h("div", { class: "sbowner" }, h("div", { class: "sbownerh" }, g.head),
      h("div", { class: "sbbadges" }, g.badges.map(x => h("a", { class: "sbbadge" + (x.app ? " app" : ""), href: x.href, target: "_blank", rel: "noopener noreferrer", tip: x.tip },
        x.app ? null : h("span", { class: `sd ${x.dot || ""}`, "aria-hidden": "true" }), h("span", { class: "nm" }, x.label)))))));
  const head = h("button", { class: "sbsharedh", "aria-expanded": folded ? "false" : "true", tip: s.toggle_tip || null, onclick: () => {
    const now = !body.hidden;
    body.hidden = now;
    head.setAttribute("aria-expanded", now ? "false" : "true");
    setSharedCollapsed(now);
  } }, h("span", { class: "car", "aria-hidden": "true" }, "▾"), s.title || "");
  return h("div", { class: "sbsharedbox" }, head, body);
}

function createEarnTabs(on) {
  const tab = (key, href, label, tip) => h("a", { href, class: "cetab" + (on === key ? " on" : ""), role: "tab",
    "aria-selected": on === key ? "true" : "false", tip }, label);
  return h("nav", { class: "cetabs", role: "tablist", "aria-label": "Create & Earn" },
    tab("mymarkets", "#/mymarkets", "Markets", "The markets you publish in the Market Store"),
    tab("services", "#/services", "Services", "Your own HTTP services your groups' robots call — run here, priced per call"));
}

function guestBanner() {
  const v = G.boot && G.boot.viewer;
  return v && v.guest && v.banner ? h("div", { class: "banner warn guestbar", role: "note" }, h("div", null, v.banner)) : null;
}

async function route() {
  const nav = ++PAGE.nav;
  leavePage();
  let hash = location.hash.replace(/^#\/?/, "");
  if (hash.split("?")[0] === "agents") {
    hash = "settings?s=agents";
    history.replaceState(null, "", "#/" + hash);
  }
  G.route = hash;
  const [path, qs] = hash.split("?");
  const params = new URLSearchParams(qs || "");
  renderNav(); renderSidebar(); renderAccount();
  const main = $("#main");
  const bm = G.boot.capabilities.logged_in && path.match(/^b\/([^/]+)(?:\/([a-z_]+))?/);
  if (bm && G.view && G.view.bid === bm[1] && G.view.switchTab) {
    const view = G.view.switchTab(bm[2] || DEFAULT_TAB, params);
    if (view) { G.view = view; return; }
  }
  G.view = null;
  if (!G.boot.capabilities.logged_in && path !== "login") { location.hash = "#/login"; return; }
  main.classList.remove("bizmode");
  main.innerHTML = "";
  main.scrollTop = 0;
  const db_ = demoBanner();
  if (db_ && path !== "login") main.appendChild(db_);
  const gb = guestBanner();
  if (gb && path !== "login") main.appendChild(gb);
  try {
    if (path === "login") return renderLogin(main);
    if (path === "" || path === "home") return renderHome(main);
    if (path === "store" || path === "build") return await buildRoute(main, params, nav);
    if (path === "existing") return renderExisting(main);
    if (path === "tasks") return await renderTasks(main, params);
    if (path === "vault") return await renderVault(main, params);
    if (path === "settings") return await renderSettings(main, params);
    if (path === "mymarkets" || path === "royalties" || path === "services") {
      main.appendChild(createEarnTabs(path === "services" ? "services" : "mymarkets"));
      if (path === "services") {
        const mod = await import("./services.js");
        if (stale(nav)) return;
        return await mod.renderServices(main, params);
      }
      const mod = await import("./mymarkets.js");
      if (stale(nav)) return;
      return await mod.renderMyMarkets(main, params);
    }
    if (path === "maintenance") {
      const mod = await import("./maintenance.js");
      if (stale(nav)) return;
      return await mod.renderMaintenance(main, params);
    }
    if (path === "support" || path === "positions") {
      const mod = await import(`./${path}.js`);
      if (stale(nav)) return;
      return await { support: mod.renderSupport, positions: mod.renderPositionsPage }[path](main, params);
    }
    const m = path.match(/^b\/([^/]+)(?:\/([a-z_]+))?/);
    if (m) {
      const view = await renderBusiness(main, m[1], m[2] || DEFAULT_TAB, params);
      if (stale(nav)) return;
      G.view = view;
      const dbb = demoBanner();
      if (dbb) main.prepend(dbb);
      const gbb = guestBanner();
      if (gbb) main.prepend(gbb);
      return;
    }
    main.appendChild(h("div", { class: "empty" }, "Not found. ", h("a", { href: "#/" }, "Back to your businesses")));
  } catch (e) {
    if (stale(nav)) return;
    main.appendChild(h("div", { class: "banner error", role: "alert" }, h("div", { class: "grow" }, h("b", null, "Something went wrong. "), failWords(e)),
      h("button", { class: "btn sm", tip: "Load this page again", onclick: () => { if (!stale(nav)) route(); } }, "Try again")));
  }
}

function renderLogin(main) {
  const caps = G.boot.capabilities;
  const key = h("input", { type: "password", placeholder: "test-… or free-…", autocomplete: "off" });
  const login = async () => {
    try { await api("login", { body: { p34_key: key.value } }); G.boot = await api("bootstrap"); syncBilling(); toast("Logged in", "success"); location.hash = "#/"; refreshUsage(); }
    catch (e) { toast(e.message, "error"); }
  };
  key.addEventListener("keydown", e => { if (e.key === "Enter") login(); });
  main.appendChild(h("div", { style: { maxWidth: "860px", margin: "4vh auto" } },
    h("h1", null, "Give your AI a business."),
    h("p", { class: "dim" }, "HyperC Business Builder runs robots that turn a market into a working loop: find opportunities, reject most, let P34 choose the few worth doing, execute, learn. This is the ",
      h("b", null, caps.edition === "cloud" ? "workspace" : "open-source community"), " edition."),
    h("div", { class: "grid g2", style: { marginTop: "18px" } },
      h("div", { class: "card" },
        h("h3", null, "Log in with your P34 key"),
        h("p", { class: "small dim" }, "Registered members get P34-flash (free tier, limited) and P34 professional arbitrage models, full market data, HyperC scrapers and the full market store."),
        h("div", { class: "field" }, h("label", null, "P34 API key"), key, h("div", { class: "hint" }, "Find it in your HyperC console. It is stored encrypted on this machine only.")),
        h("div", { class: "row" },
          h("button", { class: "btn primary", tip: "Check the key with P34 and log in — it is stored encrypted on this machine only", onclick: busy(login) }, "Log in"),
          h("a", { class: "btn ghost", href: G.boot.register_url, target: "_blank", rel: "noopener", tip: "Create a HyperC account in a new tab — you get a P34 key and a wallet" }, "Register on hyperc.com ↗"))),
      h("div", { class: "card" },
        h("h3", null, "Skip for local testing"),
        h("ul", { class: "small dim", style: { paddingLeft: "1.1rem" } },
          h("li", null, "Only the open markets committed to the public repository are listed."),
          h("li", null, "No P34 access: fits are scored by a naive XGBoost regressor over your labelled trades (no menu structure, no portfolio sizing)."),
          h("li", null, "No HyperC scrapers or market-data sources — those skills are not available locally."),
          h("li", null, "The robots run on your own DeepSeek key (Settings)."),
          h("li", null, "Data collection runs only while this computer is on.")),
        h("button", { class: "btn", tip: "Use the app without a P34 key — public markets only, robots on your own DeepSeek key", onclick: busy(async () => { await api("skip", { body: {} }); G.boot = await api("bootstrap"); syncBilling(); location.hash = "#/settings"; toast("Local testing mode — add your DeepSeek key to start the robots."); refreshUsage(); }) }, "Skip for local testing")))));
}

function demoBanner() {
  const d = G.boot && G.boot.demo;
  if (!d || !d.on) return null;
  return h("div", { class: "banner info" }, h("div", { class: "grow" },
      h("b", null, "Demo mode. "),
      `Fast robots, spend capped at ${llmCost(d.settings.daily_llm_usd_total)} a day and one P34 fit a day; autopilot is locked off — the robot stops at a trade proposal with the market's checkout link, nothing is paid.`),
    d.business_id ? h("a", { class: "btn sm", href: `#/b/${d.business_id}`, tip: "Open the demo business" }, "Open the demo") : null,
    h("button", { class: "btn sm", tip: "Delete the demo business (folder to the trash) and claim a fresh one — asks to confirm", onclick: () => demoOp("reset") }, "Reset"),
    h("button", { class: "btn sm", tip: "End demo mode: the demo robot pauses and your previous settings come back", onclick: () => demoOp("stop") }, "Stop demo"));
}

let demoBusy = false;
async function demoOp(op) {
  if (demoBusy) return;
  let steer = "";
  if (op === "reset") {
    const ok = await confirmAction({ title: "Reset the demo?", text: "Deletes the demo business (its folder goes to the trash) and claims a fresh one, so the robot starts from the beginning.", okText: "Reset", okTip: "Delete the demo business and start a fresh one", danger: true });
    if (!ok) return;
    steer = ok.steer || "";
  }
  demoBusy = true;
  try {
    const r = await api("demo/" + op, { body: steer ? { steer } : {} });
    G.boot = await api("bootstrap");
    await refreshBusinesses();
    toast(op === "stop" ? "Demo stopped — your previous settings are restored." : "Demo running — watch the console.", "success");
    const target = r.business ? `#/b/${r.business.id}` : "#/";
    if (location.hash === target) route(); else location.hash = target;
  } catch (e) {
    const buy = e.body && e.body.detail && e.body.detail.buy;
    if (buy && buy.url) demoBuyFirst(e.message, buy); else toast(e.message, "error");
  }
  finally { demoBusy = false; }
}

function demoBuyFirst(words, buy) {
  const close = modal(h("div", null, h("h2", null, buy.title),
    h("p", null, words),
    h("div", { class: "mfoot" },
      h("button", { class: "btn", onclick: () => close() }, buy.close),
      h("a", { class: "btn primary", href: buy.url, target: "_blank", rel: "noopener noreferrer", tip: buy.tip, onclick: () => close() }, buy.label))));
}

function doors() {
  return h("div", { class: "grid g2" },
    h("div", { class: "door", onclick: () => openBuild(), onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openBuild(); } }, role: "button", tabindex: 0, tip: "Start a new business: bring your own market, set one up with your agent, or deploy one from the Market Store" },
      h("div", { class: "k" }, "Door A"), h("h2", null, "Start a new business"),
      h("p", { class: "dim" }, "Bring your own market, set one up with your agent, or deploy one from the Market Store. A robot discovers where its deals and outcomes come from, collects the data, builds the menu and gets you a P34-scored trade — as fast as possible."),
      h("span", { class: "btn primary" }, "+ Build a business")),
    h("div", { class: "door", onclick: () => location.hash = "#/existing", role: "button", tabindex: 0, tip: "Describe what you already buy and sell; the robot turns it into a business P34 can operate" },
      h("div", { class: "k" }, "Door B"), h("h2", null, "Implement in my existing business"),
      h("p", { class: "dim" }, "Describe what you already buy and sell. The robot compiles it into a business P34 can operate: the market, the menu, the costs, the data it needs from you."),
      h("span", { class: "btn" }, "Describe my business")));
}

function needsYou(bs) {
  const rows = [];
  for (const b of bs) {
    if (b.attention) {
      const [href, cta, tip] = {
        handoff: [`#/b/${b.id}/browser`, "Open the browser", "Open the live browser — do the step yourself, then give it back to the robot"],
        browser_session: [(b.attention_link || {}).href || `#/b/${b.id}/browser`, (b.attention_link || {}).label || "Start the browser session", (b.attention_link || {}).tip],
        trades: [`#/b/${b.id}/portfolios`, "Review", "Open the portfolios ready for you: place the order at the market, then mark it placed"],
        escalated: [(b.attention_link || {}).href || `#/b/${b.id}`, (b.attention_link || {}).label, (b.attention_link || {}).tip],
        instrument: [(b.attention_link || {}).href || `#/b/${b.id}/instrument`, (b.attention_link || {}).label, (b.attention_link || {}).tip],
        exit: [(b.attention_link || {}).href || `#/b/${b.id}/execute?show=selling`, (b.attention_link || {}).label, (b.attention_link || {}).tip],
        process: [(b.attention_link || {}).href || `#/b/${b.id}/execute`, (b.attention_link || {}).label, (b.attention_link || {}).tip],
      }[b.attention_kind] || [`#/b/${b.id}/tasks`, "Answer", "Open the robot's questions — your answer resumes it"];
      rows.push({ b, text: b.attention_reason, href, cta, tip, urgent: true, pf: b.attention_kind === "trades" && pfReady(b) > 0 });
    }
    const cov = (b.attention && (b.attention_link || {}).covers) || {};
    const nq = countedQuestions(b);
    const nqs = nq - (Number(cov.question) || 0), nc = b.open_checklist - (Number(cov.checklist) || 0);
    if (nqs > 0 && !["needs_user", "handoff", "browser_session", "instrument"].includes(b.attention_kind)) rows.push({ b, text: `${nqs} question${nqs > 1 ? "s" : ""} from the robot`, href: `#/b/${b.id}/tasks`, cta: "Answer", tip: "Open the robot's questions — your answer goes straight to it",
      urgent: tasksUrgent(b) > 0 });
    if (b.status === "waiting_data") {
      const c = b.collecting, a = c && c.action;
      rows.push({ b, text: (c && c.need) || "No usable data yet — collection continues. Launch another market meanwhile?",
        href: a ? (a.to === "data" ? `#/b/${b.id}/data` : "#/build") : "#/build", cta: (a && a.label) || "Build another business",
        tip: (a && a.tip) || "Start another business while this one collects data" });
    }
    if (b.description_proposal) rows.push({ b, text: "The robot proposes a better business description", href: `#/b/${b.id}/market?show=description`, cta: "Review", tip: "See on the Market tab what the proposed description changes, and apply or reject it" });
    const pc = (b.tab_counts && b.tab_counts.portfolios) || {}, pu = (Number(pc.urgent) || 0) - (nq ? Number(pc.asked) || 0 : 0);
    if (pu > 0 && b.attention_kind !== "trades") rows.push({ b, text: `${pu} portfolio${pu > 1 ? "s" : ""} need${pu > 1 ? "" : "s"} you`, href: `#/b/${b.id}/portfolios`, cta: "Review", urgent: true, pf: pfReady(b) > 0,
      tip: "Open the portfolios that wait for you: an order to place, a conflict to settle, or monitoring the robot cannot do alone" });
    if (nc > 0) rows.push({ b, text: `${nc} checklist item${nc > 1 ? "s" : ""} waiting for you`, href: `#/b/${b.id}/checklist`, cta: "Open", tip: "Open the checklist of things only you can do (registrations, keys, payments)" });
  }
  const rank = r => (r.pf ? 2 : r.urgent ? 1 : 0);
  rows.sort((x, y) => rank(y) - rank(x));
  return rows;
}

function renderHome(main) {
  const page = h("div", { class: "homepage" });
  main.appendChild(page);
  const potential = () => import("./projections.js").then(m => m.loadPotential()).catch(() => {  });
  const potentialSoon = debounce(potential, 1000);
  const dashboard = () => import("./dashboard.js").then(m => m.loadDashboard()).catch(() => {  });
  const dashboardSoon = debounce(dashboard, 1000);
  G.view = { home: true, redraw: debounce(() => { if (page.isConnected) drawHome(page); }, 150),
    onState: ev => { if (ev.text === "projections") potentialSoon(); if (ev.text === "dashboard") dashboardSoon(); } };
  dashboard();
  potential();
  drawHome(page);
}

function drawHome(page) {
  const bs = liveBusinesses(), caps = G.boot.capabilities, bstate = G.usage && G.usage.budget_state;
  const parked = G.businesses.filter(b => b.archived);
  const rec = bs.length ? needsYou(bs).slice(0, 8) : [];
  const blocks = [{ key: "head", sig: String(!!bs.length), make: () => h("div", { class: "pagehead" },
    h("div", null, h("h1", null, bs.length ? "Your businesses" : "Give your AI a business."),
      h("p", { class: "sub" }, bs.length ? "Every robot below works on one business only. Open one to see its data, P34 fits, trades and the thinking console." :
        "Not a chat box: every robot here operates one business — discover, collect, let P34 choose, execute, learn."))) }];
  if ((caps.notes || []).length) blocks.push({ key: "notes", sig: JSON.stringify([caps.notes, caps.skipped]), make: () => h("div", { class: "banner info" }, h("div", { class: "grow" },
    h("b", null, caps.skipped ? "Local testing mode" : "Community edition"),
    h("ul", { class: "small", style: { margin: ".3rem 0 0", paddingLeft: "1.1rem" } }, caps.notes.map(n => h("li", null, n))),
    caps.skipped ? h("a", { class: "btn sm", style: { marginTop: ".5rem" }, href: G.boot.register_url, target: "_blank", rel: "noopener", tip: "Create a HyperC account in a new tab — unlocks P34, HyperC scrapers and the full market store" }, "Register for P34-flash and P34 professional ↗") : null)) });
  if (bstate && bstate.paused) blocks.push({ key: "budget", sig: JSON.stringify(bstate), make: () => h("div", { class: "banner error" }, h("div", null, h("b", null, "Token budget exhausted. "), "Every robot is paused and resumes automatically when your balance is replenished. ", h("span", { class: "small muted" }, bstate.reason || "")),
    bstate.task ? h("a", { class: "btn sm primary", href: `#/tasks?q=${bstate.task}` }, bstate.task_label) : null) });
  if (rec.length) blocks.push({ key: "needs", sig: JSON.stringify(rec.map(r => [r.b.id, r.b.name, r.text, r.href, r.cta, r.urgent ? bizAttn(r.b) : "", !!r.pf])),
    make: () => h("div", { class: "card needs-card", style: { marginBottom: "14px" } }, h("h3", null, "Needs you"),
      ...rec.map(r => h("div", { class: "needrow" + (r.pf ? " pf" : ""), attn: r.urgent ? bizAttn(r.b) : null },
        h("div", { class: "grow" }, h("b", null, r.b.name), h("span", { class: "dim" }, " — " + r.text)),
        h("a", { class: "btn sm" + (r.urgent ? " primary" : ""), href: r.href, tip: r.tip }, r.cta)))) });
  if (bs.length && G.dashboard) blocks.push({ key: "dash", sig: "",
    make: () => h("section", { class: "card dsh-block", "aria-label": G.dashboard.data.aria || G.dashboard.data.title }) });
  if (bs.length && G.potential && G.potential.data.state !== "hidden") blocks.push({ key: "potential", sig: "",
    make: () => h("section", { class: "card pj-block", "aria-label": G.potential.data.title }) });
  if (bs.length) blocks.push({ key: "grid", sig: "", make: () => h("div", { class: "grid g3", style: { marginBottom: "22px" } }) });
  if (parked.length) blocks.push({ key: "archived", sig: JSON.stringify(parked), make: () => h("div", { class: "archrow", role: "list" }, parked.map(archivedBadge)) });
  if (bs.length || parked.length) blocks.push({ key: "more", sig: "", make: () => h("h2", null, "Build another business") });
  blocks.push({ key: "doors", sig: "", make: doors });
  if (G.listed && !bs.length && !parked.length) blocks.push({ key: "explainer", sig: "", make: () => {
    const host = h("div", { class: "hiw-host" });
    import("./explainer.js").then(m => host.appendChild(m.explainer())).catch(() => {  });
    return host;
  } });
  patchChildren(page, blocks);
  const dash = page.querySelector(":scope > [data-k=dash]");
  if (dash) G.dashboard.m.drawDashboard(dash, G.dashboard.data);
  const pot = page.querySelector(":scope > [data-k=potential]");
  if (pot) G.potential.m.drawPotential(pot, G.potential.data);
  const grid = page.querySelector(":scope > [data-k=grid]");
  if (grid) patchChildren(grid, families(bs).map(f => ({ key: f.root.id, sig: JSON.stringify([f.root, f.variants]), make: () => bizCard(f.root, f.variants) })));
}

function stageTrack(b) {
  const track = !!(b.state && G.boot.steps);
  const stages = track ? G.boot.steps : G.boot.stages, si = track ? b.state.step : b.stage_index ?? 0;
  const pct = b.stage_pct;
  let q = 0;
  return syncPhase(h("div", { class: "strack" + (b.working ? " working" : "") },
    stages.map((s, i) => {
      const state = i < si ? "done" : i === si ? "cur" : "queued";
      const seg = h("span", { class: `sseg ${state}`, attn: state === "cur" && b.attention ? bizAttn(b) : null,
        title: `${track && i === stages.length - 1 ? "" : (i + 1) + ". "}${s.title} — ${state === "done" ? "done" : state === "cur" ? "current step" : "still to come"}\n${s.goal}` },
        state === "cur" ? h("i", { style: { width: `${pct ?? (b.working ? 100 : 0)}%` }, class: isNum(pct) ? "" : "indet" }) : null);
      if (state === "queued") seg.style.setProperty("--i", q++);
      return seg;
    })));
}

export function fitWaitText(w) {
  const left = w.retry_at ? Math.round((w.retry_at * 1000 - Date.now()) / 60000) : 0;
  return "This step's P34 fit is not submitted yet" + (w.error ? (w.failures ? ` — the last attempt failed: ${w.error}` : ` — it waits: ${w.error}`) : "")
    + (left > 0 ? `. Trying again in ${left} min.` : ". Submitting it now.");
}

function bizCard(b, variants = []) {
  const m = b.metrics || {};
  const p = b.progress && b.progress.stage === b.stage ? b.progress : null;
  const f = b.last_fit;
  const cell = (label, value, sub, tip) => h("div", { tip }, h("div", { class: "l" }, label), h("div", { class: "v" }, value), sub ? h("div", { class: "s" }, sub) : null);
  const work = b.fit_wait && b.status === "running" ? h("div", { class: "cardwork" },
    h("div", { class: "small fitwait", tip: "Nothing runs and no fit is submitted for this step yet. The supervisor submits it automatically; “Fit now” on the business page submits it at once." }, fitWaitText(b.fit_wait))) :
    b.working ? h("div", { class: "cardwork" },
    workBar(b.stage_pct ?? (p ? p.pct : null)),
    h("div", { class: "small dim" }, p ? `${Math.round(p.pct)}% — ${p.message}` : isNum(b.stage_pct) && b.stage === "fit" ? `P34 fit ${f ? f.status : "running"} — about ${Math.round(b.stage_pct)}%` : "The robot is working…")) :
    p ? h("div", { class: "cardwork" }, bar(p.pct),
      h("div", { class: "small dim" }, `${Math.round(p.pct)}% — ${p.message}`)) : null;
  const mode = badgeMode(b), lead = badgeLead(b);
  const leadWords = lead ? h("span", { tip: (b.collecting && b.collecting.tip) || null }, runOffWords(b, { full: true })) : null;
  const card = h("div", { class: "card bizcard" + (b.attention ? " needs" : "") + (mode === "off" ? " off" : ""), role: "link", tabindex: 0, title: badgeTitle(b), onclick: () => location.hash = `#/b/${b.id}`,
    onkeydown: e => { if (e.key === "Enter") location.hash = `#/b/${b.id}`; } },
    h("div", { class: "bizhead" }, bizMark(b, 50, 4),
      h("div", { class: "grow" },
        h("div", { class: "row spread", style: { gap: ".4rem" } }, h("h3", { style: { margin: 0 } }, b.name), h("div", { class: "row", style: { gap: ".3rem" } }, ...badges(b.badges))),
        lead ? h("div", { class: "small muted", style: { marginTop: ".15rem" } }, b.market_name, " · ",
          lead.instead_of_status ? [leadWords, b.status_reason ? " — " + b.status_reason : ""]
            : [h("span", { class: "stxt " + b.status }, STATUS_TEXT[b.status] || b.status), b.status_reason ? " — " + b.status_reason : "", " · ", leadWords])
        : h("div", { class: "small muted", style: { marginTop: ".15rem" } }, b.market_name, " · ", h("span", { class: "stxt " + (b.started ? b.status : "idle") }, b.started ? STATUS_TEXT[b.status] || b.status : "Not started"),
          b.status_reason ? " — " + b.status_reason : "", badgeShort(b) && b.started ? h("span", { class: "flagshort" }, " · " + badgeShort(b)) : null))),
    b.attention ? h("div", { class: "needline" }, "Needs you: ", b.attention_reason) : null,
    variants.length && b.variant_label ? h("div", { class: "small wf-cardvl", tip: "This business's line item in its market family" }, b.variant_label) : null,
    stageTrack(b),
    b.menu && b.menu.label ? h("div", { class: "small wf-cardmenu", tip: "This business's current menu" }, b.menu.label) : null,
    b.collecting && !b.working && !lead && !betweenNamesCollection(b) ? h("div", { class: "small wf-collect", tip: b.collecting.tip },
      h("i", { class: `wf-dot ${b.collecting.state}` }), h("span", null, b.collecting.label)) : null,
    b.between ? h("div", { class: "small wf-collect wf-between" + (b.between.scheduled ? "" : " unsched"), tip: betweenTip(b) },
      betweenParts(b.between, betweenNamesCollection(b) ? b.collecting.state : null)) : null,
    work,
    h("div", { class: "mstrip" },
      b.state ? cell("Stage", b.state.stage_value, b.state.stage_sub, b.progress_label || b.state.line)
        : cell("Stage", `${(b.stage_index ?? 0) + 1} / ${G.boot.stages.length}`, stageWord(b), b.progress_label || stageWord(b)),
      cell("Data", isNum(m.history_rows) ? compact(m.history_rows) : "—", isNum(m.labeled_rows) ? `${compact(m.labeled_rows)} labelled` : "rows", "History rows collected, and how many have a known outcome (labelled)"),
      cell("Last fit", f ? (f.status === "processing" ? "running" : f.status) : "—", f ? liveAgo(f.submitted_at, { fine: false }) : "none yet",
        f ? `The latest P34 fit: ${f.status}${f.phase ? " · " + f.phase : ""}, submitted ${ago(f.submitted_at)}` : "No P34 fit yet"),
      cell("P&L", isNum(m.pnl) ? signedNum(m.pnl) : "—", m.positions ? `${m.positions} open` : b.positions ? `${b.positions} closed` : "none", "Profit and loss of this business's positions (market money), and how many are open"),
      cell("Spend", llmCost(b.spent_today, 2, true), "today", `Robot spend on this business today (rolling 24 h); ${llmCost(b.robots_total)} in total`)),
    h("div", { class: "small muted lastact" }, "Last activity ", b.last_event ? liveAgo(b.last_event.ts, { fine: false }) : "—", b.last_event ? ` — ${b.last_event.text.slice(0, 110)}` : ""),
    b.resources ? h("div", { class: "tiny muted bizres", tip: b.resources.tip }, b.resources.line) : null,
    variants.length ? h("div", { class: "wf-variants", role: "list", "aria-label": "Variants of this market" }, variants.map(variantRow)) : null);
  return card;
}

function variantRow(v) {
  const stop = e => e.stopPropagation();
  const mode = badgeMode(v), short = badgeShort(v), lead = badgeLead(v);
  const stage = stateTitle(v), line = stateLine(v);
  return h("a", { class: "wf-vrow" + (v.attention ? " needs" : ""), role: "listitem", href: `#/b/${v.id}`, title: badgeTitle(v), onclick: stop, onkeydown: stop },
    bizMark(v, 22, 2.5),
    h("span", { class: "grow" }, h("b", null, v.name), v.variant_label ? h("span", { class: "dim" }, ` · ${v.variant_label}`) : null),
    h("span", { class: "tiny muted wf-vst" }, mode === "off" ? `${stage} · ${short}`
      : lead ? [lead.instead_of_status ? `${stage} · ` : `${line} · `, runOffWords(v)]
      : betweenPlanned(v) ? [`${line} · `, betweenShort(v.between, "h")]
      : `${line}${short ? " · " + short : ""}`));
}

export function openBuild() {
  return import("./build.js").then(b => b.openBuild()).catch(failed);
}

export function claimDialog(m, intro = "") {
  return import("./build.js").then(b => b.claimDialog(m, intro)).catch(failed);
}

async function buildRoute(main, params, nav) {
  history.replaceState(null, "", "#/");
  G.route = "";
  renderNav(); renderSidebar();
  renderHome(main);
  const b = await import("./build.js");
  if (stale(nav)) return;
  b.openFromAddress(params, nav);
}

function renderExisting(main) {
  const ta = h("textarea", { rows: 9, placeholder: "e.g. I run a small electronics resale shop. Every week two distributors email me Excel price lists (~4,000 SKUs). I buy maybe 60 SKUs and sell on eBay and my own site. I have 3 years of purchase invoices and eBay sales reports. Shipping is ~$6/unit, eBay takes 13%…" });
  const out = h("div");
  main.appendChild(h("div", { class: "pagehead" }, h("div", null, h("h1", null, "Implement P34 in my existing business"),
    h("p", { class: "sub" }, "Describe what you already do. The business compiler turns it into a business object: the closest market (or your own), the menu P34 will choose from, the cost structure, and what data it needs from you."))));
  main.appendChild(h("div", { class: "card" }, h("div", { class: "field" }, h("label", null, "Your business, in your words"), ta),
    h("button", { class: "btn primary", tip: "Turn your description into a business proposal — nothing is created until you confirm it", onclick: busy(async () => {
      out.innerHTML = ""; out.appendChild(h("div", { style: { marginTop: "1rem" } }, h("p", { class: "muted small" }, "Compiling…"), workBar(null)));
      try { renderProposal(out, await api("compile_existing", { body: { text: ta.value } }), ta.value); }
      catch (err) { out.innerHTML = ""; throw err; }
    }) }, "Compile my business")));
  main.appendChild(out);
}

function renderProposal(out, p, text) {
  out.innerHTML = "";
  const params = G.boot.params;
  const m = p.market_id !== "byom" && G.catalog ? G.catalog.markets.find(x => x.id === p.market_id) : null;
  out.appendChild(h("div", { class: "card", style: { marginTop: "14px" } },
    h("h2", null, p.name || "Your business"),
    h("p", null, p.business_summary || ""),
    h("dl", { class: "kv" },
      h("dt", null, "Market"), h("dd", null, p.market_id === "byom" ? `Your own market: ${p.byom_market_name || p.name}` : (m ? m.name : p.market_id), h("div", { class: "small muted" }, p.market_reason || ""))),
    h("h3", { style: { marginTop: "1rem" } }, "Cost structure and cadence"),
    h("table", { class: "t" }, params.map(pp => h("tr", null, h("td", { class: "small muted", style: { width: "34%" } }, pp.label), h("td", { class: "small" }, (p.params || {})[pp.key] || h("span", { class: "muted" }, "unknown — the robot will ask"))))),
    h("div", { class: "grid g2", style: { marginTop: "1rem" } },
      h("div", null, h("h4", null, "What P34 still needs"), h("ul", { class: "small" }, (p.missing || []).map(x => h("li", null, x)))),
      h("div", null, h("h4", null, "First data steps"), h("ul", { class: "small" }, (p.first_data_steps || []).map(x => h("li", null, x))))),
    h("div", { class: "row", style: { marginTop: "1rem" } }, h("button", { class: "btn primary", tip: "Create this business and start its robot — it asks you for your own history files first", onclick: busy(async e => {
      const btn = e.currentTarget;
      let mid = p.market_id;
      if (mid === "byom") mid = (await api("byom", { body: { name: p.byom_market_name || p.name, description: text } })).id;
      G.catalog = null;
      const b = await api("businesses", { body: { market_id: mid, name: p.name, door: "existing", intro: `${p.business_summary}\n\nIn the member's words:\n> ${text.replace(/\n/g, "\n> ")}`, params: p.params, start: true,
        steer: "This is the member's EXISTING business. Ask them for their own history files first (`hcb ask`, a checklist item), and build the menus from their real offers." } });
      btn._done = true;
      openCreatedBusiness(b.id);
    }) }, "Create this business"), h("span", { class: "small muted" }, "You can edit everything afterwards."))));
}

const TASK_STATES = ["tasks", "checklist", "businesses", "business", "menus", "portfolios", "trades", "schedule", "runs",
  "plan", "fits", "monitors"];
const TASK_FILTERS = ["open", "closed", "all"];
async function renderTasks(main, params = new URLSearchParams()) {
  const nav = PAGE.nav;
  const F = { status: TASK_FILTERS.includes(params.get("status")) ? params.get("status") : "open",
    q: (params.get("q") || "").trim(), bid: params.get("bid") || "" };
  const timeline = () => F.status === "open" && !F.q;
  const url = (limit, before) => {
    const p = new URLSearchParams({ status: F.status, limit: String(limit) });
    if (F.q) p.set("q", F.q);
    if (F.bid) p.set("bid", F.bid);
    if (before) p.set("before", String(before));
    return "tasks/history?" + p;
  };
  const planUrl = bid => "tasks/plan" + (bid ? `?bid=${encodeURIComponent(bid)}` : "");
  const sync = () => {
    const [path, qs] = location.hash.replace(/^#\/?/, "").split("?");
    const p = new URLSearchParams(qs || "");
    for (const [k, v] of [["status", F.status === "open" ? "" : F.status], ["q", F.q], ["bid", F.bid]]) { if (v) p.set(k, v); else p.delete(k); }
    const s = p.toString();
    history.replaceState(null, "", `#/${path}${s ? "?" + s : ""}`);
  };
  const bar = h("div"), legendBox = h("div"), goneBox = h("div"), foundBox = h("div"), list = h("div", { class: "tq-list" });
  const get = async limit => {
    try { return await api(url(limit)); }
    catch (e) {
      if (!F.bid || !(e && e.status === 404 && /unknown business/i.test(String(e.message || "")))) throw e;
      F.bid = ""; sync();
      const sel = bar.querySelector("select.tq-biz");
      if (sel) sel.value = "";
      const r = await api(url(limit)), said = (r.words || {}).business_gone;
      goneBox.replaceChildren(...(said ? [h("div", { class: "banner warn tq-gone", role: "status" }, said)] : []));
      return r;
    }
  };
  let PW = {}, P = { bid: null, plan: null, failed: false }, asking = null, again = false;
  const planNow = () => P.bid === F.bid ? { plan: P.plan, failed: P.failed } : { plan: null, loading: true };
  const readPlan = async () => {
    if (!timeline()) return;
    if (asking) { again = true; if (asking.bid !== F.bid) asking.abort.abort(); return; }
    do {
      again = false;
      const bid = F.bid, abort = new AbortController();
      asking = { bid, abort };
      const plan = await api(planUrl(bid), { signal: abort.signal }).catch(() => null);
      asking = null;
      if (stale(nav)) return;
      if (abort.signal.aborted || bid !== F.bid) { again = timeline(); continue; }
      P = { bid, plan, failed: !plan };
      if (plan && plan.words) PW = plan.words;
      if (timeline() && list.querySelector(".tl-sec")) T.drawPlan(list, { ...planNow(), words: PW, showBiz: true });
    } while (again);
  };
  const load = async limit => {
    const tl = timeline(), asked = F.bid;
    if (tl) readPlan();
    const r = await get(tl ? Math.max(limit, 200) : limit);
    if (tl && F.bid !== asked) readPlan();
    return { r, tl };
  };
  const [first, { taskItem, searchBar }, T] = await Promise.all([load(50), import("./business.js"), import("./tasks.js")]);
  if (stale(nav)) return;
  const W = first.r.words || {};
  main.appendChild(h("div", { class: "pagehead" }, h("div", null, h("h1", null, "Tasks"), h("p", { class: "sub" }, "What needs you now, what the robots are doing, and what comes next — across every business. A glowing card holds up its robot or a trade until you act."))));
  const older = h("button", { class: "btn sm ghost tq-older", tip: W.older_tip });
  main.append(bar, legendBox, goneBox, foundBox, list, h("div", { class: "row tq-more" }, older));
  let page = first.r, scrolled = null;
  let chain = Promise.resolve(), gen = 0;
  const serial = op => { const p = chain.then(op); chain = p.catch(() => {}); return p; };
  const reload = (focusSearch = false) => {
    const g = ++gen;
    goneBox.replaceChildren();
    sync(); drawBar();
    return serial(async () => {
      if (g !== gen || stale(nav)) return;
      let r;
      try { r = await load(50); } catch (e) { if (g === gen && !stale(nav)) failed(e); return; }
      if (stale(nav) || g !== gen) return;
      scrolled = null; fill(r); main.scrollTop = 0;
      if (focusSearch) { const i = bar.querySelector("input.tq-q"); if (i) i.focus({ preventScroll: true }); }
    });
  };
  const drawBar = () => {
    const chips = h("div", { class: "row tq-filters", role: "group" }, (W.filters || []).map(x => h("button", {
      class: "chip" + (x.status === F.status ? " on" : ""), tip: x.tip, "aria-pressed": x.status === F.status ? "true" : "false",
      onclick: () => { if (F.status !== x.status) { F.status = x.status; reload(); } } }, x.label)));
    const sel = h("select", { class: "tq-biz", title: W.business_tip || null, "aria-label": W.business_tip || null,
      onchange: () => { F.bid = sel.value; reload(); } },
    h("option", { value: "" }, W.business_all || ""), (W.businesses || []).map(x => h("option", { value: x.id, selected: x.id === F.bid || null }, x.label)));
    bar.replaceChildren(searchBar(W, F.q, nq => { F.q = nq; reload(true); }, [chips, sel]));
  };
  const fill = ({ r, tl }) => {
    if (r.words && r.words.businesses) W.businesses = r.words.businesses;
    if (r.plan_words) PW = r.plan_words;
    const f = r.found;
    foundBox.replaceChildren(...(f && f.text ? [h("div", { class: "banner " + (f.ok ? "info" : "warn") + " tq-found", role: "status" },
      h("div", { class: "grow" }, f.text), f.link ? h("a", { class: "btn sm", href: f.link.href }, f.link.label, " →") : null)] : []));
    legendBox.replaceChildren(...(tl ? [T.legend(PW)] : []));
    const saved = drafts(list);
    const card = t => taskItem(t, () => redraw(), true, false, { found: !!(f && f.ok && f.id === t.id) });
    if (tl) T.drawTimeline(list, { cards: [...(r.portfolios || []).map(p => T.portfolioCard(p, { showBiz: true })),
      ...T.urgentFirst(r.tasks.filter(t => !T.withAgent(t))).map(card)], agent: r.tasks.filter(T.withAgent).map(card), told: r.tasks.filter(T.onlySays).length, ...planNow(), words: PW, showBiz: true });
    else {
      const empty = F.q ? (f && f.text ? null : String(W.no_match || "").replace("{q}", F.q)) : (W.empty || {})[F.status];
      list.replaceChildren(...(r.tasks.length ? r.tasks.map(card) : empty ? [h("div", { class: "empty" }, empty)] : []));
    }
    list.classList.toggle("tl", !!tl);
    restoreDrafts(list, saved);
    page = r; drawOlder();
    const hit = f && f.ok ? list.querySelector(`details.task[data-tid="${f.id}"]`) : null;
    if (hit && scrolled !== f.id) { scrolled = f.id; hit.scrollIntoView({ block: "center" }); }
  };
  const drawOlder = () => { older.style.display = page.more ? "" : "none"; setText(older, String(W.older || "").replace("{n}", int(page.more || 0))); };
  older.onclick = busy(() => serial(async () => {
    const g = gen, before = page.before;
    if (!before) return;
    const r = await api(url(50, before));
    if (stale(nav) || g !== gen || page.before !== before) return;
    (list.querySelector(".s-needs .tl-items") || list).append(...r.tasks.map(t => taskItem(t, () => redraw(), true)));
    page = { ...r, found: page.found }; drawOlder();
  }));
  const redraw = redrawWhenFree(list, () => serial(async () => {
    const g = gen, n = list.querySelectorAll("details.task").length;
    let items;
    try { items = await load(Math.min(200, Math.max(50, n))); } catch { return; }
    if (!stale(nav) && g === gen) fill(items);
  }));
  const later = debounce(redraw, 700);
  G.view = { onState: ev => { if (TASK_STATES.includes(ev.text)) later(); } };
  lifecycle(list).every(120000, () => { if (!document.hidden && timeline()) later(); });
  drawBar();
  fill(first);
}

let VAULT_AFTER = null;
async function renderVault(main, params = new URLSearchParams()) {
  const nav = PAGE.nav;
  const ask = new URLSearchParams();
  const details = params.get("details");
  for (const k of ["add", "kind", "for", "task", "url", "replace"]) if (!details && params.get(k)) ask.set(k, params.get(k));
  const draftId = /^\d{1,12}$/.test(params.get("draft") || "") ? params.get("draft") : "";
  const [data, draft] = await Promise.all([api("vault" + (ask.toString() ? "?" + ask : "")),
    draftId ? api(`signin-drafts/${draftId}`).catch(err => { failed(err); return null; }) : null]);
  if (stale(nav)) return;
  const req = data.request || null;
  main.appendChild(h("div", { class: "pagehead" }, h("div", null, h("h1", null, (data.words && data.words.title) || "Passwords & Keys"),
    h("p", { class: "sub" }, (data.words && data.words.subtitle) || ""))));
  const detailsSlot = h("div", { class: "idn-slot" });
  if (details) main.appendChild(detailsSlot);
  const f = { name: h("input", { type: "text", placeholder: "e.g. ebay-api (the robot asks for it by this name)", "data-f": "name" }),
    kind: h("select", { tip: "What the entry holds: a login (username + password), an API key, a 2FA authenticator, a note or a checkout code" }, (data.kinds || [{ key: "login", label: "login" }, { key: "api_key", label: "API key" }, { key: "note", label: "note" }]).map(k => h("option", { value: k.key, title: k.tip || "" }, k.label))),
    username: h("input", { type: "text", autocomplete: "off", "data-f": "username" }), secret: h("input", { type: "password", autocomplete: "new-password", "data-f": "secret" }),
    url: h("input", { type: "text", placeholder: "https://…", "data-f": "url" }), notes: h("input", { type: "text", "data-f": "notes" }) };
  const U = data.usable_by || { label: "Usable by", all: "All businesses", options: [] };
  f.answers = h("input", { type: "text", autocomplete: "off", placeholder: U.answers_ph || "", "data-f": "answers_to" });
  const answersBox = h("div", { class: "field" }, h("label", null, U.answers_label || "Robots may also ask for it as"), f.answers,
    U.answers_hint ? h("div", { class: "hint" }, U.answers_hint) : null);
  const allBox = h("input", { type: "checkbox", "data-scope": "*" });
  const bizBoxes = (U.options || []).map(o => ({ id: o.id, box: h("input", { type: "checkbox", value: o.id, "data-scope": o.id }), o }));
  let keptIds = [];
  const bizList = h("div", { class: "vault-scope-list" }, bizBoxes.map(x => h("label", { class: "vault-check" }, x.box,
    h("span", null, x.o.label, x.o.note ? h("span", { class: "muted" }, ` (${x.o.note})`) : null))));
  const MB = data.mailbox || { labels: {}, presets: [], gmail_ready: false };
  const ML = MB.labels || {};
  const presets = MB.presets || [];
  const mbSourceOpts = [h("option", { value: "imap" }, ML.source_imap || ""), h("option", { value: "hyperc_gmail" }, ML.source_gmail || "")];
  const mb = {
    source: h("select", { "data-mb": "source" }, mbSourceOpts),
    preset: h("select", { "data-mb": "preset" }, presets.map(p => h("option", { value: p.key }, p.label))),
    host: h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-mb": "host" }),
    port: h("input", { type: "number", min: "1", max: "65535", "data-mb": "port" }),
    security: h("select", { "data-mb": "security" }, h("option", { value: "tls" }, ML.security_tls || ""), h("option", { value: "starttls" }, ML.security_starttls || "")),
    folder: h("input", { type: "text", autocomplete: "off", placeholder: "INBOX", "data-mb": "folder" }),
    authserv: h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-mb": "authserv_id", tip: ML.authserv_tip || "" }),
    smtp: h("input", { type: "text", autocomplete: "off", spellcheck: "false", placeholder: "smtp.example.com:587", "data-mb": "smtp", tip: ML.smtp_tip || "" }),
  };
  const mbHow = h("div", { class: "hint vault-mb-how" });
  const mbField = (label, input, extra, cls) => h("div", { class: "field" + (cls ? " " + cls : "") }, h("label", null, label || ""), input, extra || null);
  const mbBox = {
    source: mbField(ML.source, mb.source), preset: mbField(ML.preset, mb.preset, mbHow), host: mbField(ML.server, mb.host, null, "vault-mb-server"),
    port: mbField(ML.port, mb.port), security: mbField(ML.security, mb.security), folder: mbField(ML.folder, mb.folder),
    authserv: mbField(ML.authserv_id, mb.authserv, ML.authserv_tip ? h("div", { class: "hint" }, ML.authserv_tip) : null),
    smtp: mbField(ML.smtp, mb.smtp, ML.smtp_tip ? h("div", { class: "hint" }, ML.smtp_tip) : null),
  };
  const mbTestOut = h("div", { class: "hint", role: "status", "data-mb": "test-out" });
  const mbTest = h("button", { class: "btn sm ghost", type: "button", tip: ML.test_tip || "", "data-mb": "test" }, ML.test || "");
  const mbRow = h("div", { class: "grid g3 vault-mailbox" }, Object.values(mbBox), h("div", { class: "field vault-mb-test" }, mbTest, mbTestOut));
  const presetOf = key => presets.find(p => p.key === key) || null;
  const syncPreset = () => {
    const p = presetOf(mb.preset.value);
    mbHow.replaceChildren(...(p && p.how ? [p.how, ...(p.link && safeUrl(p.link) ? [" ", h("a", { href: safeUrl(p.link), target: "_blank", rel: "noopener noreferrer" }, "↗")] : [])] : []));
    mbBox.authserv.hidden = mbBox.smtp.hidden = !(p && p.key === "other");
  };
  const usePreset = () => {
    const p = presetOf(mb.preset.value);
    if (!p) return;
    mb.host.value = p.host || ""; mb.port.value = String(p.port || 993); mb.security.value = p.security || "tls"; mb.authserv.value = p.authserv_id || "";
    syncPreset();
  };
  mb.preset.addEventListener("change", usePreset);
  mb.host.addEventListener("input", () => {
    const p = presets.find(x => x.host && x.host === mb.host.value.trim().toLowerCase());
    if (p && mb.preset.value !== p.key) { mb.preset.value = p.key; mb.authserv.value = p.authserv_id || ""; }
    else if (!p && mb.preset.value !== "other" && presetOf("other")) { mb.preset.value = "other"; mb.authserv.value = ""; }
    syncPreset();
  });
  const fillMailbox = spec => {
    const s = spec || {};
    const gm = s.source === "hyperc_gmail";
    mbSourceOpts[1].hidden = mbSourceOpts[1].disabled = !(MB.gmail_ready || gm);
    mb.source.value = gm ? "hyperc_gmail" : "imap";
    const p = s.host ? (presets.find(x => x.host && x.host === s.host) || presetOf("other")) : presets[0];
    if (p) mb.preset.value = p.key;
    if (s.host) { mb.host.value = s.host; mb.port.value = String(s.port || 993); mb.security.value = s.security || "tls"; mb.authserv.value = s.authserv_id || ""; }
    else usePreset();
    mb.smtp.value = s.smtp || "";
    mb.folder.value = s.folder && s.folder !== "INBOX" ? s.folder : "";
    syncPreset();
  };
  const mbSpec = () => mb.source.value === "hyperc_gmail" ? { source: "hyperc_gmail" } : {
    source: "imap", host: mb.host.value.trim(), port: mb.port.value.trim() || 993, security: mb.security.value,
    folder: mb.folder.value.trim() || "INBOX", authserv_id: mb.authserv.value.trim(),
    ...(mb.preset.value === "other" && mb.smtp.value.trim() ? { smtp: mb.smtp.value.trim() } : {}) };
  const PH = data.phone || { labels: {}, ways: [], mailboxes: [], asks: [], names: [] };
  const ph = phoneForm({ P: PH, onTested: async () => {
    if (stale(nav) || !editing) return;
    const name = editing.name;
    if (await backToTask(params.get("task"), "phone", () => !stale(nav)) === true || stale(nav)) return;
    VAULT_AFTER = { name, kind: "phone", test: "" };
    route();
  } });
  const allWarn = h("div", { class: "hint vault-all-warn" }, h("span", { class: "gold" }, MB.scope_all_warn || ""));
  const syncAll = () => { bizList.hidden = allBox.checked; allWarn.hidden = !(allBox.checked && f.kind.value === "mailbox"); };
  allBox.addEventListener("change", syncAll);
  const scopeBox = h("fieldset", { class: "field vault-scope", tip: U.tip || "" }, h("legend", null, U.label || "Usable by"),
    h("label", { class: "vault-check" }, allBox, h("span", null, U.all, U.all_hint ? h("span", { class: "muted" }, ` — ${U.all_hint}`) : null)), allWarn, bizList);
  const setScope = (scope, none = false) => {
    const ids = (Array.isArray(scope) ? scope : String(scope || "*").split(",")).map(x => String(x).trim()).filter(x => x && x !== "*");
    allBox.checked = !ids.length && !none;
    for (const x of bizBoxes) x.box.checked = ids.includes(x.id);
    keptIds = ids.filter(id => !bizBoxes.some(x => x.id === id));
    syncAll();
  };
  const scopeValue = () => allBox.checked ? "*" : [...bizBoxes.filter(x => x.box.checked).map(x => x.id), ...keptIds];
  setScope("*");
  const fillOwn = own => {
    f.name.value = own.name; f.kind.value = own.kind || req.kind; setScope([own.scope]);
    f.answers.value = (own.answers_to || []).join(", ");
    f.username.value = f.notes.value = f.secret.value = "";
    f.url.value = safeUrl(own.url) ? own.url : (safeUrl(req.url) ? req.url : "");
  };
  if (req) {
    const e = req.entry;
    if (req.own) fillOwn(req.own);
    else if (req.edit === false) f.kind.value = req.kind;
    else {
      f.name.value = req.name;
      f.kind.value = (e && !e.app_kept && e.kind) || req.kind;
      setScope(e ? e.scope : (req.business_id || "*"));
      if (e) { f.username.value = e.username || ""; f.url.value = e.url || ""; f.notes.value = e.notes || ""; f.answers.value = (e.answers_to || []).join(", "); }
      else if (safeUrl(req.url) && !["mailbox", "phone"].includes(f.kind.value)) f.url.value = req.url;
    }
  }
  const mailboxScope = () => setScope(req && req.business_id ? [req.business_id] : [], true);
  fillMailbox(req && req.entry && req.entry.kind === "mailbox" ? req.entry.spec : null);
  if (req && f.kind.value === "mailbox" && !(req.entry && req.entry.kind === "mailbox") && !req.own) mailboxScope();
  ph.set(req && req.entry && req.entry.kind === "phone" ? data.entries.find(x => x.name === req.entry.name) || null : null);
  if (req && f.kind.value === "phone" && !(req.entry && req.entry.kind === "phone") && !req.own) mailboxScope();
  function reqChoices() {
    if (!req || !(req.same || req.own || req.use)) return null;
    const useSel = req.use ? h("select", { "aria-label": req.use.label }, req.use.options.map(o => h("option", { value: o.name }, o.label))) : null;
    const usable = (name, alias) => busy(async () => {
      const r = await api(`vault/${encodeURIComponent(name)}/usable`, { body: { business_id: req.business_id, ...(alias ? { alias } : {}) } });
      toast(r.said || "Done", "success"); route();
    });
    return h("div", { class: "row small vault-req-actions", style: { marginTop: ".5rem", gap: ".6rem", flexWrap: "wrap" } },
      req.same ? h("button", { class: "btn sm", tip: req.same.tip, "data-req": "same", onclick: usable(req.same.name) }, req.same.label) : null,
      req.own ? h("button", { class: "btn sm ghost", tip: req.own.tip, "data-req": "own", onclick: () => { editEntry(null); fillOwn(req.own); syncKind(); f.secret.focus(); } }, req.own.label) : null,
      useSel ? h("span", { class: "row", style: { gap: ".4rem" } }, h("span", { class: "dim" }, req.use.label), useSel,
        h("button", { class: "btn sm ghost", tip: req.use.tip, "data-req": "use", onclick: ev => usable(useSel.value, req.asked)(ev) }, req.use.button)) : null);
  }
  if (req) {
    const signup = req.signup && safeUrl(req.signup.url), back = req.back && safeUrl(req.back.url, { hash: true }),
      self = req.browser && safeUrl(req.browser.url, { hash: true });
    main.appendChild(h("div", { class: "banner " + (req.state === "saved" ? "success" : "info"), id: "vaultreq" }, h("div", { class: "grow" },
      h("div", null, req.banner),
      req.why ? h("div", { class: "small dim", style: { marginTop: ".3rem" } }, "“", req.why, "”") : null,
      req.how && req.how.text ? h("div", { class: "small dim vault-req-how", style: { marginTop: ".3rem" } }, req.how.text,
        req.how.link && safeUrl(req.how.link) ? [" ", h("a", { href: safeUrl(req.how.link), target: "_blank", rel: "noopener noreferrer" }, "↗")] : null) : null,
      signup || back || self ? h("div", { class: "row small", style: { marginTop: ".4rem", gap: "1rem", flexWrap: "wrap" } },
        signup ? h("a", { href: signup, target: "_blank", rel: "noopener noreferrer" }, req.signup.title, " ↗") : null,
        self ? h("a", { href: self, tip: req.browser.tip }, req.browser.label, " →") : null,
        back ? h("a", { href: back }, req.back.label, " →") : null) : null,
      reqChoices())));
  }
  const ADD_TITLE = "Add or update an entry", formTitle = h("h3", null, ADD_TITLE);
  const keepHint = h("div", { class: "hint" }, "Leave it empty to keep the saved one");
  const nameHint = h("div", { class: "hint gold" });
  const cancel = h("button", { class: "btn ghost", type: "button", tip: "Stop editing — the form adds a new entry again", onclick: () => editEntry(null) }, "Cancel");
  keepHint.hidden = nameHint.hidden = cancel.hidden = true;
  const totpHint = h("div", { class: "hint" }, "Paste the site's Base32 master / setup key or otpauth://totp setup link. Text keys use 6 digits every 30 seconds (SHA1); setup links keep their own settings. Agents receive current digits only.");
  const qrStatus = h("div", { class: "hint", role: "status" });
  const qrFile = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", "aria-label": "Import QR image" });
  const qrBox = h("div", { class: "field" }, h("label", null, "Import QR image"), qrFile,
    h("div", { class: "hint" }, "Choose a QR screenshot (PNG, JPEG or WebP, up to 8 MB). Recognition stays in your browser. Review the name, then Save."), qrStatus);
  let qrVersion = 0, qrReading = false;
  qrFile.addEventListener("change", async () => {
    const file = qrFile.files[0], version = ++qrVersion;
    qrReading = true; f.secret.value = "";
    qrStatus.textContent = "Reading QR image…";
    try {
      const { readAuthenticatorQR } = await import("./authenticator.js");
      const result = await readAuthenticatorQR(file);
      if (version !== qrVersion || !qrBox.isConnected) return;
      f.secret.value = result.value;
      if (!f.name.value.trim()) f.name.value = result.label;
      qrStatus.textContent = "Authenticator QR recognized. Save to add it to the vault.";
    } catch (e) {
      if (version === qrVersion) qrStatus.textContent = e.message || "Could not read that QR image. Paste the setup key instead.";
    } finally { if (version === qrVersion) { qrFile.value = ""; qrReading = false; } }
  });
  const lab = { url: h("label", null, "URL"), username: h("label", null, "Username / login"), secret: h("label", null, "Password / key / secret") };
  const box = (l, i, hint, cls) => h("div", { class: cls ? `field ${cls}` : "field" }, l, i, hint || null);
  const fieldBox = { name: box(h("label", null, "Name"), f.name, nameHint), kind: box(h("label", null, "Kind"), f.kind),
    url: box(lab.url, f.url, null, "vault-url"), username: box(lab.username, f.username, null, "vault-user"),
    secret: box(lab.secret, f.secret, h("div", null, keepHint, totpHint), "vault-pass") };
  const syncSource = () => {
    const mbox = f.kind.value === "mailbox", gm = mbox && mb.source.value === "hyperc_gmail";
    for (const k of ["preset", "host", "port", "security", "folder"]) mbBox[k].hidden = gm;
    if (!gm) syncPreset();
    mbBox.authserv.hidden = mbBox.smtp.hidden = gm || !(presetOf(mb.preset.value) || {}).key || mb.preset.value !== "other";
    fieldBox.username.hidden = fieldBox.secret.hidden = gm;
    mbTest.parentElement && (mbTest.parentElement.hidden = !(mbox && editing && editing.kind === "mailbox"));
  };
  mb.source.addEventListener("change", syncSource);
  const SK = (data.kinds || []).find(k => k.key === "signin") || null;
  let dirtyOn = false;
  const steps = SK ? stepsEditor({ K: SK, entries: data.entries,
    recipe: () => ({ name: f.name.value, url: f.url.value, scope: scopeValue() }),
    newEntry: (kind, c) => newEntryDialog({ kind, n: c.n, name: c.name, url: c.url, scope: scopeValue(),
      forBid: (req && req.business_id) || "", K: SK, kinds: data.kinds, mailbox: MB, phone: PH, usable: U, entries: data.entries }),
    onChange: () => { if (dirtyOn) syncDirty(); } }) : null;
  f.steps = steps ? steps.el : null;
  const verifySlots = new Map();
  const verifyLabel = v => v && v.label ? h("div", { class: "tiny vault-verify-label " + ({ ok: "pos", failed: "gold", new_step: "gold" }[v.status] || "muted"),
    "data-verify": v.status || "", title: v.words || "" }, v.label) : null;
  const testDone = r => {
    const e = data.entries.find(x => x.name === r.recipe && x.kind === "signin");
    if (e && e.verify) Object.assign(e.verify, { label: r.label || "", status: r.shown || "", words: r.words || "", business_id: r.business_id || "", run: null });
    const slot = verifySlots.get(r.recipe);
    if (slot) slot.replaceChildren(...[verifyLabel({ label: r.label, status: r.shown, words: r.words })].filter(Boolean));
  };
  const tp = steps ? testPanel({ W: data.verify, onDone: testDone }) : null;
  const testFor = () => (draft && draft.business_id) || (req && req.business_id) || "";
  const savedSignin = e => e && e.kind === "signin" ? (data.entries.find(x => x.name === e.name && x.kind === "signin") || null) : null;
  let stepsBase = null;
  const formMark = () => JSON.stringify([steps.value(), f.url.value.trim()]);
  const syncDirty = () => { if (tp) tp.dirty(stepsBase !== null && f.kind.value === "signin" && formMark() !== stepsBase); };
  const markClean = () => { stepsBase = tp && tp.entry() ? formMark() : null; syncDirty(); };
  if (steps) {
    dirtyOn = true;
    steps.el.addEventListener("input", syncDirty);
    steps.el.addEventListener("change", syncDirty);
    f.url.addEventListener("input", syncDirty);
  }
  if (steps) f.url.addEventListener("change", () => { if (f.kind.value === "signin") steps.refresh(); syncDirty(); });
  if (steps && f.kind.value === "signin") steps.set(req && req.entry && req.entry.kind === "signin" ? ((req.entry.spec || {}).steps || []) : [{ type: "credentials" }]);
  if (tp && req && !req.own && req.edit !== false && req.entry && req.entry.kind === "signin") { tp.show(savedSignin(req.entry), { forBid: testFor() }); markClean(); }
  const syncKind = () => {
    const on = f.kind.value === "totp", mbox = f.kind.value === "mailbox", sig = f.kind.value === "signin", tel = f.kind.value === "phone";
    qrBox.hidden = totpHint.hidden = !on;
    answersBox.hidden = f.kind.value === "code";
    const L = ((data.kinds || []).find(k => k.key === f.kind.value) || {}).labels || {};
    setText(lab.url, L.url || "URL"); setText(lab.username, L.username || "Username / login"); setText(lab.secret, L.secret || "Password / key / secret");
    mbRow.hidden = !mbox;
    fieldBox.url.hidden = mbox || tel;
    if (mbox || tel) f.url.value = "";
    fieldBox.username.hidden = fieldBox.secret.hidden = false;
    mbTestOut.textContent = "";
    syncSource();
    if (sig) { fieldBox.username.hidden = fieldBox.secret.hidden = true; keepHint.hidden = true; }
    if (tel) { fieldBox.secret.hidden = true; keepHint.hidden = true; }
    f.username.placeholder = tel ? PH.labels.number_tip || "" : "";
    ph.el.hidden = !tel;
    if (steps) steps.el.hidden = !sig;
    if (tp) tp.el.hidden = !(sig && tp.entry());
    syncAll();
    ++qrVersion; qrReading = false; qrFile.value = ""; qrStatus.textContent = "";
  };
  let kindWas = f.kind.value;
  f.kind.addEventListener("change", () => {
    f.secret.value = "";
    if (f.kind.value === "mailbox" && !editing) { fillMailbox(null); mailboxScope(); }
    else if (f.kind.value === "phone" && !editing) { ph.set(null); mailboxScope(); }
    else if (["mailbox", "phone"].includes(kindWas) && !editing) setScope(req && req.business_id ? [req.business_id] : "*");
    if (steps && f.kind.value === "signin" && !steps.count()) steps.set([{ type: "credentials" }]);
    kindWas = f.kind.value;
    syncKind();
  });
  let editing = null;
  syncKind();
  const editEntry = e => {
    editing = e;
    nameHint.hidden = true;
    f.name.readOnly = !!e;
    f.secret.value = "";
    cancel.hidden = !e;
    keepHint.hidden = !(e && e.has_secret);
    f.secret.placeholder = e && e.has_secret ? "unchanged" : "";
    setText(formTitle, e ? `Edit “${e.name}”` : ADD_TITLE);
    if (e) applyTip(f.name, "The name stays: the robots ask for the entry by it (to rename it, save it under the new name and delete this one)");
    else { delete f.name.dataset.tip; f.name.removeAttribute("title"); }
    f.name.value = e ? e.name : "";
    f.kind.value = e ? (e.app_kept ? "api_key" : e.kind) : "login";
    setScope(e ? (e.scope || "*") : "*");
    f.answers.value = e ? (e.answers_to || []).join(", ") : "";
    f.username.value = e ? e.username || "" : "";
    f.url.value = e ? e.url || "" : "";
    f.notes.value = e ? e.notes || "" : "";
    fillMailbox(e && e.kind === "mailbox" ? e.spec : null);
    ph.set(e && e.kind === "phone" ? e : null);
    if (steps) steps.set(e && e.kind === "signin" ? ((e.spec || {}).steps || []) : []);
    if (tp) { tp.show(savedSignin(e), { forBid: testFor() }); markClean(); }
    kindWas = f.kind.value;
    syncKind();
    if (e) {
      formCard.scrollIntoView({ block: "start", behavior: "smooth" });
      if (e.kind === "signin" && steps) steps.focus();
      else (["code", "totp"].includes(e.kind) ? f.secret : e.kind === "mailbox" && !(e.spec || {}).host ? mb.source : f.username).focus({ preventScroll: true });
    }
  };
  mbTest.addEventListener("click", busy(async () => {
    if (!editing || editing.kind !== "mailbox") return;
    setText(mbTestOut, "");
    const r = await api(`vault/${encodeURIComponent(editing.name)}/mailbox-test`, { body: {} });
    if (stale(nav) || !mbTestOut.isConnected) return;
    mbTestOut.replaceChildren(h("span", { class: r && r.ok ? "pos" : "gold" }, (r && r.words) || ""));
  }));
  f.name.addEventListener("input", () => {
    const e = !editing && data.entries.find(x => x.name === f.name.value.trim());
    nameHint.replaceChildren(...(e ? [`“${e.name}” is saved already — Save replaces it, and an empty field erases what it has. `,
      h("a", { href: "#", onclick: ev => { ev.preventDefault(); editEntry(e); } }, "Edit it instead")] : []));
    nameHint.hidden = !e;
  });
  const formCard = h("div", { class: "card vault-form" }, formTitle,
    h("div", { class: "grid g3 vault-fields" }, fieldBox.name, fieldBox.kind, fieldBox.url, fieldBox.username, fieldBox.secret),
    mbRow, ph.el, f.steps, tp ? tp.el : null,
    h("div", { class: "field" }, h("label", null, "Notes for the robot"), f.notes),
    answersBox, scopeBox,
    qrBox,
    h("div", { class: "row" },
      h("button", { class: "btn primary", tip: "Store the entry encrypted on this machine (an entry with the same name is replaced; a password left empty keeps the saved one)", onclick: busy(async () => {
        if (qrReading) { toast("Wait for QR recognition before saving.", "info"); return; }
        const scope = scopeValue();
        if (Array.isArray(scope) && !scope.length) { toast(U.none || "Tick at least one business, or All businesses.", "info"); return; }
        const mbox = f.kind.value === "mailbox", gm = mbox && mb.source.value === "hyperc_gmail", sig = f.kind.value === "signin" && !!steps, tel = f.kind.value === "phone";
        const own = draft ? [draft.name, draft.replaces].filter(Boolean) : [];
        const ofDraft = sig && draft && draft.status === "open" && (!own.length || own.includes(f.name.value.trim()))
          && (!editing || editing.name === draft.replaces);
        const r = await api("vault", { body: { name: f.name.value, kind: f.kind.value, username: gm || sig ? "" : f.username.value, secret: gm || sig || tel ? "" : f.secret.value, url: mbox || tel ? "" : f.url.value, notes: f.notes.value, scope, answers_to: f.kind.value === "code" ? "" : f.answers.value, ...(mbox ? { spec: mbSpec() } : {}), ...(tel ? { spec: ph.spec() } : {}),
          ...(sig ? { spec: { steps: steps.value() }, ...(ofDraft ? { draft: draft.id } : {}) } : {}) } });
        if (ofDraft && /[?&]draft=/.test(location.hash))
          history.replaceState(null, "", location.pathname + location.search + location.hash.replace(/([?&])draft=[^&]*(&|$)/, (m, a, b) => b ? a : ""));
        if (!params.get("task") && /[?&]replace=/.test(location.hash))
          history.replaceState(null, "", location.pathname + location.search + location.hash.replace(/([?&])replace=[^&]*(&|$)/, (m, a, b) => b ? a : ""));
        const back = r && r.name ? await backToTask(params.get("task"), f.kind.value, () => !stale(nav)) : "";
        if (back === true) return;
        if (stale(nav)) { toast(r.said || "Saved", "success"); return; }
        if ((sig || mbox || (tel && !ph.spec().manual)) && r && r.name)
          VAULT_AFTER = { name: r.name, kind: sig ? "signin" : tel ? "phone" : "mailbox", test: ofDraft ? (draft.business_id || "") : "" };
        toast(back || r.said || "Saved", back ? "error" : "success", back ? 8000 : undefined); route();
      }) }, "Save"), cancel));
  main.appendChild(formCard);
  if (draft && steps) {
    const SW = SK.form || {};
    if (draft.status !== "open") {
      const gone = (draft.words && draft.words.gone) || "";
      const rb = main.querySelector("#vaultreq");
      if (rb) { rb.className = "banner info"; rb.replaceChildren(h("div", { class: "grow" }, h("div", { "data-req": "gone" }, gone))); }
      steps.set(steps.value(), { text: gone });
    } else {
      const was = draft.replaces ? (data.entries.find(x => x.name === draft.replaces && x.kind === "signin") || draft.recipe) : null;
      if (was) editEntry(was);
      else {
        f.kind.value = kindWas = "signin";
        if (!f.name.value.trim() && draft.name) f.name.value = draft.name;
        if (safeUrl(draft.url) && (!f.url.value.trim() || !(req && req.entry))) f.url.value = draft.url;
        syncKind();
      }
      steps.set(draft.steps || [], { text: was ? String(SW.draft_replace || "").replace("{name}", was.name) : SW.draft });
    }
  }
  if (req && req.state !== "saved") {
    const field = f.kind.value === "signin" && steps ? null : req.focus === "username" ? f.username : req.focus === "server" && f.kind.value === "mailbox" ? mb.preset : f.secret;
    requestAnimationFrame(() => {
      if (stale(nav)) return;
      if (!field) { if (steps && steps.el.isConnected) { steps.focus(); steps.el.scrollIntoView({ block: "center" }); } return; }
      if (field.isConnected) { field.focus(); field.scrollIntoView({ block: "center" }); }
    });
  }
  const after = VAULT_AFTER;
  VAULT_AFTER = null;
  const afterKind = after ? (after.kind || "signin") : "";
  const afterEntry = after && (tp || afterKind !== "signin")
    ? data.entries.find(x => x.name === after.name && x.kind === afterKind) : null;
  if (afterEntry) {
    editEntry(afterEntry);
    if (after.test && tp && afterKind === "signin") tp.start(after.test);
  }
  const tbl = h("table", { class: "t" }, h("tr", null, ["Name", "Kind", "Username", "URL", "Usable by", "Last used", ""].map(x => h("th", null, x))));
  const kindLabel = Object.fromEntries((data.kinds || []).map(k => [k.key, k.label]));
  for (const e of data.entries) {
    tbl.appendChild(h("tr", null, h("td", null, h("b", null, e.name), e.server ? h("div", { class: "tiny muted vault-server" }, e.server) : null,
      e.steps_label ? h("div", { class: "tiny muted vault-steps-label" }, e.steps_label) : null,
      e.steps_warn ? h("div", { class: "tiny gold vault-steps-warn" }, e.steps_warn) : null,
      e.kind === "signin" ? (() => { const s = h("div", { class: "vault-verify-slot" }, verifyLabel(e.verify)); verifySlots.set(e.name, s); return s; })() : null,
      e.kind === "phone" ? askRow(e.name, PH, () => route()) : null,
      e.answers_label ? h("div", { class: "tiny muted" }, e.answers_label) : null), h("td", null, kindLabel[e.kind] || e.kind), h("td", null, e.username),
      h("td", { class: "small" }, safeUrl(e.url) ? h("a", { href: safeUrl(e.url), target: "_blank", rel: "noopener noreferrer" }, e.url) : e.url || ""),
      h("td", { class: "small" }, e.usable_by || (e.scope === "*" ? "all" : e.scope)), h("td", { class: "small" }, ago(e.last_used_at)),
      h("td", null, h("div", { class: "row" },
        h("button", { class: "btn sm", tip: "Change this entry — its username, password, URL, notes or who may use it (a password left empty stays as it is)", "data-edit": e.name, onclick: () => editEntry(e) }, "Edit"),
        tp && e.kind === "signin" && e.verify && (e.verify.ready || []).length ? h("button", { class: "btn sm ghost", type: "button",
          "data-test": e.name, tip: (data.verify || {}).verify_test_tip || "", onclick: () => { editEntry(e); tp.focus(); } }, (data.verify || {}).verify_test_link || "") : null,
        e.has_secret && e.kind !== "mailbox" ? h("button", { class: "btn sm ghost", tip: e.kind === "totp" ? "Generate current authenticator digits (the read is logged)" : "Show the stored secret on screen (the read is logged)", onclick: busy(async ev => {
          const btn = ev.currentTarget, requestedAt = performance.now();
          const r = await api(`vault/${encodeURIComponent(e.name)}/reveal`, { body: {} });
          if (stale(nav) || !btn.isConnected) return;
          if (e.kind !== "totp") { btn.replaceWith(h("code", null, r.secret)); return; }
          btn.parentElement.querySelector(".totp-code")?.remove();
          const shown = h("span", { class: "totp-code", role: "status", style: { fontVariantNumeric: "tabular-nums" } }, h("code", null, r.secret));
          const left = h("span", { class: "small muted" }); shown.appendChild(left); btn.after(shown);
          const deadline = requestedAt + r.valid_for * 1000;
          const tick = () => {
            const remaining = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
            if (!remaining) { shown.textContent = "Expired — generate a new code"; clearInterval(timer); }
            else left.textContent = ` · ${remaining}s`;
          };
          const timer = setInterval(() => { if (!shown.isConnected) clearInterval(timer); else tick(); }, 250); tick();
        }) }, e.kind === "totp" ? "Generate code" : "Reveal") : null,
        h("button", { class: "btn sm danger", tip: "Delete this entry — robots can no longer use it; asks to confirm", onclick: busy(async () => { if (await confirmAction({ title: `Delete “${e.name}”?`, extra: e.delete_note ? h("p", { class: "dim" }, e.delete_note) : null, okText: "Delete", okTip: "Delete the entry for good", danger: true, steer: false })) { const r = await api(`vault/${encodeURIComponent(e.name)}`, { method: "DELETE" }); if (r && r.said) toast(r.said, "info"); route(); } }) }, "Delete")))));
  }
  if (data.connections) {
    const keptSlot = main.appendChild(h("div", { class: "cn-slot" }));
    import("./connections.js").then(m => m.connectionsCard(keptSlot, data.connections, params, nav, route)).catch(() => {  });
  }
  main.appendChild(h("div", { class: "card" }, h("h3", null, "Entries"), data.entries.length ? h("div", { class: "tablewrap vault-tbl" }, tbl) : h("p", { class: "muted" }, "No entries yet. Robots add a checklist item when they need one.")));
  if (!details) main.appendChild(detailsSlot);
  main.appendChild(h("div", { class: "card" }, h("h3", null, "Access log"),
    data.audit.length ? h("table", { class: "t" }, h("tr", null, ["When", "Entry", "Action", "Business", "Run"].map(x => h("th", null, x))),
      data.audit.map(a => h("tr", null, h("td", { class: "small" }, when(a.ts)), h("td", null, a.entry_label || a.name), h("td", null, a.action), h("td", { class: "small" }, (G.businesses.find(b => b.id === a.business_id) || {}).name || a.business_id || ""), h("td", { class: "small" }, a.run_id ? h("a", { href: "#", title: "Open that robot run in the console", onclick: e => { e.preventDefault(); openRun(a.run_id); } }, "open") : "")))) : h("p", { class: "muted" }, "No reads yet.")));
  if (/^[0-9a-f]{8,64}$/.test(params.get("text") || "")) openAsk(params.get("text"), PH, () => route());
  import("./groupvault.js").then(m => m.decorateVault(main, data, nav)).catch(() => {});
  import("./identity.js").then(m => m.detailsCard(detailsSlot, params, nav)).catch(err => { if (details) failed(err); });
}

function attestationCard(a) {
  const since = h("div", { class: "tiny muted", style: { marginTop: ".35rem" } });
  const showSince = x => setText(since, x.since_label ? `${x.since_label} ${when(x.at)}` : "");
  const el = sw(a.label, a.on, async v => {
    if (v && !(await confirmAction({ title: a.confirm.title, text: a.confirm.text, okText: a.confirm.ok, okTip: a.confirm.ok_tip, steer: false }))) {
      input.checked = false;
      return;
    }
    input.disabled = true;
    try {
      const r = await api("settings", { body: { [a.key]: v } });
      const now = (r.attestations || []).find(x => x.key === a.key);
      input.checked = now ? !!now.on : v;
      if (now) { showSince(now); toast(now.saved, "success"); }
    } catch (e) {
      input.checked = !v;
      toast(e.message, "error");
    } finally {
      input.disabled = false;
    }
  }, a.tip);
  const input = el.querySelector("input");
  showSince(a);
  return h("div", { class: "card" }, h("h3", null, a.title), el,
    h("p", { class: "tiny muted", style: { marginTop: ".5rem" } }, a.note), since);
}

function planLimitsCard(p, t) {
  if (!p || !p.show) return null;
  t = t || {};
  const meters = [paceMeter(t.robots, { cls: "lg" }), fitsMeter(t.fits, { lg: true }), dataMeter(t.data, { cls: "lg" })].filter(Boolean);
  const inv = invitesButton(p.invites || t.invites);
  return h("div", { class: "card planlimits" },
    h("h3", null, p.title),
    p.plan ? h("div", { class: "pl-plan" }, p.plan) : null,
    meters.length ? h("div", { class: "pl-meters", "aria-label": p.meters }, ...meters) : null,
    (p.lines || []).length ? h("ul", { class: "pl-lines small" }, p.lines.map(l => h("li", null, l))) : null,
    inv ? h("div", { class: "row pl-inv" }, inv) : null,
    p.note ? h("p", { class: "tiny muted pl-note" }, p.note) : null);
}

function improvementsCard(s, save) {
  const w = s.improvements;
  const daily = h("input", { type: "number", min: 0, max: 50, step: 1, value: s[w.daily.key], onchange: () => save({ [w.daily.key]: +daily.value }) });
  applyTip(daily, w.daily.tip);
  return h("div", { class: "card" }, h("h3", null, w.title),
    sw(w.send.label, s[w.send.key], v => save({ [w.send.key]: v }), w.send.tip),
    h("div", { class: "field", style: { marginTop: ".8rem", maxWidth: "24rem" } }, h("label", { tip: w.daily.tip }, w.daily.label), daily,
      h("div", { class: "hint" }, w.daily.hint)),
    h("p", { class: "tiny muted", style: { marginTop: ".4rem" } }, w.note));
}

function browserCard(w) {
  const card = h("div", { class: "card bb-settings", id: "set-browser" });
  const draw = v => {
    const save = async patch => {
      try { const r = await api("settings", { body: patch }); toast("Saved", "success"); if (r && r.browser) draw(r.browser); }
      catch (e) { toast(e.message, "error"); draw(v); }
    };
    const field = (spec, input) => {
      if (spec.tip) applyTip(input, spec.tip);
      return h("div", { class: "field" }, h("label", { tip: spec.tip || null }, spec.label), input);
    };
    const pick = spec => h("select", { "aria-label": spec.label, onchange: e => save({ [spec.key]: e.target.value }) },
      (spec.options || []).map(o => h("option", { value: o.value, selected: o.value === spec.value || null }, o.label)));
    const m = v.minutes;
    const mins = h("input", { type: "number", min: m.min, max: m.max, step: 1, value: m.value, "aria-label": m.label, onchange: () => save({ [m.key]: +mins.value }) });
    const k = h("input", { type: "password", placeholder: v.key.placeholder, autocomplete: "off", "aria-label": v.key.label });
    const why = (v.backend.value === "cloud" && v.cooldown_words) || v.next_why_words;
    card.replaceChildren(...[h("h3", null, v.title),
      v.intro ? h("p", { class: "small dim" }, v.intro) : null,
      h("p", { class: "small bb-status", role: "status", style: { overflowWrap: "anywhere" } }, v.line, why ? h("span", { class: "muted" }, ` · ${why}`) : null),
      h("div", { class: "grid g3" }, field(v.backend, pick(v.backend)), field(v.proxy, pick(v.proxy)),
        v.country ? field(v.country, pick(v.country)) : null, field(m, mins)),
      h("div", { class: "bb-captchas", style: { margin: ".3rem 0 .8rem" } }, sw(v.captchas.label, !!v.captchas.value, x => save({ [v.captchas.key]: x }), v.captchas.tip)),
      h("div", { class: "field" }, h("label", { tip: v.key.tip || null }, v.key.label),
        h("div", { class: "row" }, h("div", { class: "grow" }, k),
          h("button", { class: "btn sm", tip: v.key.save_tip || v.key.tip, onclick: busy(async () => {
            const r = await api("settings/browser-use", { body: { key: k.value } });
            toast(r.said, "success"); draw(r.browser);
          }) }, v.key.save || "Save")),
        v.key.note ? h("div", { class: "hint" }, v.key.note) : null),
      v.week_words ? h("p", { class: "tiny muted" }, v.week_words) : null,
      v.privacy ? h("p", { class: "tiny muted" }, v.privacy) : null].filter(Boolean));
  };
  draw(w);
  return card;
}

function hubCommandsList(r) {
  if (!r) return null;
  return h("div", { class: "hubcmds", style: { marginTop: ".5rem" } }, h("div", { class: "small" }, r.title),
    (r.rows || []).length ? h("ul", { class: "small", style: { margin: ".25rem 0 0", paddingLeft: "1.1rem" } }, r.rows.map(x => h("li", null,
      h("span", null, x.line), " ", h("span", { class: "tiny muted" }, when(x.at)),
      x.business_id ? h("a", { href: `#/b/${x.business_id}`, tip: r.open_tip, style: { marginLeft: ".4rem" } }, r.open) : null,
      x.message ? h("div", { class: "tiny muted" }, x.message) : null)))
      : h("div", { class: "tiny muted" }, r.empty));
}

async function renderSettings(main, params = new URLSearchParams()) {
  const nav = PAGE.nav;
  const s = await api("settings");
  const caps = (G.boot = await api("bootstrap")).capabilities;
  syncBilling();
  const u = G.usage || (G.usage = await api("usage"));
  if (stale(nav)) return;
  const save = async patch => { try { await api("settings", { body: patch }); toast("Saved", "success"); refreshUsage(); } catch (e) { toast(e.message, "error"); } };
  const field = (label, input, hint, tip) => {
    if (tip) applyTip(input, tip);
    return h("div", { class: "field" }, h("label", { tip: tip || null }, label), input, hint ? h("div", { class: "hint" }, hint) : null);
  };
  const numField = (key, label, hint, step = "1", tip = "") => {
    const i = h("input", { type: "number", value: s[key], step, onchange: () => save({ [key]: +i.value }) });
    return field(label, i, hint, tip);
  };
  const byok = billingMode() === "byok";
  const unit = byok ? "$, your own key" : "credits";
  const rmBox = robotModelsBox(save);
  await Promise.race([rmBox.ready, new Promise(r => setTimeout(r, RM_WAIT_MS))]);
  if (stale(nav)) return;
  const jump = id => h("button", { class: "chip", type: "button", onclick: () => { const el = document.getElementById(id); if (el) el.scrollIntoView({ block: "start", behavior: "smooth" }); } },
    { "set-agents": "Agents", "set-demo": "Demo mode", "set-anim": "Animations", "set-achievements": "Achievements" }[id]);
  main.appendChild(h("div", { class: "pagehead" }, h("div", null, h("h1", null, "Settings"),
    h("div", { class: "row set-jump", role: "navigation", "aria-label": "Sections of Settings" }, ["set-agents", "set-demo", "set-anim", "set-achievements"].map(jump)))));
  main.appendChild(h("div", { class: "grid g2" },
    h("div", { class: "card" }, h("h3", null, "Account"),
      h("dl", { class: "kv" }, h("dt", null, "Edition"), h("dd", null, caps.edition + (caps.skipped ? " · local testing" : "")),
        h("dt", null, "P34 key"), h("dd", null, caps.p34 ? `${caps.key_type}-… ✓` : "none"),
        h("dt", null, "Certified trading identity"), h("dd", null, caps.certified_identity ? "present on this workspace" : "not on this machine")),
      h("div", { class: "acctmeters" }, allowanceBlock(u),
        h("div", { tip: "Robot spend today across all businesses against the install's daily cap (below)" }, robotsMeter(u, { cls: "lg" }),
          h("div", { class: "tiny muted", style: { marginTop: ".25rem" } }, `${int(u.robots.today_tokens)} tokens in the last 24 h`))),
      acctButtons(G.boot.account),
      h("p", { class: "tiny muted", style: { marginTop: ".6rem" } }, "Your plan adds its token grant to the P34 wallet every month; the robots resume by themselves whenever the balance is back above zero.")),
    h("div", { class: "card" }, h("h3", null, "Who pays for the robots' tokens"),
      field("LLM provider", h("select", { onchange: e => save({ llm_provider: e.target.value }).then(() => rmBox.redraw()), disabled: !caps.hub || null },
          h("option", { value: "hub", selected: s.llm_provider === "hub" || null }, "Default HyperC-provided LLM model (charged)"),
          h("option", { value: "byok", selected: s.llm_provider === "byok" || !caps.hub || null }, "My own DeepSeek key (BYOK) — HyperC charges nothing for tokens")),
        "P34 fits, scrapers and data sources are always charged through your P34 key. BYOK covers robot tokens only.",
        caps.free_key ? "A free key cannot pay for robot tokens through HyperC — register, or use your own DeepSeek key"
          : !caps.hub ? "Without a registered P34 key the robots run on your own DeepSeek key"
            : "Who pays for the robots' tokens: HyperC's default model charged to your P34 wallet in credits, or your own DeepSeek key"),
      (() => { const k = h("input", { type: "password", placeholder: s.byok_key_set ? "•••••• (set) — paste to replace" : "sk-…", autocomplete: "off" });
        return h("div", { class: "field" }, h("label", null, "Own DeepSeek API key"), h("div", { class: "row" }, h("div", { class: "grow" }, k),
          h("button", { class: "btn sm", tip: "Check the key with DeepSeek and store it encrypted on this machine (save an empty field to remove it)", onclick: busy(async () => { const r = await api("settings/byok", { body: { key: k.value } }); toast(r.byok_key_set ? "DeepSeek key saved" : "DeepSeek key removed", "success"); }) }, "Save"))); })(),
      rmBox)));
  const pl = planLimitsCard(s.plan_limits, u.tier);
  if (pl) main.appendChild(pl);
  main.appendChild(h("div", { class: "card" }, h("h3", null, "Robots and spending limits"),
    h("div", { style: { marginBottom: ".8rem" } }, sw("Robots enabled (off stops agent runs and blocks new model calls)", s.robots_enabled, v => save({ robots_enabled: v }),
      "Off stops all agent runs, including senior robots, and blocks new model calls. On resumes interrupted work when its spending limits allow.")),
    solSetting(),
    h("div", { class: "grid g4" },
      numField("daily_llm_usd_per_business", `Robot spend / business / day (${unit})`, "0 = no cap", "0.5", "Regular robots stop when reported spend reaches this rolling 24-hour limit and resume when it clears. In-flight calls can overshoot; senior fixes have separate limits."),
      numField("daily_llm_usd_total", `Robot spend / day, all businesses (${unit})`, "0 = no cap", "1", "Regular robots stop when reported spend reaches this rolling 24-hour limit. In-flight calls can overshoot; senior fixes have separate limits."),
      ((fa) => numField("daily_fits_per_business", fa.label || "Full P34 fits / business / day", fa.hint || "0 = no cap", "1", fa.tip || ""))((s.tips || {}).daily_fits_per_business || {}),
      numField("max_concurrent_runs", "Robots running at once", "1–2 on a small VM", "1", "More robots at once finish sooner but need more memory"),
      numField("max_auto_retries", "Automatic retries after errors", "", "1", "How often the supervisor restarts a failed robot run by itself before asking you"),
      numField("stall_minutes", "Stall after (minutes silent)", "", "1", "A robot silent this long is stopped and nudged"),
      numField("status_refresh_hours", "Data-status refresh (hours)", "default for every business", "1", "How often each business's data collection is checked, by the app itself or by a robot"),
      numField("compact_tokens", "Compact conversations at (tokens)", "Codex auto-compaction · 50,000–900,000 (90% of the 1M window)", "1", "When a robot's conversation reaches this many tokens, Codex summarises it and the robot carries on in the same run — later calls send less, so they are faster and cheaper. Only a conversation 25% past this, at most 950,000 (95% of the model's 1M window), is continued in a fresh conversation by the supervisor: its compaction failed")),
    ((rb) => rb ? h("div", { class: "set-risk-backfill", style: { marginTop: ".8rem" } },
      sw(rb.label, s.risk_backfill === "on", v => save({ risk_backfill: v ? "on" : "off" }), rb.tip),
      h("div", { class: "hint" }, rb.hint),
      h("div", { style: { margin: ".5rem 0" } }, sw(rb.all_label, s.risk_backfill_scope === "all", v => save({ risk_backfill_scope: v ? "all" : "outcomes" }), rb.all_tip)),
      h("div", { class: "grid g4" }, numField("risk_backfill_per_day", rb.cap_label, rb.cap_hint, "1", rb.cap_tip))) : null)((s.tips || {}).risk_backfill)));
  ((t) => { if (t) main.appendChild(h("div", { class: "card", id: "set-scalable" }, h("h3", null, t.title),
    h("div", { class: "grid g3" }, numField("process_profit_target", t.label, t.hint, "any", t.tip)))); })((s.tips || {}).process_profit_target);
  if (params.get("s") === "scalable") requestAnimationFrame(() => { const el = document.getElementById("set-scalable"); if (el) el.scrollIntoView({ block: "center" }); });
  if (s.browser) main.appendChild(browserCard(s.browser));
  let blDrawn = null;
  if (s.browser && s.browser.link && s.browser.link.title) {
    const blSlot = main.appendChild(h("div", { class: "bl-slot" }));
    blDrawn = import("./browserlink.js").then(m => {
      if (stale(nav) || !blSlot.isConnected) return;
      const card = m.linkCard(s.browser.link);
      blSlot.replaceWith(card);
      if (params.get("s") === "browser-link") card.scrollIntoView({ block: "start" });
    }).catch(e => blSlot.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e))));
  }
  if (s.pictures && s.pictures.title) {
    const pcSlot = main.appendChild(h("div", { class: "pc-slot" }));
    import("./picturesettings.js").then(async m => {
      const card = m.picturesCard();
      await Promise.all([card.ready, blDrawn]);
      if (stale(nav) || !pcSlot.isConnected) return;
      pcSlot.replaceWith(card);
      if (params.get("s") === "pictures") card.scrollIntoView({ block: "start" });
    }).catch(e => pcSlot.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e))));
  }
  const agBox = main.appendChild(h("section", { class: "set-agents", id: "set-agents", "aria-label": "Agents" }));
  import("./agents.js").then(m => m.renderAgents(agBox, params, { embedded: true })).then(() => {
    if (!stale(nav) && params.get("s") === "agents" && agBox.isConnected) agBox.scrollIntoView({ block: "start" });
  }).catch(e => agBox.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e))));
  const mtBox = main.appendChild(h("div", { class: "mt-slot" }));
  import("./maintenance.js").then(m => m.renderSettingsCard(mtBox)).catch(() => {  });
  if (s.advanced) main.appendChild(h("div", { class: "card set-advanced", id: "set-advanced" }, h("h3", null, s.advanced.title),
    h("p", { class: "dim" }, s.advanced.text), h("a", { class: "btn sm", href: s.advanced.href }, s.advanced.open)));
  for (const a of s.attestations || []) main.appendChild(attestationCard(a));
  const dm = G.boot.demo || {};
  const tel = (s.tips || {}).telemetry || {};
  const hc = (s.tips || {}).hub_commands;
  main.appendChild(h("div", { class: "card", id: "set-demo" }, h("h3", null, "Demo mode"),
    h("p", { class: "dim small" }, `For showing the product: Playground market, fast robots, spend capped at ${llmCost(3, 0)} a day, one P34 fit a day, autopilot locked off — the robot stops at a trade proposal and nothing is paid. Stopping restores your settings.`),
    h("div", { class: "row" },
      dm.on ? h("button", { class: "btn", tip: "End demo mode: the demo robot pauses and your previous settings come back", onclick: () => demoOp("stop") }, "Stop demo")
        : h("button", { class: "btn primary", tip: "Claim the Playground market and start a capped, payment-free demo robot", onclick: () => demoOp("start") }, "Start demo"),
      dm.on ? h("button", { class: "btn", tip: "Delete the demo business (folder to the trash) and claim a fresh one — asks to confirm", onclick: () => demoOp("reset") }, "Reset demo (fresh business)") : null,
      dm.on && dm.business_id ? h("a", { class: "btn ghost", href: `#/b/${dm.business_id}`, tip: "Open the demo business" }, "Open the demo") : null)));
  main.appendChild(h("div", { class: "card" }, h("h3", null, "P34, data and telemetry"),
    p34Settings(s, s, async patch => { G.boot.settings = await api("settings", { body: patch }); }),
    h("div", { class: "grid g3" },
      field("Web search", h("select", { onchange: e => save({ search_provider: e.target.value }) }, ["auto", "deepseek", "hub", "datagw", "bing_rss"].map(x => h("option", { value: x, selected: s.search_provider === x || null, disabled: x === "datagw" && s.datagw && !s.datagw.on && s.search_provider !== x || null }, x))),
        s.datagw && !s.datagw.on ? s.datagw.note : "", "Which search service the robots' web search uses (auto picks the best available)"),
      h("div", { class: "field" }, h("label", null, "Escalation"), sw("Escalate repeated P34-side failures to the HyperC team automatically", s.auto_escalate, v => save({ auto_escalate: v }),
        "On: when P34 keeps failing on its side, the case (session ids and diagnosis, no data files) goes to HyperC by itself"))),
    sw(tel.label, s.telemetry, v => save({ telemetry: v }), tel.tip),
    h("div", { class: "hint" }, tel.hint),
    hc ? h("div", { style: { marginTop: ".8rem" } }, sw(hc.label, s.hub_commands, v => save({ hub_commands: v }), hc.tip),
      h("div", { class: "hint" }, hc.hint), hubCommandsList(s.hub_commands_recent)) : null));
  const achievementsBox = h("div", { class: "card", id: "set-achievements" }, h("h3", null, "Achievements"),
    h("p", { class: "hint", role: "status" }, "Loading achievement display settings…"));
  main.appendChild(achievementsBox);
  import("./achievements-settings.js").then(module => {
    if (!stale(nav) && achievementsBox.isConnected) module.renderAchievementsSettings(achievementsBox);
  }).catch(() => {
    if (!stale(nav) && achievementsBox.isConnected) achievementsBox.replaceChildren(h("h3", null, "Achievements"),
      h("p", { class: "hint" }, "Achievement display settings are currently unavailable. Reload to try again. Your saved choice and activity tracking are unchanged."));
  });
  if (s.improvements) main.appendChild(improvementsCard(s, save));
  import("./groupvault.js").then(m => m.settingsCard(main, nav)).catch(() => {});
  main.appendChild(h("div", { class: "card", id: "set-anim" }, h("h3", null, "Animations"),
    field("Moving parts", h("select", { onchange: e => { setMotionPref(e.target.value); toast("Saved for this browser", "success"); } },
        [["on", "On — show what the robots are doing (default)"], ["system", "Follow my system's reduce-motion setting"],
          ["off", "Off — steady outlines and static bars"]].map(([v, l]) => h("option", { value: v, selected: motionPref() === v || null }, l))),
      `Your system ${systemReducesMotion() ? "asks for reduced motion" : "does not ask for reduced motion"}. Kept in this browser only.`,
      "The pulsing status dots, the wave over the queued steps, the striped progress bars and the blinking items that need you")));
}

const RM_WAIT_MS = 1500;
function robotModelsBox(save) {
  const box = h("div", { class: "rm-box" });
  box.redraw = () => import("./robotmodels.js").then(m => m.settingsFields(box, save))
    .catch(e => box.replaceChildren(h("p", { class: "small muted" }, e.message || String(e))));
  box.ready = box.redraw();
  return box;
}

async function showNotifications() {
  const rows = await api("notifications");
  const { actBtn } = rows.some(n => (n.actions || []).length) ? await import("./taskact.js") : {};
  api("notifications/read", { body: {} }).catch(() => {  });
  $("#belldot").hidden = true;
  const body = h("div", null, h("h2", null, "Notifications"),
    rows.length ? rows.map(n => h("div", { class: "notif" }, h("span", { class: "lv " + (n.level === "error" ? "neg" : n.level === "success" ? "pos" : n.level === "warn" ? "gold" : "muted") }, n.level),
      linkPortfolios(linkQuestions(h("span", null, n.text), { clipped: true }), n.business_id, { clipped: true }), h("div", { class: "tiny muted" }, when(n.ts),
        n.task ? h("a", { class: "qlink", href: n.task.href, style: { marginLeft: ".5rem" }, title: n.task.open }, n.task.label) : null,
        n.business_id ? h("a", { href: `#/b/${n.business_id}`, style: { marginLeft: ".5rem" }, title: "Open that business" }, "open") : null,
        safeUrl(n.link) ? h("a", { href: safeUrl(n.link), target: "_blank", rel: "noopener noreferrer", style: { marginLeft: ".5rem" }, title: "Open it on HyperC" }, "open ↗") : null),
      (n.actions || []).length ? h("div", { class: "row", style: { marginTop: ".35rem" } }, n.actions.map(a => actBtn(a, () => close()))) : null)) : h("p", { class: "muted" }, "Nothing yet."));
  const close = modal(body);
  body.addEventListener("click", e => { const a = e.target.closest && e.target.closest("a[href^='#/']"); if (a) close(); }, true);
}

async function refreshBoot() {
  try {
    const b = await api("bootstrap");
    $("#belldot").hidden = !b.unread;
    G.boot.capabilities = b.capabilities;
    const moved = G.boot.open_global_questions !== b.open_global_questions || G.boot.blocking_global_questions !== b.blocking_global_questions
      || JSON.stringify(G.boot.browser_link || {}) !== JSON.stringify(b.browser_link || {});
    G.boot.open_global_questions = b.open_global_questions;
    G.boot.blocking_global_questions = b.blocking_global_questions;
    G.boot.browser_link = b.browser_link;
    syncBilling();
    if (moved) renderNav();
  } catch {  }
}
const refreshBootSoon = debounce(refreshBoot, 1500);
setInterval(refreshBoot, 30000);

export { route };
boot().catch(e => { $("#main").innerHTML = `<div class="banner error">Cannot start: ${e.message}</div>`; });
