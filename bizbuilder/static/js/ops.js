import { $, api, applyTip, bar, busy, confirmAction, debounce, h, isNum, linkQuestions, liveAgo, llmCost, modal, onBus, setText,
  STATUS_TEXT, svg, sw, toast, when, apiErrorHooks } from "./core.js";
import { G, refreshBusinesses, archiveFlow } from "./app.js";
import { processManager } from "./processes.js";

const POLL_MS = 10000;
const UW = () => (G.boot && G.boot.upgrade) || {};
const consoleUrl = () => UW().console_url || "https://api.hyperc.com/app/";
const S = { st: null, view: null, g: {}, banner: null, bannerKey: "", close: null, kind: "", choiceSeen: null,
  paintPanel: null, recTimer: null, busy: false, lastFree: null, req: 0 };

let capacityScreen = null;
export function showCapacityRefusal(error) {
  const message = typeof error?.detail === "string" ? error.detail : error?.message || "";
  if (!/^This (machine|workspace) is running low on resources\b/.test(message) &&
      !(/^Robots are stopped:/.test(message) && message.includes("Free resources first"))) return false;
  if (capacityScreen?.box.isConnected) { capacityScreen.box.focus(); return true; }
  const heading = h("h1", { id: "capacity-title" }, "Make room for this business");
  const close = modal(h("div", { class: "capacity-screen" },
    h("header", { class: "capacity-header" }, h("span", { class: "gold" }, "HyperC · Business Builder"),
      h("button", { class: "btn ghost", "aria-label": "Close resource warning", onclick: () => close() }, "Close")),
    h("div", { class: "capacity-content" },
      h("div", { class: "capacity-symbol", "aria-hidden": "true" }, "!"),
      h("p", { class: "capacity-eyebrow" }, "Machine resources"), heading,
      h("p", { class: "capacity-intro" }, "This machine needs more room before it can start this business."),
      h("div", { class: "capacity-diagnostic", id: "capacity-detail" }, message),
      h("div", { class: "capacity-choices" },
        h("button", { class: "btn primary", autofocus: true, onclick: () => openResolve() }, "Resolve resources"),
        h("button", { class: "btn", onclick: () => openUpgrade() }, "Upgrade")),
      h("p", { class: "small dim capacity-help" }, "Free up resources or choose a larger plan or machine, then try Run business again.")),
    h("footer", { class: "capacity-footer small muted" }, "Your idea is still available when you’re ready to continue.")),
    { onClose: () => { capacityScreen = null; } });
  close.box.classList.add("capacity-dialog");
  close.box.setAttribute("aria-labelledby", "capacity-title");
  close.box.setAttribute("aria-describedby", "capacity-detail");
  capacityScreen = close;
  return true;
}
apiErrorHooks.push(showCapacityRefusal);

export function bytes(n) {
  if (!isNum(n)) return "—";
  for (const [u, s] of [["TB", 1e12], ["GB", 1e9], ["MB", 1e6], ["KB", 1e3]]) {
    if (Math.abs(n) >= s) { const v = n / s; return `${v < 100 ? v.toFixed(1) : Math.round(v)} ${u}`; }
  }
  return `${Math.round(n)} B`;
}
const pct = v => isNum(v) ? `${Math.round(v)}%` : "—";
const own = d => !!(d && d.source === "container" && d.words);
const place = st => own(st && st.disk) ? "This workspace" : "This machine";
const stageTitle = id => ((G.boot && G.boot.stages) || []).find(s => s.id === id)?.title || id;
function retip(el, text) { el.setAttribute("title", text); applyTip(el, text); }
function lowWords(st) {
  return [st.mem && st.mem.level !== "ok" ? "memory" : "", st.disk && st.disk.level !== "ok" ? (own(st.disk) ? "storage" : "disk space") : ""]
    .filter(Boolean).join(" and ") || "resources";
}
function valueWords(st) {
  const out = [];
  if (st.mem) out.push(`memory ${pct(st.mem.pct)} of ${bytes(st.mem.limit)}`);
  if (st.disk) out.push(own(st.disk) ? st.disk.words.short : `disk ${bytes(st.disk.free)} free`);
  return out.join(", ");
}
function levelText(st) {
  if (st.paused) return `Robots are stopped: ${st.state.reason || "machine resources exhausted"}`;
  if (st.level === "warn") return `${place(st)} is running low on ${lowWords(st)} (${valueWords(st)})`;
  return `${own(st.disk) ? "Workspace" : "Machine"} resources OK (${valueWords(st)})`;
}

const REVIEW_TIP = "Review every business for states that contradict each other and fix them, and put away open questions that "
  + "no longer apply or were asked by mistake (a free quick check, then AI reviews charged in credits — the questions on maximum reasoning)";
const RECONCILE_ICON = '<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 0 0-14.3-4.9L4 8"/><path d="M4 3.5V8h4.5"/><path d="M4 13a8 8 0 0 0 14.3 4.9L20 16"/><path d="M20 20.5V16h-4.5"/><path d="M9 12l2 2 4-4"/></svg>';

function gauge(key, label) {
  const val = h("b", null, "—"), fill = h("i");
  const el = h("button", { class: "opsg ok", "data-k": key, "aria-label": `${label} use`, tip: `${label}: measuring…`,
    onclick: () => openResources() }, h("span", { class: "gl" }, label), val, h("span", { class: "gb" }, fill));
  return { el, val, fill };
}

function renderBar(host) {
  host.innerHTML = "";
  S.g = { cpu: gauge("cpu", "CPU"), mem: gauge("mem", "RAM"), disk: gauge("disk", "Disk") };
  S.dot = h("button", { class: "opsdot ok", "aria-label": "Machine resources", tip: "Machine resources — measuring…",
    onclick: () => openResources() }, h("i"));
  S.recBadge = h("span", { class: "rbadge", hidden: true });
  S.recBtn = h("button", { class: "iconbtn opsrec", "aria-label": "Review states and questions",
    tip: REVIEW_TIP, onclick: busy(() => runReconcile(false)), html: RECONCILE_ICON });
  S.recBtn.appendChild(S.recBadge);
  host.append(h("div", { class: "opsgauges" }, S.g.cpu.el, S.g.mem.el, S.g.disk.el), S.dot, S.recBtn);
}

function setGauge(g, v, level, tip) {
  g.val.textContent = pct(v);
  g.fill.style.width = `${isNum(v) ? Math.max(3, Math.min(100, v)) : 0}%`;
  g.el.className = `opsg ${level || "ok"}`;
  retip(g.el, tip);
}

function cpuTip(st) {
  const c = st.cpu || {};
  const load = c.load ? c.load.map(x => x.toFixed(2)).join(" / ") : "—";
  return `CPU ${isNum(c.pct) ? Math.round(c.pct) + "% busy" : "being measured"} · load ${load} (1 / 5 / 15 min) on ${isNum(c.cores) ? +c.cores.toFixed(1) : "?"} cores. `
    + "Shown only — CPU alone never stops the robots. Click for the Resources panel.";
}
function memTip(st) {
  const m = st.mem || {}, th = st.thresholds, sw = m.swap_counted >= 1e6;
  return `Memory ${bytes(m.used)}${sw ? ` RAM + ${bytes(m.swap_counted)} swap` : ""} of ${bytes(m.limit)} (${pct(m.pct)}) — ${m.source === "cgroup" ? "this app's memory limit, robots and browsers included" : "the whole machine"}`
    + (m.high ? `; it slows down above ${bytes(m.high)}` : "") + `. Warning at ${th.mem_warn_pct}%, the robots stop at ${th.mem_critical_pct}%.`
    + (sw ? " Its own swap counts while it is short of memory (its programs wait on memory)." : m.swap_total ? ` Swap ${bytes(m.swap_used)} of ${bytes(m.swap_total)}.` : "")
    + (m.oom_kill ? ` ${m.oom_kill} process(es) killed for lack of memory so far.` : "")
    + (m.files_words ? ` ${m.files_words}` : "") + " Click for the Resources panel.";
}
function diskTip(st) {
  const d = st.disk || {}, th = st.thresholds;
  if (own(d)) return `Storage ${d.words.used} (${pct(d.pct_used)}) — ${d.words.scope}. ${d.words.lines ? d.words.lines + ". " : ""}Click for the Resources panel.`;
  return `Disk ${bytes(d.free)} free of ${bytes(d.total)} (${pct(d.pct_free)} free) where your markets live. Warning under ${th.disk_warn_gb} GB or ${th.disk_warn_pct}% free; `
    + `the robots stop under ${th.disk_critical_gb} GB or ${th.disk_critical_pct}%. Click for the Resources panel.`;
}

function paint() {
  const st = S.st;
  if (!st || !S.g.cpu) return;
  setGauge(S.g.cpu, st.cpu && st.cpu.pct, st.cpu ? st.cpu.level : "ok", cpuTip(st));
  setGauge(S.g.mem, st.mem && st.mem.pct, st.mem ? st.mem.level : "ok", memTip(st));
  setGauge(S.g.disk, st.disk && st.disk.pct_used, st.disk ? st.disk.level : "ok", diskTip(st));
  setText(S.g.disk.el.querySelector(".gl"), own(st.disk) ? st.disk.words.label : "Disk");
  S.dot.className = `opsdot ${st.level}`;
  retip(S.dot, `${levelText(st)}. Tap for the Resources panel.`);
  const open = st.reconcile && st.reconcile.summary ? st.reconcile.summary.reported : 0;
  S.recBadge.hidden = !open;
  S.recBadge.textContent = open ? String(open) : "";
  syncBanner();
}

function bannerKey(st) {
  if (!st || /^#\/login/.test(location.hash)) return "";
  if (st.paused) return `p|${st.state.reason}|${st.can_resume}`;
  return st.level === "warn" ? `w|${valueWords(st)}` : "";
}

function bannerEl(st) {
  const acts = h("div", { class: "row opsacts" }, upgradeBtn("sm"), resolveBtn("sm"), st.paused && st.can_resume ? resumeBtn("sm") : null);
  if (st.paused) {
    return h("div", { class: "banner error opsbanner", role: "alert" },
      h("div", { class: "grow" }, h("b", null, "Robots are stopped: "), `${st.state.reason || "this machine is out of resources"}.`,
        h("div", { class: "small dim" }, "They resume by themselves when the machine recovers — or free resources now. Stopped ",
          liveAgo(st.state.since), ".")), acts);
  }
  return h("div", { class: "banner warn opsbanner", role: "status" },
    h("div", { class: "grow" }, h("b", null, `${place(st)} is running low on ${lowWords(st)}`), ` (${valueWords(st)}). `,
      h("span", { class: "dim" }, "The robots keep working; new markets cannot be claimed until resources are freed.")), acts);
}

function syncBanner() {
  const key = bannerKey(S.st);
  if (key !== S.bannerKey) {
    if (S.banner) S.banner.remove();
    S.banner = key ? bannerEl(S.st) : null;
    S.bannerKey = key;
  }
  keepBanner();
}

function keepBanner() {
  const main = $("#main");
  if (S.banner && main && S.banner.parentNode !== main) main.prepend(S.banner);
}

const upgradeBtn = (cls = "") => h("button", { class: `btn ${cls}`, tip: UW().button_tip, onclick: () => openUpgrade() }, UW().button);
const resolveBtn = (cls = "") => h("button", { class: `btn primary ${cls}`, tip: "Ways to free resources now: delete or pause a market, free disk space, run fewer robots at once",
  onclick: () => openResolve() }, "Resolve");
const resumeBtn = (cls = "") => h("button", { class: `btn ${cls}`, tip: "Start the robots again now — the machine is below the critical level; they stop again if it comes back",
  onclick: busy(resumeAnyway) }, "Resume anyway");

async function resumeAnyway() {
  try {
    const r = await api("ops/resume", { body: {} });
    toast(r.resumed ? `Robots resumed (${r.resumed} business${r.resumed === 1 ? "" : "es"})` : "Robots resumed", "success");
    await afterChange();
  } catch (e) { toast(e.message, "error"); }
}

let inflight = null;
function refresh() {
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      if (S.kind === "resources") { S.view = S.st = await api("ops/resources"); if (S.paintPanel) S.paintPanel(); }
      else S.st = await api("ops/state");
      paint();
      checkChoice();
    } catch {  }
    finally { inflight = null; }
  })();
  return inflight;
}
const refreshSoon = debounce(refresh, 400);

async function afterChange() {
  try { await refreshBusinesses(); } catch {  }
  await refresh();
}

function checkChoice() {
  const c = S.st && S.st.state && S.st.state.choice;
  const at = c ? c.at : 0;
  if (S.choiceSeen === null) { S.choiceSeen = at; return; }
  if (!c || at <= S.choiceSeen) return;
  S.choiceSeen = at;
  if ((S.st.sampled_at || at) - at > 60) return;
  if (c.part === "upgrade") openUpgrade(); else openResolve(c.part);
}

function show(kind, content, wide = true) {
  S.req++;
  closeMine();
  S.kind = kind;
  const close = modal(h("div", { class: "opsm" }, content), { wide, onClose: () => {
    if (S.close === close) { S.close = null; S.kind = ""; S.paintPanel = null; }
    stopReportPoll();
  } });
  S.close = close;
  return close;
}
function closeMine() {
  S.req++;
  if (!S.close) return;
  const c = S.close;
  S.close = null; S.kind = ""; S.paintPanel = null;
  c();
}
const closeBtn = () => h("button", { class: "btn ghost", tip: "Close this panel", onclick: closeMine }, "Close");

function onHash() {
  const [path, qs] = (location.hash || "#/").split("?");
  const p = new URLSearchParams(qs || "");
  const want = p.get("ops");
  if (!want) { if (S.close) closeMine(); return; }
  const part = p.get("part");
  p.delete("ops"); p.delete("part");
  const rest = p.toString();
  history.replaceState(null, "", (path || "#/") + (rest ? "?" + rest : ""));
  if (want === "resources") openResources();
  else if (want === "upgrade") openUpgrade();
  else if (want === "resolve") openResolve(part);
  else if (want === "reconcile") part === "run" ? runReconcile(false) : openReport();
}

function spark(points, key, t1, warn, crit, label) {
  const W = 240, H = 44, t0 = t1 - 3600;
  const el = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", class: "spark", role: "img", "aria-label": `${label}, last hour` });
  const y = v => H - 2 - (Math.max(0, Math.min(100, v)) / 100) * (H - 4);
  for (const [lim, cls] of [[warn, "w"], [crit, "c"]]) if (isNum(lim)) svg("line", { x1: 0, x2: W, y1: y(lim), y2: y(lim), class: `lim ${cls}` }, el);
  const pts = (points || []).filter(p => isNum(p[key]) && p.t >= t0).map(p => [Math.max(0, (p.t - t0) / 3600 * W), y(p[key])]);
  if (pts.length) {
    const line = pts.map(([x, yy]) => `${x.toFixed(1)},${yy.toFixed(1)}`).join(" ");
    const [lx, ly] = pts[pts.length - 1];
    svg("polygon", { points: `${pts[0][0].toFixed(1)},${H} ${line} ${lx.toFixed(1)},${H}`, class: "area" }, el);
    svg("polyline", { points: line, class: "ln" }, el);
    svg("line", { x1: lx, x2: lx, y1: ly, y2: ly, class: "now" }, el);
  }
  return el;
}

function metricCard(label, value, sub, sparkEl, level, extra) {
  return h("div", { class: `opsmc ${level || "ok"}` },
    h("div", { class: "row spread" }, h("span", { class: "l" }, label), h("span", { class: `lvl ${level || "ok"}` }, { ok: "OK", warn: "low", critical: "critical" }[level] || "OK")),
    h("div", { class: "v" }, value), h("div", { class: "small dim" }, sub), sparkEl,
    h("div", { class: "tiny muted" }, "last hour"), extra ? h("div", { class: "small", style: { marginTop: ".35rem" } }, extra) : null);
}

function diskLimits(d, th) {
  if (!d || !d.total) return [null, null];
  if (isNum(d.warn_free) && isNum(d.critical_free)) return [100 - d.warn_free / d.total * 100, 100 - d.critical_free / d.total * 100];
  const used = (gb, p) => Math.min(100 - p, 100 - gb * 1e9 / d.total * 100);
  return [used(th.disk_warn_gb, th.disk_warn_pct), used(th.disk_critical_gb, th.disk_critical_pct)];
}

function paintResources(live) {
  const v = S.view;
  if (!v || !v.history) return;
  const th = v.thresholds, c = v.cpu || {}, m = v.mem || {}, d = v.disk || {}, t1 = v.sampled_at || Date.now() / 1000;
  const [dw, dc] = diskLimits(d, th);
  live.top.innerHTML = "";
  live.top.append(...[
    h("p", { class: "small dim", style: { margin: "0 0 .8rem" } },
      m.source === "cgroup" ? `Memory is this app's own limit (${bytes(m.limit)} of ${bytes(m.machine_total)} RAM) — robots and browsers share it. ` : "Memory is the whole machine (this app has no limit of its own). ",
      "Checked ", liveAgo(v.sampled_at), "."),
    v.paused || v.level === "warn" ? h("div", { class: `banner ${v.paused ? "error" : "warn"}` }, h("div", { class: "grow" }, `${levelText(v)}.`)) : null,
    h("div", { class: "grid g3 opscards" },
      metricCard("CPU", pct(c.pct), `load ${c.load ? c.load[0].toFixed(2) : "—"} on ${isNum(c.cores) ? +c.cores.toFixed(1) : "?"} cores`,
        spark(v.history, "cpu", t1, null, null, "CPU"), c.level, "Shown only: CPU alone never stops the robots."),
      metricCard("Memory", pct(m.pct), `${bytes(m.used)}${m.swap_counted >= 1e6 ? ` + ${bytes(m.swap_counted)} swap` : ""} of ${bytes(m.limit)}`, spark(v.history, "mem", t1, th.mem_warn_pct, th.mem_critical_pct, "Memory"),
        m.level, [m.high ? `Slows down above ${bytes(m.high)}. ` : "", m.swap_total ? `Swap ${bytes(m.swap_used)} of ${bytes(m.swap_total)}. ` : "",
          m.oom_kill ? `${m.oom_kill} process(es) killed for lack of memory. ` : "", m.files_words || ""].join("") || null),
      own(d) ? metricCard(d.words.label, pct(d.pct_used), d.words.used, spark(v.history, "disk", t1, dw, dc, d.words.label), d.level,
        h("div", { class: "small dim" }, `${d.words.scope}. `, d.words.lines ? `${d.words.lines}.` : ""))
      : metricCard("Disk", pct(d.pct_used), `${bytes(d.free)} free of ${bytes(d.total)}`, spark(v.history, "disk", t1, dw, dc, "Disk"), d.level,
        (v.disks || []).length > 1 ? v.disks.map(x => h("div", { class: "opspath", title: x.paths.join("\n") }, `${shortPath(x.paths[0])}: ${bytes(x.free)} free`))
          : d.paths ? h("div", { class: "opspath", title: d.paths.join("\n") }, "where your markets live: ", shortPath(d.paths[d.paths.length - 1])) : null))
  ].filter(Boolean));
  live.rest.innerHTML = "";
  live.rest.append(...[
    businessTable(v),
    footprintCard(v),
    ramCard(v),
    h("div", { class: "grid g2", style: { marginTop: "14px" } }, appData(v), machineCard(v)),
    lastReview(v)].filter(Boolean));
}

const shortPath = p => { const s = String(p || ""); return s.length > 40 ? "…" + s.slice(-38) : s; };

function businessTable(v) {
  const rows = v.businesses || [];
  return h("div", { class: "card", style: { marginTop: "14px" } }, h("h3", null, "Per business"),
    rows.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("tr", null, ["Business", "Status", "Folder", "Robots running", "Browser", "Collectors"].map(x => h("th", { class: x === "Folder" ? "num" : "" }, x))),
      rows.map(b => h("tr", null,
        h("td", null, h("a", { href: `#/b/${b.id}` }, b.name)),
        h("td", { class: "small" }, STATUS_TEXT[b.status] || b.status),
        h("td", { class: "num small" }, b.folder_bytes === undefined || b.folder_bytes === null ? "measuring…" : bytes(b.folder_bytes) + (b.folder_partial ? "+" : "")),
        h("td", { class: "small" }, b.robots.length ? `${b.robots.length} · ${bytes(b.robot_rss)}` : "—",
          b.robots.length ? h("div", { class: "tiny muted" }, b.robots.map(r => r.title).join(", ")) : null),
        h("td", { class: "small", tip: b.browser_tip || null },
          b.browser_where === "local" ? `${b.browser_words} · ${bytes(b.browser_rss)}` : b.browser_words,
          b.browser_use ? h("div", { class: "tiny muted" }, b.browser_use) : null),
        h("td", { class: "small" }, b.collectors ? `${b.collectors_running} running of ${b.collectors}` : "none"))))) :
      h("p", { class: "muted small" }, "No business yet."),
    h("p", { class: "tiny muted", style: { margin: ".5rem 0 0" } }, `The app itself: ${bytes((v.app || {}).rss)} memory`,
      (v.app || {}).other_rss ? `, other helpers (scripts, browser driver) ${bytes(v.app.other_rss)}` : "", ". Folder sizes are measured at most every 10 minutes."));
}

function footprintCard(v) {
  const t = v.footprint;
  if (!t || !t.rows) return null;
  return h("div", { class: "card", style: { marginTop: "14px" } }, h("h3", null, t.title),
    h("p", { class: "small dim", style: { margin: "0 0 .6rem" } }, t.note),
    h("div", { class: "tablewrap" }, h("table", { class: "t footprint" },
      h("tr", null, t.columns.map((x, i) => h("th", { class: i >= 2 && i <= 5 ? "num" : "" }, x))),
      t.rows.map(r => h("tr", { class: r.archived ? "archived" : "" },
        h("td", null, h("a", { href: `#/b/${r.id}`, onclick: closeMine }, r.name)),
        h("td", { class: "small" }, r.status),
        h("td", { class: "num small" }, r.memory_now_label),
        h("td", { class: "num small" }, r.memory_peak_label),
        h("td", { class: "num small" }, r.disk_label),
        h("td", { class: "num small" }, r.spend_label),
        h("td", null, h("button", { class: "btn sm" + (r.archive.archived ? " primary" : ""), disabled: r.archive.refusal ? true : null,
          tip: r.archive.tip, onclick: busy(async () => { try { await archiveFlow(r.id); } finally { openResources(); } }) },
          r.archive.label)))))));
}

function ramCard(v) {
  const r = v.ram;
  if (!r) return null;
  const li = (x, extra) => h("li", { class: "small" }, h("span", { tip: x.tip || "" }, x.label), extra ? h("span", { class: "muted" }, " · ", extra) : null);
  return h("div", { class: "card", style: { marginTop: "14px" } }, h("h3", null, "Memory-heavy work"),
    h("p", { class: "small dim", style: { margin: "0 0 .6rem" } }, r.line || r.level_words,
      " Collectors, the robots' heavy commands and the P34 request take turns for memory; one over its limit is stopped."),
    r.files_line ? h("p", { class: "small gold", style: { margin: "0 0 .6rem" } }, r.files_line) : null,
    r.host ? h("div", { class: "small", style: { margin: "0 0 .6rem" } },
      r.host.lines.map((x, i) => h("div", { class: i ? "dim" : (r.host.collision ? "gold" : "") }, x))) : null,
    h("div", { class: "grid g2" },
      h("div", null, h("h4", null, "Running"), r.running.length ? h("ul", null, r.running.map(x => li(x, `${bytes(x.using)} · ${bytes(x.need)} reserved`)))
        : h("p", { class: "tiny muted" }, "Nothing heavy right now.")),
      h("div", null, h("h4", null, "Waiting for memory"), r.waiting.length ? h("ul", null, r.waiting.map(x => li(x, [`needs ${bytes(x.need)} · since `, liveAgo(x.since)])))
        : h("p", { class: "tiny muted" }, "Nothing waits."))),
    r.held.length ? h("div", null, h("h4", null, "Held — they used too much memory"),
      h("ul", null, r.held.map(x => h("li", { class: "small neg" }, x.label, h("span", { class: "muted" }, " · since ", liveAgo(x.since)))))) : null,
    r.recent.length ? h("details", null, h("summary", { class: "small", tip: "The last memory-heavy operations: their peak (RAM + swap) and how they ended" }, "Lately"),
      h("div", { class: "tablewrap" }, h("table", { class: "t" }, r.recent.map(x => h("tr", null,
        h("td", { class: "small" }, h("span", { tip: x.tip }, x.label)), h("td", { class: "num small" }, x.peak_words ?? bytes(x.peak)),
        h("td", { class: `small ${{ bad: "neg", warn: "gold" }[x.level] || ""}` }, x.words), h("td", { class: "small" }, liveAgo(x.ended_at))))))) : null);
}

function appData(v) {
  const mt = v.maintenance;
  return h("div", { class: "card" }, h("h3", null, own(v.disk) ? "App data in this workspace" : "App data on this machine"),
    h("table", { class: "t" }, (v.data || []).map(x => h("tr", null, h("td", { class: "small" }, x.label, x.key === "trash" && x.entries ? ` (${x.entries} item${x.entries === 1 ? "" : "s"})` : ""),
      h("td", { class: "num small" }, isNum(x.bytes) ? bytes(x.bytes) + (x.partial ? "+" : "") : "measuring…")))),
    mt ? h("p", { class: "small", style: { marginTop: ".6rem" } }, mt.line, " ", h("a", { href: mt.url }, mt.link_label)) : null);
}

function machineCard(v) {
  const m = v.machine || {}, w = m.disk_source === "container" ? m.disk_words : null;
  return h("div", { class: "card" }, h("h3", null, w ? "This workspace" : "This machine"),
    h("dl", { class: "kv" },
      h("dt", null, "CPU"), h("dd", null, isNum(m.cores) ? `${+m.cores.toFixed(1)} cores` : "—"),
      h("dt", null, "Memory"), h("dd", null, m.app_limit ? `${bytes(m.app_limit)} for this app (of ${bytes(m.ram)})` : bytes(m.ram)),
      w ? h("dt", null, w.label) : h("dt", null, "Disk"),
      h("dd", null, w ? w.used_free : `${bytes(m.disk_free)} free of ${bytes(m.disk_total)}`),
      h("dt", null, "Markets"), h("dd", null, `${v.markets_running} running of ${v.markets}`),
      h("dt", null, "Robots at once"), h("dd", null, String(m.max_concurrent_runs ?? "—"))),
    h("div", { class: "row", style: { marginTop: ".7rem" } }, upgradeBtn("sm"), resolveBtn("sm"), v.paused && v.can_resume ? resumeBtn("sm") : null));
}

function lastReview(v) {
  const r = v.reconcile;
  const sm = r && r.summary;
  return h("div", { class: "card", style: { marginTop: "14px" } }, h("div", { class: "row spread" },
    h("div", { class: "grow" }, h("h3", { style: { margin: 0 } }, "State review"),
      h("div", { class: "small dim" }, r ? [`Last review `, liveAgo(r.started_at), ` (${TRIGGER[r.trigger] || r.trigger}): `, sm && sm.problems ? `${sm.fixed} fixed, ${sm.reported} reported` : "nothing contradicted",
        sm && sm.q_closed ? `; ${sm.q_closed} question${sm.q_closed === 1 ? "" : "s"} put away` : ""] :
        "Not run yet. It checks every business for states that contradict each other, and its open questions.")),
    h("div", { class: "row" },
      r ? h("button", { class: "btn sm", tip: "Show the last review's findings and what was fixed", onclick: () => openReport() }, "Open the report") : null,
      h("button", { class: "btn sm primary", tip: REVIEW_TIP, onclick: busy(() => runReconcile(false)) }, "Review states"))));
}

const SETTINGS = [
  ["mem_warn_pct", "Memory warning at (%)", "of the memory limit", "1"],
  ["mem_critical_pct", "Robots stop at memory (%)", "for the checks in a row below", "1"],
  ["critical_samples", "Memory checks in a row before stopping", "one check ≈ 10 s; a killed process stops at once", "1"],
  ["disk_warn_gb", "Disk warning under (GB free)", "", "0.1"],
  ["disk_warn_pct", "… or under (% free)", "", "0.5"],
  ["recover_samples", "Clean checks in a row before resuming", "under the warning level", "1"],
  ["disk_critical_gb", "Robots stop under (GB free)", "", "0.1"],
  ["disk_critical_pct", "… or under (% free)", "", "0.5"],
  ["reconcile_every_minutes", "Quick state check every (minutes)", "0 = off; free, no AI", "5"],
  ["ram_op_max_pct", "One heavy operation at most (% of memory)", "a collector or robot command above it is stopped", "1"],
  ["ram_headroom_pct", "Memory never given to heavy work (%)", "kept for the app, its robots and browsers", "1"],
];

function settingsBox() {
  const body = h("div");
  const det = h("details", { class: "card opsset" }, h("summary", { tip: "Change when the robots are warned and stopped for memory and disk, and how often the state review runs" },
    "Warning and stop levels · state review"), body);
  det.addEventListener("toggle", async () => {
    if (!det.open || body.childElementCount) return;
    let s;
    try { s = await api("ops/settings"); } catch (e) { body.append(h("p", { class: "small neg" }, e.message)); return; }
    const inputs = {};
    let daily = !!s.reconcile_bot_daily, qdaily = s.question_review_daily !== false;
    body.append(h("div", { class: "grid g3", style: { marginTop: ".8rem" } }, SETTINGS.map(([k, label, hint, step]) => {
      inputs[k] = h("input", { type: "number", step, value: s[k] });
      return h("div", { class: "field" }, h("label", null, label), inputs[k], hint ? h("div", { class: "hint" }, hint) : null);
    })),
    h("div", { style: { margin: ".2rem 0 .8rem", display: "grid", gap: ".45rem", justifyItems: "start" } }, sw("Daily AI state review (charged in credits like the supervisor)", daily, val => { daily = val; },
      "Once a day, also run the AI review automatically (it costs a few hundredths of a credit per business)"),
      sw("Daily AI question review (on by default)", qdaily, val => { qdaily = val; },
        "Once a day, outside DeepSeek's peak hours, the app's model reads every business's open questions again on maximum reasoning and puts away the ones that no longer apply or were asked by mistake — each with its reason, and a Reopen (charged in credits; a business nothing happened in is read again after 3 days)")),
    h("div", { class: "row" }, h("button", { class: "btn primary sm", tip: "Save these levels — the gauges and the stop rule use them at once", onclick: busy(async () => {
      const patch = { reconcile_bot_daily: daily, question_review_daily: qdaily };
      for (const [k] of SETTINGS) patch[k] = +inputs[k].value;
      await api("ops/settings", { body: patch }); toast("Saved", "success"); refresh();
    }) }, "Save"), h("span", { class: "tiny muted" }, "Defaults: warning at 85% memory or under 3 GB / 8% disk; stop at 93% memory (2 checks) or under 1.2 GB / 4% disk; one heavy operation at most 75% of memory, 10% never given to heavy work. On a workspace's own storage the GB levels are at most a quarter (warning) and a tenth (stop) of it — on 8 GB: 2 GB and 0.8 GB.")));
  });
  return det;
}

async function openResources() {
  const live = { top: h("div", null, h("p", { class: "muted" }, "Measuring…")), rest: h("div") };
  const procs = processManager();
  const title = h("h2", null, own(S.st && S.st.disk) ? "Workspace resources" : "Machine resources");
  show("resources", h("div", null, title, live.top, procs.el, live.rest, settingsBox(),
    h("div", { class: "mfoot" }, closeBtn())));
  procs.start();
  S.paintPanel = () => paintResources(live);
  try {
    S.view = S.st = await api("ops/resources");
    paint();
    setText(title, own(S.view.disk) ? "Workspace resources" : "Machine resources");
    if (S.kind === "resources") paintResources(live);
  } catch (e) { live.top.innerHTML = ""; live.top.append(h("div", { class: "banner error" }, e.message)); }
}

function machineSummary(snap) {
  if (!snap) return "";
  const m = snap.machine || {}, mem = snap.mem || {};
  const w = m.disk_source === "container" ? m.disk_words : null;
  return [`${w ? "Workspace" : "Machine"}: ${isNum(m.cores) ? +m.cores.toFixed(1) : "?"} cores, ${bytes(m.ram)} RAM${m.app_limit ? ` (app limit ${bytes(m.app_limit)})` : ""}, `
    + (w ? `storage ${w.used_free}.` : `disk ${bytes(m.disk_free)} free of ${bytes(m.disk_total)}.`),
    `Now: memory ${pct(mem.pct)}, ${snap.paused ? "robots stopped (" + (snap.reason || "out of resources") + ")" : "level " + snap.level}.`,
    `Markets running: ${snap.markets_running} of ${snap.markets}.`].join("\n");
}

async function requestUpgrade(note, out, btn) {
  out.innerHTML = "";
  let snap = null;
  try { snap = await api("ops/snapshot"); } catch {  }
  try {
    const r = await api("support/tickets", { body: { category: "upgrade", subject: UW().subject, body: note, diagnostics: { resources: snap } } });
    const id = r && (r.id || (r.ticket && r.ticket.id));
    out.append(h("div", { class: "banner success" }, h("div", { class: "grow" }, h("b", null, "Request sent. "),
      "HyperC's team will get back to you", id ? [" — follow it on the ", h("a", { href: `#/support?ticket=${encodeURIComponent(id)}` }, "Support page")] : "", ".")));
    setText(btn, UW().requested);
    btn._done = true;
    toast(UW().sent_toast, "success");
  } catch (e) {
    if (e.status && ![404, 405, 501, 502, 503, 504].includes(e.status)) { toast(e.message, "error"); return; }
    const mail = `mailto:support@hyperc.com?subject=${encodeURIComponent(UW().subject)}&body=${encodeURIComponent((note ? note + "\n\n" : "") + machineSummary(snap))}`;
    out.append(h("div", { class: "banner info" }, h("div", { class: "grow" }, "The support desk cannot be reached from this app right now — send the same request by email."),
      h("a", { class: "btn sm primary", href: mail, tip: "Open your email app with the request to support@hyperc.com filled in" }, "Email the request")));
  }
}

async function openUpgrade() {
  const my = S.req;
  let v = S.view && S.view.machine ? S.view : null;
  if (!v) { try { v = await api("ops/resources"); S.view = v; } catch { v = { machine: {} }; } }
  if (S.req !== my) return;
  const m = v.machine || {};
  const w = v.upgrade || UW(), plans = w.plans_link;
  const note = h("textarea", { rows: 3, placeholder: w.note_placeholder });
  const out = h("div");
  const send = h("button", { class: "btn primary", tip: w.request_tip,
    onclick: busy(() => requestUpgrade(note.value.trim(), out, send)) }, w.request);
  show("upgrade", h("div", null,
    h("h2", null, w.title),
    h("p", { class: "dim" }, w.intro),
    h("div", { class: "grid g2" },
      h("div", { class: "card" }, h("h3", null, w.have),
        h("dl", { class: "kv" },
          h("dt", null, "CPU"), h("dd", null, isNum(m.cores) ? `${+m.cores.toFixed(1)} cores` : "—"),
          h("dt", null, "Memory"), h("dd", null, m.app_limit ? `${bytes(m.app_limit)} for your robots (of ${bytes(m.ram)})` : bytes(m.ram)),
          m.disk_source === "container" && m.disk_words ? [h("dt", null, m.disk_words.label), h("dd", null, m.disk_words.plan_line)]
            : [h("dt", null, "Disk"), h("dd", null, `${bytes(m.disk_total)} (${bytes(m.disk_free)} free)`)],
          h("dt", null, "Markets running"), h("dd", null, `${v.markets_running ?? "—"} of ${v.markets ?? "—"}`),
          h("dt", null, "Robots at once"), h("dd", null, String(m.max_concurrent_runs ?? "—")))),
      h("div", { class: "card opsoffer" }, h("div", { class: "k" }, w.offer_head), h("h3", null, w.offer_title),
        h("p", null, w.offer),
        plans ? h("p", { class: "small" }, plans.note, " ", h("a", { href: plans.url, target: "_blank", rel: "noopener noreferrer", tip: plans.tip }, plans.label)) : null,
        h("p", { class: "small dim" }, w.offer_note))),
    h("div", { class: "field", style: { marginTop: "14px" } }, h("label", null, w.note_label), note),
    out,
    h("div", { class: "mfoot opsfoot" },
      h("a", { class: "btn ghost", href: consoleUrl(), target: "_blank", rel: "noopener noreferrer", tip: "Open your HyperC console (plan, balance, billing) in a new tab" }, "Open the HyperC console ↗"),
      closeBtn(), send)));
}

async function openResolve(part) {
  const my = S.req;
  let v;
  try { v = S.view = await api("ops/resources"); S.st = v; paint(); }
  catch (e) { toast(e.message, "error"); return; }
  if (S.req !== my) return;
  const bs = v.businesses || [];
  const memOf = b => (b.robot_rss || 0) + (b.browser_rss || 0);
  const sec = {};
  const section = (key, title, text, ...controls) => (sec[key] = h("div", { class: "opssec", "data-part": key },
    h("h3", null, title), h("p", { class: "small dim" }, text), h("div", { class: "row" }, ...controls)));
  const reopen = p => openResolve(p);

  const delSel = h("select", { tip: "The market to delete — its folder size and current memory use are shown" },
    bs.map(b => h("option", { value: b.id }, `${b.name} — folder ${bytes(b.folder_bytes)}, memory ${bytes(memOf(b))}`)));
  const keep = v.trash_keep || "kept 14 days";
  section("delete", "Delete a market", `Stops its robots and removes it from the app. Its folder moves to the app's trash (${keep}) — empty the trash under Free disk space to get the space back now.`,
    bs.length ? delSel : h("span", { class: "small muted" }, "No market to delete."),
    bs.length ? h("button", { class: "btn danger sm", tip: "Delete the chosen market — asks you to confirm first", onclick: busy(async () => {
      const b = bs.find(x => x.id === delSel.value);
      if (!b) return;
      const ok = await confirmAction({ title: `Delete “${b.name}”?`, okText: "Delete", danger: true, steer: false, okTip: "Delete this market now",
        text: `Its robots stop; its tasks, fits and trades are removed from the app; its folder (${bytes(b.folder_bytes)}) moves to the app's trash — ${keep}, or empty the trash under **Free disk space** to reclaim the space now.`
          + (b.license_note ? `\n\n${b.license_note}` : "") });
      if (ok) {
        try {
          await api(`businesses/${b.id}`, { method: "DELETE" });
          toast(`“${b.name}” deleted — its folder is in the trash`, "success");
          if (location.hash.startsWith(`#/b/${b.id}`)) location.hash = "#/";
          await afterChange();
        } catch (e) { toast(e.message, "error"); }
      }
      reopen(ok ? "disk" : "delete");
    }) }, "Delete…") : null);

  const live = bs.filter(b => !["paused", "archived"].includes(b.status));
  const pauseSel = h("select", { tip: "The market to pause — its robots, collectors and monitors stop until you resume it" },
    live.map(b => h("option", { value: b.id }, `${b.name} — ${STATUS_TEXT[b.status] || b.status}, memory ${bytes(memOf(b))}`)));
  section("pause", "Pause a market", "Stops its robots, collectors and monitors until you resume it. Nothing is deleted; it stays paused when the machine recovers.",
    live.length ? pauseSel : h("span", { class: "small muted" }, "Every market is already paused."),
    live.length ? h("button", { class: "btn sm", tip: "Pause the chosen market — asks you to confirm first", onclick: busy(async () => {
      const b = live.find(x => x.id === pauseSel.value);
      if (!b) return;
      const ok = await confirmAction({ title: `Pause “${b.name}”?`, okText: "Pause", steer: false, okTip: "Pause this market now",
        text: "Its robots, collectors and monitors stop until you press **Resume** on the business. Nothing is deleted." });
      if (ok) {
        try { await api(`businesses/${b.id}/pause`, { body: {} }); toast(`“${b.name}” paused`, "success"); await afterChange(); }
        catch (e) { toast(e.message, "error"); }
      }
      reopen("pause");
    }) }, "Pause…") : null);

  const data = Object.fromEntries((v.data || []).map(x => [x.key, x]));
  const trash = data.trash || {};
  let empty = false;
  const lf = S.lastFree;
  section("disk", "Free disk space", `Runs the app's cleanup now: old event history, screenshots and robot conversations past their retention, the trash past its keeping time (${keep}). `
      + `Optionally empties the whole trash too (${trash.entries || 0} item${trash.entries === 1 ? "" : "s"}, ${bytes(trash.bytes)}) — deleted markets and past menus, gone for good.`,
    sw("Also empty the trash", false, val => { empty = val; }, "Also delete everything in the app's trash now (deleted markets and past menus) — cannot be undone"),
    h("button", { class: "btn sm", tip: "Clean up now — asks you to confirm first; shows how much space was freed", onclick: busy(async () => {
      const reviewed = empty ? (await api("maintenance")).trash : null;
      const names = reviewed?.empty?.names || [];
      const ok = await confirmAction({ title: "Free disk space now?", okText: empty ? "Clean up and empty the trash" : "Clean up", danger: empty, steer: false,
        okTip: "Run the cleanup now", text: empty ? `Runs the cleanup **and permanently deletes the reviewed trash** (${reviewed.total_words || "empty"}). Deleted markets and past menus cannot be restored afterwards.`
          : "Runs the cleanup (old history, screenshots and robot conversations past their retention). The trash is kept." });
      if (ok) {
        try {
          const r = await api("ops/free-disk", { body: { empty_trash: empty, trash_names: names } });
          S.lastFree = r;
          toast(`Freed ${r.freed}`, "success");
          if (r.stuck_words) toast(r.stuck_words, "warn", 10000);
          await afterChange();
        } catch (e) { toast(e.message, "error"); }
      }
      reopen("disk");
    }) }, "Free disk space…"),
    lf ? h("span", { class: "small pos" }, `Last cleanup freed ${lf.freed}` + (lf.trash && lf.trash.entries ? ` (trash: ${lf.trash.entries} item${lf.trash.entries === 1 ? "" : "s"})` : "") + ".") : null,
    v.maintenance ? h("a", { class: "btn sm ghost", href: v.maintenance.url, tip: v.maintenance.note }, v.maintenance.link_label) : null,
    v.maintenance ? h("a", { class: "btn sm ghost", href: "#/maintenance?past=all" }, "Manage past menus") : null);

  const mcr = (v.machine || {}).max_concurrent_runs;
  section("fewer", "Run fewer robots at once", `Robots running at once now: ${mcr ?? "—"}. With one at a time the machine needs much less memory; the others wait their turn.`,
    h("button", { class: "btn sm", disabled: mcr === 1 || null, tip: mcr === 1 ? "Already one robot at a time" : "Let only one robot run at a time — asks you to confirm first", onclick: busy(async () => {
      const ok = await confirmAction({ title: "Run one robot at a time?", okText: "Set to 1", steer: false, okTip: "Set robots running at once to 1",
        text: "The other robots wait in the queue until the running one finishes. Change it back any time in Settings (Robots running at once)." });
      if (ok) {
        try { await api("ops/fewer-robots", { body: {} }); toast("One robot at a time", "success"); await afterChange(); }
        catch (e) { toast(e.message, "error"); }
      }
      reopen("fewer");
    }) }, "Set to 1…"));

  const uw = v.upgrade || UW();
  section("upgrade", uw.section_title, uw.section,
    h("button", { class: "btn sm primary", tip: uw.section_tip, onclick: () => openUpgrade() }, uw.section_button));

  show("resolve", h("div", null,
    h("h2", null, "Free up resources"),
    h("div", { class: `banner ${v.paused ? "error" : v.level === "warn" ? "warn" : "info"}` }, h("div", { class: "grow" }, `${levelText(v)}.`),
      v.paused && v.can_resume ? resumeBtn("sm") : null),
    ...["delete", "pause", "disk", "fewer", "upgrade"].map(k => sec[k]),
    h("div", { class: "mfoot" }, closeBtn())));
  if (part && sec[part]) {
    sec[part].classList.add("focus");
    requestAnimationFrame(() => sec[part].scrollIntoView({ block: "nearest" }));
  }
}

const TRIGGER = { button: "started by you", periodic: "automatic quick check", daily: "daily AI review" };
const DONE = { fix_status: "set the status", fix_stage: "set the stage", cancel_trade: "cancelled a trade", resume_robot: "resumed the robot",
  ask_member: "asked you", rediagnose_fit: "restarted the lost diagnosis", set_status_reason: "corrected the status line",
  clear_progress: "removed a stale progress note", close_task: "closed an obsolete task", report_problem: "found a problem it cannot fix",
  looks_consistent: "found it consistent", skipped: "skipped this business", error: "could not review this business" };
const PROPOSED = { fix_status: "set the status", fix_stage: "set the stage", cancel_trade: "cancel a trade", resume_robot: "resume the robot",
  ask_member: "ask you", rediagnose_fit: "restart the diagnosis", set_status_reason: "correct the status line",
  clear_progress: "remove the progress note", close_task: "close a task" };

function stopReportPoll() { if (S.recTimer) { clearInterval(S.recTimer); S.recTimer = null; } }

function botLine(bot) {
  const cost = isNum(bot.cost_usd) && bot.calls ? ` · cost ${llmCost(bot.cost_usd, 3)}` : "";
  if (bot.status === "off") return "quick check only (no AI)";
  if (bot.status === "running") return `AI review running…${cost}`;
  if (bot.status === "skipped") return `AI review skipped: ${bot.reason}`;
  if (bot.status === "stopped") return `AI review stopped: ${bot.reason}${cost}`;
  return bot.calls ? `AI review done (${bot.calls} check${bot.calls === 1 ? "" : "s"})${cost}` : "AI review: no started business to check";
}

function findingEl(f) {
  return h("div", { class: `opsf ${f.applied ? "fixed" : "open"}` }, h("span", { class: "ic" }, f.applied ? "✓" : "!"),
    h("div", { class: "grow" }, h("b", null, f.problem), h("div", { class: "small dim" }, f.evidence),
      h("div", { class: "small" }, h("span", { class: f.applied ? "pos" : "gold" }, f.applied ? "Fixed: " : "Not fixed: "), f.fix)));
}

function actionEl(a) {
  const cls = a.applied ? "fixed" : a.rejected ? "rejected" : a.reported ? "open" : "info";
  return h("div", { class: `opsf bot ${cls}` }, h("span", { class: "ic" }, a.applied ? "✓" : a.rejected ? "✗" : a.reported ? "!" : "·"),
    h("div", { class: "grow" }, h("b", null, a.rejected ? `AI review proposed to ${PROPOSED[a.action] || a.action}` : `AI review ${DONE[a.action] || a.action}`),
      a.rejected ? h("span", { class: "badge HARD", style: { marginLeft: ".4rem" } }, "rejected") : null,
      h("div", { class: "small dim" }, a.note || "")));
}

function questionsLine(q) {
  if (!q || q.status === "off") return q && q.reason ? `question review off: ${q.reason}` : "";
  const cost = isNum(q.cost_usd) && q.calls ? ` · cost ${llmCost(q.cost_usd, 3)}` : "";
  const on = q.effort ? ` (${q.effort} reasoning)` : "";
  const counts = `${q.closed || 0} put away, ${q.kept || 0} kept${q.rejected ? `, ${q.rejected} refused by the safety rules` : ""}`;
  if (q.status === "running") return `question review running${on} — ${q.done || 0} of ${q.total || 0} businesses${cost}`;
  if (q.status === "skipped") return `question review skipped: ${q.reason}`;
  if (q.status === "stopped") return `question review stopped: ${q.reason} (${counts})${cost}`;
  return q.reviewed ? `question review${on}: ${counts} in ${q.reviewed} business${q.reviewed === 1 ? "" : "es"}${cost}`
    : "question review: no business had a question it may put away";
}
const reviewRunning = r => !!((r.bot && r.bot.status === "running") || (r.questions && r.questions.status === "running"));

function questionEl(x, words) {
  const cls = x.applied ? "fixed" : x.rejected ? "rejected" : "info";
  const head = h("b", null, linkQuestions(h("span", null, x.label || `Question #${x.id}`)));
  let reopen = null;
  if (x.applied && words && words.reopen) {
    reopen = h("button", { class: "btn sm ghost", style: { marginLeft: ".4rem" }, tip: words.reopen_tip, onclick: busy(async () => {
      try {
        await api(`tasks/${x.id}/reopen`, { body: { question_review: true } });
        reopen.replaceWith(h("span", { class: "small pos", style: { marginLeft: ".4rem" } }, String(words.reopened || "").replace("{id}", x.id)));
      } catch (e) {
        if (e.status === 409) reopen.replaceWith(h("span", { class: "small dim", style: { marginLeft: ".4rem" } }, e.message));
        else toast(e.message, "error");
      }
    }) }, words.reopen);
  }
  return h("div", { class: `opsf bot ${cls}` }, h("span", { class: "ic" }, x.applied ? "✓" : x.rejected ? "✗" : "·"),
    h("div", { class: "grow" }, h("div", { class: "row", style: { gap: 0, alignItems: "center" } }, head, reopen),
      x.note && !x.rejected ? h("div", { class: "small" }, x.note) : null,
      x.applied && x.evidence ? h("div", { class: "small dim" }, x.evidence) : null));
}

function keptEl(items, words) {
  if (!items.length) return null;
  return h("details", { class: "opsquiet", style: { marginTop: ".5rem" } },
    h("summary", { tip: "The questions the review read and left open — what each still needs" },
      `Kept ${items.length} question${items.length === 1 ? "" : "s"} — still for you`),
    items.map(x => questionEl(x, words)));
}

function renderReport(box, r) {
  box.innerHTML = "";
  const sm = r.summary || {}, bot = r.bot || {}, q = r.questions || null;
  const words = (q && q.words) || {};
  const qline = questionsLine(q);
  box.append(h("p", { class: "small dim", style: { margin: "0 0 .6rem" } },
    `${TRIGGER[r.trigger] || r.trigger} · ${when(r.started_at)} · ${r.quick === false ? "no quick check (switched off)"
      : bot.status === "off" && q && q.status !== "off" ? "quick check (no AI state review)" : botLine(bot)}${qline ? ` · ${qline}` : ""}`));
  box.append(h("div", { class: `banner ${sm.reported || sm.bot_reported ? "warn" : "success"}` }, h("div", { class: "grow" },
    sm.problems ? `${sm.problems} contradiction${sm.problems === 1 ? "" : "s"} found: ${sm.fixed} fixed automatically, ${sm.reported} reported.`
      : r.quick === false ? "" : "The quick check found no contradiction.",
    sm.bot_applied || sm.bot_rejected ? ` The AI review changed ${sm.bot_applied} thing${sm.bot_applied === 1 ? "" : "s"}${sm.bot_rejected ? `; ${sm.bot_rejected} of its proposals were rejected by the safety rules` : ""}.` : "",
    sm.bot_reported ? ` It found ${sm.bot_reported} problem${sm.bot_reported === 1 ? "" : "s"} it cannot fix — below.` : "",
    sm.q_closed ? ` The question review put away ${sm.q_closed} question${sm.q_closed === 1 ? "" : "s"} that no longer appl${sm.q_closed === 1 ? "ies" : "y"} (Reopen brings one back)${sm.q_rejected ? `; the safety rules refused ${sm.q_rejected} of its proposals` : ""}.`
      : q && q.status === "done" && q.reviewed ? " The question review found no open question to put away." : "")));
  if (bot.status === "running") {
    const done = r.businesses.filter(e => (e.bot || []).length).length;
    box.append(h("div", { class: "small dim" }, `The AI review is going through the businesses — ${done} of ${r.businesses.length} done.`),
      bar(r.businesses.length ? 100 * done / r.businesses.length : 0, true));
  } else if (q && q.status === "running") {
    box.append(h("div", { class: "small dim" }, `The question review reads every business's open questions on maximum reasoning — ${q.done || 0} of ${q.total || 0} done (a business with questions takes a minute or two).`),
      bar(q.total ? 100 * (q.done || 0) / q.total : 0, true));
  }
  const ql = S.qlast;
  if ((!q || q.status === "off") && ql && ql.id !== r.id) {
    box.append(h("p", { class: "small", style: { margin: ".6rem 0 0" } },
      `Last question review ${when(ql.started_at)} (${TRIGGER[ql.trigger] || ql.trigger}): ${ql.closed} put away, ${ql.kept} kept. `,
      h("a", { href: "#", tip: "Open that review's report", onclick: e => { e.preventDefault(); openReport(ql.id); } }, "Open it")));
  }
  const quiet = [];
  for (const e of r.businesses) {
    const acts = (e.bot || []).filter(a => !["looks_consistent", "skipped"].includes(a.action));
    const qs = e.questions || [], loud = qs.filter(x => x.applied || x.rejected), kept = qs.filter(x => !x.applied && !x.rejected);
    if (!e.findings.length && !acts.length && !loud.length) { quiet.push(e); continue; }
    box.append(h("div", { class: "card opsrep" },
      h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, h("a", { href: `#/b/${e.id}` }, e.name)),
        h("span", { class: "small muted" }, `${STATUS_TEXT[e.status] || e.status} · ${stageTitle(e.stage)}`)),
      e.findings.map(findingEl), acts.map(actionEl), loud.map(x => questionEl(x, words)), keptEl(kept, words)));
  }
  if ((r.global || []).length) box.append(h("div", { class: "card opsrep" }, h("h3", null, "Install-wide"), r.global.map(findingEl)));
  if (quiet.length) {
    box.append(h("details", { class: "opsquiet" }, h("summary", { tip: "Show the businesses where nothing contradicts and no question was put away" },
      `${quiet.length} business${quiet.length === 1 ? "" : "es"} — nothing to fix`),
      h("ul", { class: "small" }, quiet.map(e => {
        const note = (e.bot || []).find(a => a.note);
        const kept = (e.questions || []).filter(x => !x.applied && !x.rejected);
        const said = [note ? note.note : "", e.questions_note || ""].filter(Boolean).join(" · ");
        return h("li", null, h("b", null, e.name), said ? ` — ${said}` : "", keptEl(kept, words));
      }))));
  }
  if (!r.businesses.length && !(r.global || []).length) box.append(h("p", { class: "muted" }, "No business to review yet."));
}

function reportShell(title = "State review") {
  const box = h("div", null, h("p", { class: "muted" }, "Reviewing every business…"), bar(30, true));
  show("reconcile", h("div", null, h("h2", null, title), box,
    h("div", { class: "mfoot opsfoot" },
      h("button", { class: "btn", tip: "Check every business again with the fixed rules only — free, takes a second", onclick: busy(() => runReconcile(true)) }, "Quick check"),
      h("button", { class: "btn primary", tip: "The quick check, a short AI review of every business's state, then the question review: every open question read again on maximum reasoning, the ones that no longer apply put away — charged in credits", onclick: busy(() => runReconcile(false)) }, "Full review"),
      closeBtn())));
  return box;
}

function followReport(box, r) {
  stopReportPoll();
  renderReport(box, r);
  setBusy(reviewRunning(r));
  if (!reviewRunning(r)) return;
  S.recTimer = setInterval(async () => {
    try {
      const nr = await api(`ops/reconcile/${r.id}`);
      if (S.kind !== "reconcile") return stopReportPoll();
      renderReport(box, nr);
      if (!reviewRunning(nr)) { stopReportPoll(); setBusy(false); refresh(); }
    } catch {  }
  }, 2000);
}

function setBusy(on) { S.busy = on; if (S.recBtn) S.recBtn.classList.toggle("busy", !!on); }

async function runReconcile(deterministic) {
  const box = reportShell();
  setBusy(true);
  try {
    if (deterministic) S.qlast = ((await api("ops/reconcile").catch(() => null)) || {}).questions || null;
    const r = await api("ops/reconcile" + (deterministic ? "?deterministic=1" : ""), { body: {} });
    followReport(box, r);
    refresh();
  } catch (e) {
    setBusy(false);
    box.innerHTML = "";
    box.append(h("div", { class: "banner error" }, h("div", { class: "grow" }, e.message)));
  }
}

async function openReport(rid) {
  const box = reportShell();
  try {
    const { report, questions } = await api("ops/reconcile");
    S.qlast = questions || null;
    const shown = rid ? await api(`ops/reconcile/${rid}`) : report;
    if (shown) followReport(box, shown);
    else { box.innerHTML = ""; box.append(h("p", { class: "muted" }, "No review has run yet — press Quick check or Full review.")); }
  } catch (e) { box.innerHTML = ""; box.append(h("div", { class: "banner error" }, e.message)); }
}

export function initOps() {
  const host = $("#opsbar");
  if (!host) return;
  renderBar(host);
  const main = $("#main");
  if (main) new MutationObserver(keepBanner).observe(main, { childList: true });
  onBus("state", ev => { if (["resources", "reconcile"].includes(ev.text) || (ev.text === "tasks" && !ev.business_id)) refreshSoon(); });
  window.addEventListener("hashchange", onHash);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS);
  refresh().then(onHash);
}
