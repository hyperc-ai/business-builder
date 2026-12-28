import { api, h, toast, failed, busy, PAGE, stale, confirmAction, onBus, lifecycle, debounce, editing, safeUrl, modal,
  md } from "./core.js";
import { openRun } from "./console.js";
import { renderTimeline } from "./timeline.js";
import { sheet } from "./sheet.js";

const FOLLOW = ["runs", "business", "market"];

const CSS_V = "2";
function stylesheet() {
  sheet("scheme", CSS_V);
}

export async function renderScheme(box, b, opts = {}) {
  const nav = PAGE.nav;
  stylesheet();
  const v = await api(`businesses/${b.id}/scheme`);
  if (stale(nav)) return;
  draw(box, b, v, nav, opts);
  follow(box, b, nav, opts);
}

async function redraw(box, b, nav, opts) {
  if (stale(nav) || !box.isConnected) return;
  let v;
  try { v = await api(`businesses/${b.id}/scheme`); }
  catch { return; }
  if (stale(nav) || !box.isConnected) return;
  draw(box, b, v, nav, opts);
}

function follow(box, b, nav, opts) {
  const life = lifecycle(box);
  const list = FOLLOW;
  const run = () => {
    if (!life.alive() || !box.isConnected) return;
    if (editing(box)) { soon(); return; }
    redraw(box, b, nav, opts);
  };
  const soon = debounce(run, 800);
  life.on(onBus("state", ev => { if (ev.business_id === b.id && list.includes(ev.text)) soon(); }));
}

function draw(box, b, v, nav, opts) {
  const compact = !!opts.compact;
  const rows = v.rows || [];
  const tlSlot = v.timeline ? h("div", { class: "sc-tl" }) : null;
  let tlp = null;
  const card = h("section", { class: `card sc-card sc-s-${v.state}` + (compact ? " sc-compact" : ""), "aria-label": v.title,
      "data-state": v.state },
    h("div", { class: "sc-head" }, h("div", { class: "sc-titles" }, h("h3", null, v.title), instrumentChip(v.instrument)),
      v.chip ? h("span", { class: `sc-chip sc-state t-${v.tone}` }, v.chip) : null),
    v.summary ? h("p", { class: "sc-summary" }, v.summary) : null,
    v.stale_line ? h("p", { class: "small sc-line sc-stale" }, v.stale_line) : null,
    v.draft_line ? h("p", { class: "small muted sc-line sc-draftline" }, v.draft_line) : null,
    tlSlot,
    rows.length ? table(v, rows, n => tlp && tlp.highlight(n)) : null,
    v.empty ? h("p", { class: "small sc-empty" }, h("b", null, v.empty.label), h("span", { class: "muted" }, v.empty.text)) : null,
    !compact && (v.warnings || []).length ? h("div", { class: "sc-warn", "data-notes": "warnings" },
      h("div", { class: "sc-wtitle" }, v.warnings_label), h("ul", null, v.warnings.map(w => h("li", null, w)))) : null,
    v.running ? h("p", { class: "small sc-running" }, h("a", { href: "#", class: "gold",
      onclick: e => { e.preventDefault(); openRun(v.running.run_id); } }, v.running.label)) : null,
    compact ? null : actionsView(box, b, v, nav, opts),
    footer(v));
  box.replaceChildren(card);
  if (tlSlot) tlp = renderTimeline(tlSlot, v.timeline, b.id, { onStep: n => {
    for (const tr of card.querySelectorAll(".sc-table tbody tr")) tr.classList.toggle("sc-hl", n !== null && tr.dataset.n === String(n));
  } });
}

const SVG = "http://www.w3.org/2000/svg";
const GLYPHS = {
  asset: [["path", { d: "m12 2.5 9 4.7v9.6l-9 4.7-9-4.7V7.2zM3 7.2l9 4.8 9-4.8M12 12v9.5M7.5 4.9l9 4.7" }]],
  attempt: [["circle", { cx: 11, cy: 13, r: 8.4 }], ["circle", { cx: 11, cy: 13, r: 4.6 }],
    ["path", { d: "m11 13 9-9m-3 1 .3-3 2 2 2 2-3 .3" }]],
  account: [["ellipse", { cx: 10, cy: 6, rx: 7, ry: 3 }], ["path", { d: "M3 6v4c0 1.7 3.1 3 7 3M3 10v4c0 1.7 3.1 3 7 3M17 6v2" }],
    ["ellipse", { cx: 15, cy: 13, rx: 6, ry: 2.7 }], ["path", { d: "M9 13v5c0 1.5 2.7 2.7 6 2.7s6-1.2 6-2.7v-5" }]],
  cover: [["path", { d: "M3 7h16m-4-4 4 4-4 4M21 17H5m4-4-4 4 4 4" }]],
};

function glyph(key) {
  const shapes = GLYPHS[key];
  if (!shapes) return h("span", { class: "sc-instr-pic", "aria-hidden": "true" }, h("span", { class: "sc-instr-dot" }));
  const s = document.createElementNS(SVG, "svg");
  for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", class: "sc-instr-glyph", focusable: "false" })) s.setAttribute(k, v);
  for (const [tag, attrs] of shapes) {
    const e = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
    s.appendChild(e);
  }
  return h("span", { class: "sc-instr-pic", "aria-hidden": "true" }, s);
}

function instrumentChip(inst) {
  if (!inst) return null;
  if (inst.none) {
    return h("a", { class: "sc-instr sc-instr-none", href: inst.url, tip: inst.tip || null, "data-none": "1" },
      h("span", { class: "sc-instr-pic", "aria-hidden": "true" }, h("span", { class: "sc-instr-dot" })),
      h("span", { class: "sc-instr-name" }, inst.label));
  }
  const sup = inst.support || "unsupported";
  return h("a", { class: `sc-instr base-${inst.base_key || "none"} sup-${sup}` + (inst.stale ? " sc-instr-stale" : "")
      + (inst.violation ? " sc-instr-violation" : ""),
      href: inst.url, tip: inst.tip || null, "data-route": inst.route, "data-base": inst.base || null,
      "data-support": sup, "data-stale": inst.stale ? "1" : null },
    glyph(inst.base_key), h("span", { class: "sc-instr-l" }, inst.label), h("b", { class: "sc-instr-name" }, inst.title),
    inst.shortname ? h("code", { class: "sc-instr-short" }, inst.shortname) : null,
    inst.support_label ? h("span", { class: `sc-instr-sup sup-${sup}`, tip: inst.support_tip || null }, inst.support_label) : null);
}

function table(v, rows, light) {
  const c = v.columns || {};
  const cols = [c.step, c.party, c.side, c.website, c.what, c.next];
  return h("div", { class: "sc-wrap" }, h("table", { class: "t sc-table" },
    h("thead", null, h("tr", null, cols.map((x, i) => h("th", { scope: "col", class: i === 0 ? "num" : null }, x)))),
    h("tbody", null, rows.map(r => h("tr", { "data-n": r.n, "data-side": r.side, "data-status": r.status, class: r.live ? null : "sc-notlive",
        onmouseenter: () => light(r.n), onmouseleave: () => light(null) },
      h("td", { class: "num sc-n" }, String(r.n)),
      h("td", { class: "sc-party" }, h("b", { class: "sc-pname" }, r.party),
        r.meta_label || (!r.live && r.status_label) ? h("div", { class: "sc-meta" },
          r.meta_label ? h("span", { class: "tiny muted" }, r.meta_label) : null,
          !r.live && r.status_label ? h("span", { class: `sc-chip sc-status t-${r.status_tone}` }, r.status_label) : null) : null,
        r.vault_label ? h("div", { class: `tiny sc-vault${r.vault_ok ? " muted" : " gold"}` }, r.vault_label) : null),
      h("td", { class: "sc-side" + (r.side === "none" ? " sc-noside" : "") }, h("span", { class: `sc-chip sd-${r.side}`, tip: r.side_tip || null }, r.side_label)),
      h("td", { class: "sc-web" + (safeUrl(r.url) ? "" : " sc-nosite"), "data-label": c.website }, site(r, v)),
      h("td", { class: "sc-what", "data-label": c.what }, r.what),
      h("td", { class: "sc-next" + (r.end ? " sc-end" : ""), "data-label": c.next }, r.next))))));
}

function site(r, v) {
  const u = safeUrl(r.url);
  return u ? h("a", { class: "sc-link", href: u, target: "_blank", rel: "noopener noreferrer", title: u }, r.host || u, " ↗")
    : h("span", { class: "muted" }, v.no_site || "—");
}

function actionsView(box, b, v, nav, opts) {
  const buttons = [], below = [];
  for (const a of v.actions || []) {
    if (a.action !== "scheme") continue;
    buttons.push(h("button", { class: "btn sm sc-update", disabled: a.disabled || null, tip: a.why || a.tip, onclick: busy(async () => {
      const c = a.confirm || {};
      const ok = await confirmAction({ title: c.title || a.label, text: c.text, okText: c.ok || a.label, okTip: a.tip, steer: !!a.steer });
      if (!ok) return;
      const r = await api(a.route, { body: { ...a.body, steer: ok.steer || "" } });
      if (r && r.ok === false) { toast(r.detail || a.why || a.label, "error"); await redraw(box, b, nav, opts); return; }
      toast(a.done, "success");
      if (r && r.run_id) openRun(r.run_id);
      await redraw(box, b, nav, opts);
    }) }, a.label));
    if (a.disabled && a.why && !v.running) below.push(h("div", { class: "tiny muted sc-why" }, a.why));
  }
  if (!buttons.length) return null;
  return h("div", { class: "sc-acts" }, h("div", { class: "row" }, buttons), below);
}

function footer(v) {
  if (!v.age_label && !v.file) return null;
  const f = v.file;
  return h("p", { class: "tiny muted sc-foot" }, v.age_label || null, v.age_label && f ? " · " : null,
    f ? h("a", { href: "#", class: "sc-file", tip: f.tip || f.action, onclick: e => { e.preventDefault(); openFile(f); } }, f.label) : null);
}

async function openFile(f) {
  try {
    const r = await api(f.url);
    let m = null;
    try { m = await import("./menus.js"); } catch { m = null; }
    if (m && typeof m.fileModal === "function") { m.fileModal(r); return; }
    let close = null;
    close = modal(h("div", null, h("h2", null, r.name), h("div", { class: "md sc-filebody", html: md(r.text) }),
      h("div", { class: "mfoot" }, h("button", { class: "btn", onclick: () => close && close() }, f.close || "Close"))), { wide: true });
  } catch (e) { failed(e); }
}
