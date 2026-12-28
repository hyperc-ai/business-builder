import { api, busy, h, isNum, liveAgo, toast } from "./core.js";

const POLL_MS = 5000;
const PREFS = "hcb.procs";
const COLS = [
  ["name", "Process", false, "The program's name — its full command line is in the info pane (ⓘ)"],
  ["owner", "Started by", false, "Who started it, from what the app records: its robots, collectors, monitors, browsers, services — or not the app"],
  ["cpu", "% CPU", true, "Its share of one CPU core over the last few seconds: 100% is one whole core"],
  ["mem", "Memory", true, "Its RAM plus its own swap"],
  ["threads", "Threads", true, "Its threads"],
  ["age", "Running for", true, "How long since it started"],
  ["pid", "PID", true, "Its process number"],
  ["user", "User", false, "The Unix user it runs as"],
];
const NUMERIC = new Set(COLS.filter(c => c[2]).map(c => c[0]));
const ICON = {
  stop: '<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="10" cy="10" r="7.6"/><path d="M7.2 7.2l5.6 5.6M12.8 7.2l-5.6 5.6"/></svg>',
  info: '<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="10" cy="10" r="7.6"/><path d="M10 9v5"/><circle cx="10" cy="6.3" r=".5" fill="currentColor"/></svg>',
  tree: '<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M4 4h5M8 10h8M8 16h8M5 4v12h3M5 10h3"/></svg>',
  search: '<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5"/><path d="M12.4 12.4L17 17"/></svg>',
};

function fmtBytes(n) {
  if (!isNum(n)) return "—";
  for (const [u, s] of [["TB", 1e12], ["GB", 1e9], ["MB", 1e6], ["KB", 1e3]]) {
    if (Math.abs(n) >= s) { const v = n / s; return `${v < 100 ? v.toFixed(1) : Math.round(v)} ${u}`; }
  }
  return `${Math.round(n)} B`;
}
function fmtAge(s) {
  s = Math.max(0, Math.floor(s || 0));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor(s % 86400 / 3600)} h`;
}
const fmtCpu = v => isNum(v) ? v.toFixed(1) : "…";
const fmtCpuTime = s => s < 60 ? `${s.toFixed(2)} s` : fmtAge(s);
const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

function loadPrefs() {
  try { return JSON.parse(localStorage.getItem(PREFS) || "{}") || {}; } catch { return {}; }
}
function savePrefs(P) {
  try { localStorage.setItem(PREFS, JSON.stringify({ scope: P.scope, tree: P.tree, sort: P.sort, dir: P.dir })); } catch {  }
}

export function processManager() {
  const saved = loadPrefs();
  const P = {
    scope: saved.scope === "all" ? "all" : "app", tree: !!saved.tree,
    sort: COLS.some(c => c[0] === saved.sort) ? saved.sort : "cpu", dir: saved.dir === 1 ? 1 : -1,
    q: "", sel: null, info: false, data: null, err: "", collapsed: new Set(), timer: null, seen: false, sheet: null,
  };

  const stopBtn = h("button", { class: "pmtool", "aria-label": "Stop the selected process", html: ICON.stop,
    tip: "Stop the selected process (Delete)", onclick: () => openSheet() });
  const infoBtn = h("button", { class: "pmtool", "aria-label": "Information about the selected process", "aria-pressed": "false",
    html: ICON.info, tip: "Information about the selected process (double-click a row)", onclick: () => { P.info = !P.info; paint(); } });
  const segApp = h("button", { role: "radio", tip: "What the app and its robots started — and the app itself", onclick: () => setScope("app") }, "App's");
  const segAll = h("button", { role: "radio", tip: "Every process of this workspace, the system's and your own included", onclick: () => setScope("all") }, "All");
  const treeBtn = h("button", { class: "pmtool", "aria-label": "Show as a tree", "aria-pressed": "false", html: ICON.tree,
    tip: "Show each process under the one that started it", onclick: () => { P.tree = !P.tree; savePrefs(P); paint(); } });
  const search = h("input", { type: "search", placeholder: "Search", "aria-label": "Search processes",
    oninput: () => { P.q = search.value.trim().toLowerCase(); paint(); } });
  const toolbar = h("div", { class: "pmbar" },
    h("div", { class: "pmtools" }, stopBtn, infoBtn),
    h("div", { class: "pmseg", role: "radiogroup", "aria-label": "Which processes" }, segApp, segAll),
    treeBtn,
    h("label", { class: "pmsearch" }, h("span", { html: ICON.search }), search));

  const head = h("tr");
  const body = h("tbody");
  const scroller = h("div", { class: "tablewrap pmwrap", tabindex: "0", autofocus: true, "aria-label": "Processes", onkeydown: onKey },
    h("table", { class: "t pmt" }, h("thead", null, head), body));
  const infoPane = h("div", { class: "pminfo", hidden: true });
  const foot = h("div", { class: "pmfoot tiny muted" });
  const msg = h("div");
  const stage = h("div", { class: "pmstage" }, scroller, infoPane);
  const el = h("div", { class: "card pmcard", style: { marginTop: "14px" } },
    h("div", { class: "row spread pmhead" }, h("div", null, h("h3", { style: { margin: 0 } }, "Processes"),
      h("div", { class: "small dim" }, "Who started each one — stop one with ⓧ, and tell its robot why.")), toolbar),
    msg, stage, foot);

  function setScope(s) { if (P.scope === s) return; P.scope = s; savePrefs(P); P.data = null; paint(); load(); }

  function headRow() {
    head.replaceChildren(...COLS.map(([k, label, num, tip]) => {
      const on = P.sort === k;
      return h("th", { class: (num ? "num " : "") + (on ? "on" : ""), tip, "aria-sort": on ? (P.dir < 0 ? "descending" : "ascending") : null },
        h("button", { class: "pmsort", onclick: () => { if (P.sort === k) P.dir = -P.dir; else { P.sort = k; P.dir = NUMERIC.has(k) ? -1 : 1; } savePrefs(P); paint(); } },
          label, on ? h("span", { class: "pmarrow" }, P.dir < 0 ? "▾" : "▴") : null));
    }));
  }

  const keyOf = (r, k) => k === "owner" ? `${r.owner.label} ${r.owner.business || ""}`.toLowerCase()
    : k === "name" || k === "user" ? String(r[k] || "").toLowerCase() : (isNum(r[k]) ? r[k] : -1);
  function cmp(a, b) {
    const x = keyOf(a, P.sort), y = keyOf(b, P.sort);
    return (x < y ? -1 : x > y ? 1 : a.pid - b.pid) * P.dir;
  }
  const matches = r => !P.q || [r.name, r.cmd, r.owner.label, r.owner.business, r.user, String(r.pid)]
    .some(x => x && String(x).toLowerCase().includes(P.q));

  function ordered() {
    const rows = (P.data && P.data.rows) || [];
    if (!P.tree) return rows.filter(matches).sort(cmp).map(r => ({ r, d: 0, hit: true }));
    const by = new Map(rows.map(r => [r.pid, r]));
    let keep = rows;
    if (P.q) {
      const k = new Set();
      for (const r of rows.filter(matches)) for (let p = r; p && !k.has(p.pid); p = by.get(p.ppid)) k.add(p.pid);
      keep = rows.filter(r => k.has(r.pid));
    }
    const kept = new Set(keep.map(r => r.pid)), kids = new Map();
    for (const r of keep) { const p = kept.has(r.ppid) ? r.ppid : 0; (kids.get(p) || kids.set(p, []).get(p)).push(r); }
    const out = [];
    const walk = (p, d) => { for (const r of (kids.get(p) || []).sort(cmp)) { out.push({ r, d, n: (kids.get(r.pid) || []).length, hit: matches(r) }); if (!P.collapsed.has(r.pid)) walk(r.pid, d + 1); } };
    walk(0, 0);
    return out;
  }

  function ownerCell(o) {
    return h("td", { class: "small", tip: o.detail },
      h("span", { class: `pmown k-${o.kind}` }, h("i"), o.label),
      o.business ? h("span", { class: "muted" }, " · ", o.business_id ? h("a", { href: `#/b/${o.business_id}` }, o.business) : o.business) : null);
  }

  function paintRows() {
    const list = ordered();
    const sel = P.sel && list.find(x => x.r.pid === P.sel.pid && x.r.start_ticks === P.sel.start);
    if (P.sel && P.data && !sel) P.sel = null;
    body.replaceChildren(...list.map(({ r, d, n, hit }) => {
      const on = P.sel && P.sel.pid === r.pid;
      const twisty = P.tree && n ? h("button", { class: "pmtw", "aria-label": P.collapsed.has(r.pid) ? "Show the processes under it" : "Hide the processes under it",
        onclick: e => { e.stopPropagation(); P.collapsed.has(r.pid) ? P.collapsed.delete(r.pid) : P.collapsed.add(r.pid); paint(); } },
      P.collapsed.has(r.pid) ? "▸" : "▾") : P.tree ? h("span", { class: "pmtw" }) : null;
      return h("tr", { class: `pmrow${on ? " sel" : ""}${r.owner.left ? " left" : ""}${r.state === "Z" ? " zombie" : ""}${hit ? "" : " ctx"}`, "aria-selected": on ? "true" : "false",
        onclick: () => select(r), ondblclick: () => { select(r); P.info = true; paint(); } },
        h("td", { class: "pmname", title: r.cmd, style: P.tree ? { paddingLeft: `${0.5 + d * 1.05}rem` } : null }, twisty, r.name),
        ownerCell(r.owner),
        h("td", { class: `num${isNum(r.cpu) && r.cpu >= 80 ? " hot" : ""}` }, fmtCpu(r.cpu)),
        h("td", { class: "num" }, fmtBytes(r.mem)),
        h("td", { class: "num" }, String(r.threads)),
        h("td", { class: "num small" }, fmtAge(r.age)),
        h("td", { class: "num small" }, String(r.pid)),
        h("td", { class: "small dim" }, r.user));
    }));
    if (!list.length) body.append(h("tr", null, h("td", { colspan: COLS.length, class: "muted small" },
      !P.data ? "Listing…" : P.q ? "No process matches." : "Nothing running.")));
    return list;
  }

  function current() {
    return P.sel && P.data && P.data.rows.find(r => r.pid === P.sel.pid && r.start_ticks === P.sel.start);
  }
  function select(r) { P.sel = r ? { pid: r.pid, start: r.start_ticks } : null; paint(); }

  function paintInfo() {
    const r = current();
    infoPane.hidden = !P.info;
    infoBtn.setAttribute("aria-pressed", P.info ? "true" : "false");
    if (!P.info) return;
    if (!r) { infoPane.replaceChildren(h("p", { class: "muted small" }, "Select a process to see its information.")); return; }
    const parent = P.data.rows.find(x => x.pid === r.ppid);
    const o = r.owner;
    infoPane.replaceChildren(
      h("div", { class: "row spread" }, h("div", null, h("b", null, r.name), h("span", { class: "muted" }, ` · pid ${r.pid} · ${r.state_words}`)),
        h("div", { class: "row" },
          o.business_id ? h("a", { class: "btn sm ghost", href: `#/b/${o.business_id}`, tip: "Open the business that started it" }, "Open the business") : null,
          h("button", { class: "btn sm danger", disabled: r.can_stop ? null : true, tip: r.stop_refusal || "Stop it — you can tell its robot why", onclick: () => openSheet() }, "Stop…"))),
      h("p", { class: "small", style: { margin: ".35rem 0" } }, h("span", { class: `pmown k-${o.kind}` }, h("i"), o.label), " — ", o.detail),
      h("pre", { class: "pmcmd" }, r.cmd),
      h("dl", { class: "kv pmkv" },
        h("dt", null, "Parent"), h("dd", null, parent ? h("button", { class: "linklike", tip: "Select it", onclick: () => select(parent) }, `${parent.name} (${parent.pid})`) : String(r.ppid)),
        h("dt", null, "Processes under it"), h("dd", null, String(r.descendants)),
        h("dt", null, "Started"), h("dd", null, new Date(r.started * 1000).toLocaleString(), " (", fmtAge(r.age), " ago)"),
        h("dt", null, "CPU time"), h("dd", null, fmtCpuTime(r.cpu_time)),
        h("dt", null, "Memory"), h("dd", null, `${fmtBytes(r.rss)} RAM`, r.swap ? ` + ${fmtBytes(r.swap)} swap` : ""),
        h("dt", null, "Threads"), h("dd", null, String(r.threads)),
        h("dt", null, "Process group"), h("dd", null, String(r.pgid)),
        h("dt", null, "User"), h("dd", null, r.user)));
  }

  function paintFoot() {
    const d = P.data;
    if (!d) { foot.replaceChildren(); return; }
    const t = d.totals, s = t.shown;
    foot.replaceChildren(
      h("span", null, P.scope === "all" ? plural(s.processes, "process", "processes") : `${plural(s.processes, "process", "processes")} of ${t.all.processes.toLocaleString()}`),
      h("span", null, plural(s.threads, "thread", "threads")),
      h("span", { tip: `100% is one core${isNum(d.cores) ? ` — ${d.cores} cores here: ${d.cores * 100}% in all` : ""}` }, `CPU ${Math.round(s.cpu)}%`),
      h("span", null, `Memory ${fmtBytes(s.mem)}`),
      h("span", null, "listed ", liveAgo(d.sampled_at), ` · every ${POLL_MS / 1000} s`));
  }

  function paint() {
    segApp.setAttribute("aria-checked", P.scope === "app" ? "true" : "false");
    segAll.setAttribute("aria-checked", P.scope === "all" ? "true" : "false");
    treeBtn.setAttribute("aria-pressed", P.tree ? "true" : "false");
    headRow();
    paintRows();
    const r = current();
    stopBtn.disabled = !(r && r.can_stop);
    stopBtn.setAttribute("title", r ? (r.can_stop ? `Stop “${r.name}” (pid ${r.pid})` : r.stop_refusal) : "Select a process to stop it");
    paintInfo();
    paintFoot();
    msg.replaceChildren(...(P.err ? [h("div", { class: "banner error small" }, P.err)] : []));
  }

  function onKey(e) {
    if (P.sheet || e.target !== scroller) return;
    const list = ordered();
    const i = list.findIndex(x => P.sel && x.r.pid === P.sel.pid);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = list[Math.max(0, Math.min(list.length - 1, i < 0 ? 0 : i + (e.key === "ArrowDown" ? 1 : -1)))];
      if (n) { select(n.r); body.querySelector("tr.sel")?.scrollIntoView({ block: "nearest" }); }
    } else if ((e.key === "Delete" || e.key === "Backspace") && current()) { e.preventDefault(); openSheet(); }
    else if (e.key === "Enter" && current()) { e.preventDefault(); P.info = !P.info; paint(); }
  }

  function openSheet() {
    const r = current();
    if (!r || !r.can_stop || P.sheet) return;
    const o = r.owner;
    let mode = "none";
    const tree = r.descendants ? h("input", { type: "checkbox", checked: true }) : null;
    const text = h("textarea", { rows: 4, maxlength: 4000, value: r.tell_draft || "", disabled: true,
      "aria-label": "The words for the robot" });
    const radio = (m, label, hint) => h("label", { class: "pmradio" },
      h("input", { type: "radio", name: "pmtell", value: m, checked: m === "none", onchange: () => { mode = m; text.disabled = m === "none"; } }),
      h("span", null, h("b", null, label), hint ? h("span", { class: "dim" }, ` — ${hint}`) : null));
    const out = h("div");
    const go = force => busy(async () => {
      out.replaceChildren();
      const tell = mode === "none" ? null : { mode, text: text.value.trim() };
      try {
        const res = await api(`ops/processes/${r.pid}/stop`, { body: { start: r.start_ticks, force, tree: !!(tree && tree.checked), tell } });
        toast(res.said, res.ended || res.force ? "success" : "info", 7000);
        if (res.tell) toast(res.tell.ok ? res.tell.said : `The robot was not told: ${res.tell.error}`, res.tell.ok ? "success" : "error", 9000);
        closeSheet();
        load();
      } catch (e) { out.append(h("div", { class: "banner error small" }, e.message)); }
    });
    const cancel = h("button", { class: "btn ghost", onclick: () => closeSheet() }, "Cancel");
    const sheet = h("div", { class: "pmsheet", role: "alertdialog", "aria-labelledby": "pmsheet-t", onkeydown: e => {
      if (e.key === "Escape") { e.preventDefault(); closeSheet(); }
    } },
      h("div", { class: "pmsheet-in" },
        h("div", { class: "pmsheet-ic", html: ICON.stop }),
        h("div", { class: "grow" },
          h("h3", { id: "pmsheet-t" }, `Stop “${r.name}” (pid ${r.pid})?`),
          h("p", { class: "small" }, h("span", { class: `pmown k-${o.kind}` }, h("i"), o.label), " — ", o.detail),
          h("p", { class: "small dim" }, "Stop asks it to end, so it can save its work first; Force stop ends it at once. ",
            `It uses ${fmtBytes(r.mem)} and ${fmtCpu(r.cpu)}% CPU, running for ${fmtAge(r.age)}.`),
          tree ? h("label", { class: "pmradio" }, tree, h("span", null, `Also stop the ${plural(r.descendants, "process", "processes")} under it`)) : null,
          o.can_tell ? h("fieldset", { class: "pmtell" }, h("legend", null, `Tell the robot of ${o.business}`),
            radio("none", "Don't tell it"),
            radio("note", "Leave a note", "it reads it at the start of its next step; nothing it does is interrupted"),
            radio("steer", "Instruct it now", "its current step is replaced by one that works on this"),
            text) : null,
          out,
          h("div", { class: "mfoot" }, cancel,
            h("button", { class: "btn danger", tip: "End it at once (SIGKILL): it cannot save anything first", onclick: go(true) }, "Force stop"),
            h("button", { class: "btn primary", autofocus: true, tip: "Ask it to end (SIGTERM)", onclick: go(false) }, "Stop")))));
    P.sheet = sheet;
    stage.setAttribute("inert", "");
    el.append(sheet);
    sheet.querySelector("[autofocus]").focus();
  }
  function closeSheet() {
    if (!P.sheet) return;
    P.sheet.remove();
    P.sheet = null;
    stage.removeAttribute("inert");
    scroller.focus({ preventScroll: true });
  }

  let inflight = false;
  async function load() {
    if (inflight) return;
    inflight = true;
    try {
      P.data = await api(`ops/processes?scope=${P.scope}`);
      P.err = "";
    } catch (e) { P.err = `The processes could not be listed: ${e.message}`; }
    finally { inflight = false; }
    paint();
  }
  function tick() {
    clearTimeout(P.timer);
    if (el.isConnected) P.seen = true;
    else if (P.seen) return;
    if (!document.hidden && el.isConnected) load();
    P.timer = setTimeout(tick, POLL_MS);
  }
  paint();
  return { el, start: tick };
}
