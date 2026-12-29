import { api, h, toast, failed, busy, modal, confirmAction, PAGE, stale, onBus, lifecycle, debounce, liveAgo,
  liveUntil, isNum, sw, editing, drafts, restoreDrafts } from "./core.js";
import { policyItem, policyLines } from "./policylines.js";
import { sheet } from "./sheet.js";

const CSS_V = "1";

export function stylesheet() {
  sheet("exit", CSS_V);
}

const DASH = "—";
const UNIT_S = { s: 1, m: 60, h: 3600, d: 86400 };
const OPEN = new Map();
const LOUD = ["member", "broken"];

const fill = (tpl, vals) => String(tpl ?? "").replace(/\{(\w+)\}/g, (m, k) =>
  vals && vals[k] !== undefined && vals[k] !== null ? String(vals[k]) : m);
const money = v => isNum(v) ? (Math.abs(v) >= 0.01 || v === 0
  ? v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : String(+v.toPrecision(6))) : DASH;
const qty = v => isNum(v) ? (Number.isInteger(v) ? v.toLocaleString("en-US") : String(+v.toPrecision(6))) : DASH;
const stamp = ts => isNum(ts) ? new Date(ts * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC" : DASH;
const errText = e => {
  const d = e && e.detail;
  if (d && typeof d === "object" && Array.isArray(d.errors)) return d.errors.join("\n");
  if (typeof d === "string") return d;
  return String((e && e.message) || e || "");
};
function split(sec) {
  if (!isNum(sec) || sec <= 0) return ["", "m"];
  for (const u of ["d", "h", "m"]) {
    const n = sec / UNIT_S[u];
    if (n >= 1 && Math.abs(n - Math.round(n)) < 1e-9) return [String(Math.round(n)), u];
  }
  return [String(+sec.toPrecision(6)), "s"];
}
function kept(bid, key, d) {
  const k = `${bid}:${key}`;
  if (OPEN.get(k)) d.open = true;
  d.addEventListener("toggle", () => { if (d.open) OPEN.set(k, true); else OPEN.delete(k); });
  return d;
}
function put(el, ...kids) {
  for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false) el.append(k);
  return el;
}
function section(id, title, ...extra) {
  return h("section", { class: "card ex-sec", "data-sec": id },
    h("div", { class: "ex-sh" }, h("h3", null, title), ...extra));
}
function clamp(text, W, cls = "") {
  const more = h("button", { class: "ex-more", type: "button", hidden: true, "aria-expanded": "false" }, W.more);
  const box = h("div", { class: "ex-cl" + (cls ? ` ${cls}` : "") }, h("span", { class: "ex-ct" }, text), more);
  more.addEventListener("click", () => {
    const open = box.toggleAttribute("data-open");
    more.textContent = open ? W.less : W.more;
    more.setAttribute("aria-expanded", open ? "true" : "false");
  });
  return box;
}
function fit(root) {
  for (const box of root.querySelectorAll(".ex-cl:not([data-open])")) {
    const t = box.querySelector(".ex-ct"), more = box.querySelector(".ex-more");
    if (t && more && t.getClientRects().length) more.hidden = !(t.scrollHeight > t.clientHeight + 1);
  }
}

export async function renderExit(box, b, V) {
  stylesheet();
  const nav = PAGE.nav;
  const v = await api(`businesses/${b.id}/exit`);
  if (stale(nav)) return;
  const root = h("div", { class: "ex-tab", "data-bid": b.id });
  box.appendChild(root);
  const ctx = { b, nav, root, V };
  ctx.reload = async (nv = null) => {
    if (stale(nav) || (ctx.drawn && !root.isConnected)) return;
    if (!nv) {
      try { nv = await api(`businesses/${b.id}/exit`); } catch { return; }
      if (stale(nav) || (ctx.drawn && !root.isConnected)) return;
    }
    const saved = drafts(root);
    draw(root, nv, ctx);
    restoreDrafts(root, saved);
  };
  root.addEventListener("toggle", () => fit(root), true);
  draw(root, v, ctx);
  follow(ctx);
}

function follow(ctx) {
  const life = lifecycle(ctx.root);
  const later = debounce(() => {
    if (!life.alive() || !ctx.root.isConnected) return;
    if (editing(ctx.root)) { later(); return; }
    ctx.reload();
  }, 700);
  life.on(onBus("state", ev => { if (ev.business_id === ctx.b.id && ev.text === "instrument") later(); }));
  life.every(20000, () => {
    const st = ctx.v && ctx.v.service && ctx.v.service.state;
    if (["ok", "starting", "degraded", "down"].includes(st) && !editing(ctx.root)) refreshService(ctx);
  });
}

async function refreshService(ctx) {
  let nv;
  try { nv = await api(`businesses/${ctx.b.id}/exit`); } catch { return; }
  if (stale(ctx.nav) || !ctx.root.isConnected) return;
  const old = ctx.root.querySelector(".ex-sec[data-sec=service]");
  ctx.v = nv;
  if (old) { old.replaceWith(old.closest(".ex-hf") ? inFold(serviceSec(nv, nv.words, ctx)) : serviceSec(nv, nv.words, ctx)); fit(ctx.root); }
}

function draw(root, v, ctx) {
  ctx.v = v;
  ctx.drawn = true;
  const W = v.words;
  const tile = sec => { sec.classList.add("ex-tile"); return sec; };
  root.replaceChildren();
  put(root,
    statusSec(v, W, ctx),
    toSetSec(v, W, ctx),
    contentSec(v, W, ctx),
    positionsSec(v, W, ctx),
    h("div", { class: "ex-tiles", "data-sec": "tiles" }, tile(switchSec(v, W, ctx)), gateTile(v, W, ctx), tile(scheduleSec(v, W, ctx))),
    howSec(v, W, ctx));
  requestAnimationFrame(() => fit(root));
}

function statusSec(v, W, ctx) {
  const s = v.status || {};
  const tone = s.tone || "off";
  return h("section", { class: "card ex-sec ex-status", "data-sec": "status", "data-state": s.state || null, "data-tone": tone },
    h("div", { class: "ex-shead" },
      s.pill ? h("span", { class: "ex-pill", "data-tone": tone }, s.pill) : null,
      h("h3", { class: "ex-head" }, s.head || "")),
    s.line ? clamp(s.line, W, "ex-sline") : null,
    facts(v, W),
    statusAction(s, W, ctx),
    (s.alerts || []).length ? h("ul", { class: "ex-alerts" }, s.alerts.map(a => h("li", null, clamp(a, W)))) : null);
}

function facts(v, W) {
  const S = v.service || {};
  if (!isNum(S.last_cycle_at)) return null;
  return h("p", { class: "small dim ex-facts" },
    h("span", null, h("i", { class: "ex-fdot", "data-dot": S.dot || "grey", "aria-hidden": "true" }), S.words),
    h("span", null, `${W.last_cycle} `, liveAgo(S.last_cycle_at)),
    isNum(S.next_at) ? h("span", null, `${W.next_label} `, liveUntil(S.next_at, { done: DASH })) : null,
    S.verify_text ? h("span", null, S.verify_text) : null);
}

function statusAction(s, W, ctx) {
  const a = s.action;
  if (!a || !a.label) return null;
  const cls = "btn sm ex-sbtn" + (LOUD.includes(s.tone) ? " primary" : "");
  if (a.op === "link") return h("div", { class: "ex-sact" }, h("a", { class: cls, href: a.href || "#", "data-op": a.op }, a.label));
  const bid = ctx.b.id;
  const ops = {
    build: async () => {
      try {
        const r = await api(`businesses/${bid}/exit/build`, { body: { steer: "" } });
        toast(W.build_queued, "success");
        ctx.reload(r && r.view);
      } catch (e) { failed(e); }
    },
    start: async () => {
      try { await api(`businesses/${bid}/exit/service/start`, { body: {} }); } catch (e) { failed(e); }
      await ctx.reload();
    },
    run: () => import("./console.js").then(m => m.openRun(a.run_id)).catch(() => {}),
  };
  if (!ops[a.op]) return null;
  return h("div", { class: "ex-sact" }, h("button", { class: cls, type: "button", "data-op": a.op, onclick: busy(ops[a.op]) }, a.label));
}

function instrumentSec(v, W, ctx) {
  const I = v.instrument;
  const sec = section("instrument", W.sections.instrument);
  if (!I) {
    put(sec, h("p", { class: "ex-none" }, v.no_instrument),
      h("a", { class: "btn sm ex-edit", href: `#/b/${ctx.b.id}/instrument` }, W.edit_link));
    return sec;
  }
  put(sec, h("div", { class: "ex-insthead" },
    h("span", { class: "ex-chip ex-ver", title: I.route }, I.version_words),
    h("span", { class: "ex-chip ex-bind", "data-binding": I.binding_status || "none" }, I.binding_words)));
  const { lead, items } = policyLines(I.lines, I.items);
  if (lead !== null) put(sec, h("p", { class: "ex-lead" }, lead));
  if (items.length) put(sec, h("ul", { class: "ex-lines" }, items.map(x => h("li", null, policyItem(x)))));
  if (I.own_sale) put(sec, h("p", { class: "ex-own" }, I.own_sale));
  if ((I.missing || []).length) put(sec, h("p", { class: "small ex-warn", "data-k": "missing" },
    h("b", null, W.missing_label), " ", (I.missing_words || I.missing).join(", ")),
    I.missing_who ? h("p", { class: "small dim ex-who", "data-k": "missing-who" }, I.missing_who) : null);
  if ((I.errors || []).length) put(sec, h("div", { class: "small ex-warn", "data-k": "errors" },
    h("b", null, W.errors_label), h("ul", null, I.errors.map(e => h("li", null, e)))));
  put(sec, h("a", { class: "btn sm ex-edit", href: I.link }, W.edit_link));
  return sec;
}

function switchSec(v, W, ctx) {
  const sec = section("switch", W.sections.switch);
  put(sec, switchBody(v.switch, ctx.b.id, () => ctx.reload()));
  return sec;
}

function switchBody(c, bid, after) {
  const box = h("div", { class: "ex-switch", "data-on": c.on ? "1" : "0", "data-waits": c.waits ? "1" : null });
  const s = sw(c.state, !!c.on, async on => {
    const input = s.querySelector("input");
    if (on) {
      if (!(await exitDialog(bid, c))) { input.checked = false; return; }
      after();
      return;
    }
    try {
      const r = await api(`businesses/${bid}`, { method: "PATCH", body: { autopilot_exit: false } });
      toast((r && r.said) || c.off_said, "success");
      after();
    } catch (e) { input.checked = true; failed(e); }
  }, c.flip_tip);
  s.classList.add("ex-sw");
  box.append(s, h("p", { class: "small ex-swline" }, c.line), h("p", { class: "tiny dim ex-swtip" }, c.tip));
  return box;
}

export async function exitSwitch(b, after) {
  stylesheet();
  const c = await api(`businesses/${b.id}/exit/consent`);
  return h("div", { class: "ex-setsw" },
    h("h4", null, c.label, h("span", { class: "ex-alias" }, c.alias)),
    switchBody(c, b.id, after),
    h("a", { class: "small ex-tablink", href: c.link, title: c.link_tip }, c.link_label));
}

export async function exitDialog(bid, c = null) {
  stylesheet();
  if (!c) {
    try { c = await api(`businesses/${bid}/exit/consent`); } catch (e) { failed(e); return false; }
  }
  return new Promise(resolve => {
    let done = false;
    const err = h("div", { class: "ex-err small", role: "alert", hidden: true });
    const finish = r => { if (!done) { done = true; close(); resolve(r); } };
    async function ok() {
      err.hidden = true;
      try {
        const r = await api(c.patch || `businesses/${bid}`, { method: "PATCH", body: { autopilot_exit: true,
          autopilot_exit_consent: c.version, autopilot_exit_scope: c.scope } });
        toast((r && r.said) || c.ok, "success");
        finish(true);
      } catch (e) { err.textContent = errText(e); err.hidden = false; }
    }
    const close = modal(h("div", { class: "ex-dlg" },
      h("h2", null, c.title),
      h("p", { class: "dim ex-dintro" }, c.intro),
      h("ul", { class: "ex-dlist" }, (c.items || []).map(it => h("li", { "data-k": it.key }, it.text))),
      h("p", { class: "tiny dim ex-never" }, c.never),
      err,
      h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", type: "button", onclick: () => finish(false) }, c.cancel),
        h("button", { class: "btn primary ex-ok", type: "button", onclick: busy(ok) }, c.ok))),
    { onClose: () => { if (!done) { done = true; resolve(false); } } });
  });
}

function unitPicker(W, sec, key, bid, tip) {
  const [n, u] = split(sec);
  const val = h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", class: "ex-num", value: n,
    "aria-label": W.value_aria, title: tip, "data-draft": `exit:${bid}:${key}:n` });
  const unit = h("select", { class: "ex-unit", "aria-label": W.unit_aria, "data-draft": `exit:${bid}:${key}:u` },
    (W.cadence_units || []).map(([k, label]) => h("option", { value: k, selected: k === u ? true : null }, label)));
  return { val, unit, seconds: () => {
    const raw = val.value.trim();
    if (!raw) return null;
    const x = Number(raw);
    return isFinite(x) && x > 0 ? x * (UNIT_S[unit.value] || 1) : NaN;
  } };
}

function scheduleSec(v, W, ctx) {
  const S = v.schedule || {};
  const bid = ctx.b.id;
  const sec = section("schedule", W.sections.schedule);
  if (!S.can) { put(sec, h("p", { class: "small dim ex-none" }, S.none)); return sec; }
  const cad = unitPicker(W, S.cadence_s, "cadence", bid, W.cadence_tip);
  const ver = unitPicker(W, S.verify_s, "verify", bid, W.verify_tip);
  const err = h("div", { class: "ex-err small", role: "alert", hidden: true });
  const save = h("button", { class: "btn sm ex-save", type: "button", title: W.cadence_tip, onclick: busy(async () => {
    err.hidden = true;
    const cs = cad.seconds(), vs = ver.seconds();
    if (!(cs > 0) || Number.isNaN(vs)) { err.textContent = W.cadence_tip; err.hidden = false; return; }
    try {
      const r = await api(`businesses/${bid}/exit/schedule`, { body: { cadence_s: cs, ...(vs ? { verify_s: vs } : {}) } });
      for (const f of [cad.val, cad.unit, ver.val, ver.unit]) f._typed = false;
      toast(fill(W.schedule_saved, { every: (r.schedule || {}).every_words || "" }), "success");
      ctx.reload(r);
    } catch (e) { err.textContent = errText(e); err.hidden = false; }
  }) }, W.save_schedule);
  const sub = [S.verify_words ? fill(W.verify_every, { every: S.verify_words }) : "", S.set_by_words].filter(Boolean).join(" · ");
  put(sec,
    S.now_words ? h("p", { class: "ex-tval ex-now" }, S.now_words) : null,
    sub || S.next_at ? h("p", { class: "small dim ex-tsub" }, sub,
      S.next_at ? [sub ? " · " : "", `${W.next_run} `, liveUntil(S.next_at, { done: DASH })] : null) : null,
    kept(bid, "schedule", h("details", { class: "ex-fold ex-schedit" },
      h("summary", { class: "small" }, W.schedule_change),
      S.recommended ? clamp(S.recommended, W, "small ex-rec") : null,
      h("div", { class: "ex-sched" },
        h("label", { class: "ex-field", "data-k": "cadence" }, h("span", { class: "ex-fl" }, W.cadence), h("span", { class: "ex-pair" }, cad.val, cad.unit)),
        h("label", { class: "ex-field", "data-k": "verify" }, h("span", { class: "ex-fl" }, W.verify), h("span", { class: "ex-pair" }, ver.val, ver.unit)),
        save),
      err)));
  return sec;
}

function gateSec(v, W, ctx) {
  const G = v.gate || { items: [] };
  const res = G.stale ? "stale" : G.result || "none";
  const sec = section("gate", W.sections.gate,
    h("span", { class: "ex-chip ex-result", "data-result": res, "data-tone": G.tone || "off" }, G.result_words));
  put(sec, clamp(W.gate_intro, W, "small dim ex-gintro"));
  if (!(G.items || []).length) { put(sec, h("p", { class: "small ex-none" }, W.gate_none)); return sec; }
  const acc = new Set(G.accepted || []);
  const item = it => {
    const failing = ["FAIL", "UNVERIFIED"].includes(it.verdict);
    const accepted = acc.has(it.n);
    const by = (G.accepted_by || {})[String(it.n)];
    const action = accepted
      ? h("span", { class: "ex-acc small" }, by ? fill(W.accepted, { who: by }) : W.accepted_short)
      : failing && it.level !== "must" && it.level !== "warning" ? h("button", { class: "btn sm ghost ex-accept", type: "button", onclick: busy(async () => {
        const yes = await confirmAction({ title: W.accept, text: fill(W.accept_confirm, { n: it.n, title: it.title }),
          okText: W.accept_ok, steer: false });
        if (!yes) return;
        try { ctx.reload(await api(`businesses/${ctx.b.id}/exit/gate/accept`, { body: { item: it.n } })); }
        catch (e) { failed(e); }
      }) }, W.accept) : null;
    return h("li", { class: "ex-item", "data-n": String(it.n), "data-verdict": it.verdict, "data-level": it.level,
      "data-accepted": accepted ? "1" : null },
    h("div", { class: "ex-ihead" },
      h("span", { class: "ex-n" }, String(it.n)),
      h("b", { class: "ex-ititle" }, it.title),
      h("span", { class: "ex-lv" },
        h("span", { class: "ex-level", "data-level": it.level }, (W.level || {})[it.level] || it.level),
        h("span", { class: "ex-verdict", "data-verdict": it.verdict }, (W.verdict || {})[it.verdict] || it.verdict))),
    it.evidence ? clamp(it.evidence, W, "small dim ex-evid") : null,
    action);
  };
  const na = G.items.filter(it => it.verdict === "N/A");
  put(sec, h("ol", { class: "ex-gate" }, G.items.filter(it => it.verdict !== "N/A").map(item)));
  if (na.length) put(sec, kept(ctx.b.id, "gate-na", h("details", { class: "ex-fold ex-na" },
    h("summary", { class: "small" }, fill(W.gate_na, { n: na.length, items: na.map(it => it.n).join(", ") })),
    h("ol", { class: "ex-gate" }, na.map(item)))));
  if (G.at) put(sec, h("p", { class: "tiny dim ex-gat" }, fill(W.gate_at, { at: stamp(G.at) })));
  return sec;
}

function gateTile(v, W, ctx) {
  const G = v.gate || { items: [] };
  const items = G.items || [];
  const acc = new Set(G.accepted || []);
  const applies = items.filter(it => it.verdict !== "N/A");
  const ok = it => it.verdict === "PASS" || acc.has(it.n);
  const n = applies.filter(ok).length;
  const C = W.gate_count || {};
  const sec = section("gatetile", W.sections.gate);
  sec.classList.add("ex-tile");
  put(sec, h("p", { class: "ex-tval" }, !items.length ? C.none : n === applies.length ? fill(C.all, { n: applies.length })
    : fill(C.some, { pass: n, n: applies.length })),
  applies.length ? h("div", { class: "ex-meter", "data-tone": G.tone || "off", "aria-hidden": "true" },
    applies.map(it => h("i", { "data-ok": ok(it) ? "1" : null }))) : null,
  h("span", { class: "ex-chip ex-tres", "data-result": G.stale ? "stale" : G.result || "none", "data-tone": G.tone || "off" }, G.result_words),
  items.length ? h("button", { class: "ex-more ex-gopen", type: "button", onclick: () => openFold(ctx.root, "gate") }, W.gate_all) : null);
  return sec;
}

function serviceSec(v, W, ctx) {
  const S = v.service || {};
  const bid = ctx.b.id;
  const sec = section("service", W.sections.service,
    h("span", { class: "ex-health", "data-state": S.state, role: "status" },
      h("i", { class: "ex-dot", "data-dot": S.dot || "grey", "aria-hidden": "true" }), h("b", null, S.words)),
    S.mode ? h("span", { class: "ex-chip ex-mode", "data-mode": S.mode }, (W.modes || {})[S.mode] || S.mode) : null);
  const kv = (k, label, value) => h("div", { class: "ex-kv", "data-k": k }, h("span", { class: "ex-kl" }, label), h("span", { class: "ex-kv-v" }, value));
  put(sec, h("div", { class: "ex-kvs" },
    kv("last", W.last_cycle, isNum(S.last_cycle_at) ? liveAgo(S.last_cycle_at) : DASH),
    kv("next", W.next_label, isNum(S.next_at) ? liveUntil(S.next_at, { done: DASH }) : DASH),
    kv("cadence", W.cadence_label, S.cadence_words || DASH),
    kv("errors", W.errors, (S.errors || []).length ? String(S.errors.length) : W.none),
    kv("restarts", W.restarts, String(S.restarts || 0)),
    S.crashes ? kv("crashes", W.crashes, String(S.crashes)) : null,
    kv("verify", W.verify_line, S.verify_text || DASH)));
  if (S.last_error) put(sec, h("p", { class: "small ex-err ex-lasterr" }, S.last_error));
  if ((S.errors || []).length) put(sec, h("ul", { class: "small ex-errs" }, S.errors.map(e => h("li", null, e))));
  const has = !!S.plan, st = S.state;
  const op = (name, label, tip, on) => h("button", { class: "btn sm", type: "button",
    "data-op": name, title: tip, disabled: on ? null : true, onclick: busy(async () => {
      try { await api(`businesses/${bid}/exit/service/${name}`, { body: {} }); }
      catch (e) { failed(e); }
      await ctx.reload();
    }) }, label);
  put(sec, h("div", { class: "ex-ops" },
    op("start", W.start, W.start_tip, has && ["ready", "paused", "held", "down"].includes(st)),
    op("stop", W.stop, W.stop_tip, has && ["ok", "starting", "degraded", "down", "ready", "held"].includes(st)),
    op("run_once", W.run_once, W.run_once_tip, has && ["ok", "starting", "degraded", "ready", "down"].includes(st)),
    h("button", { class: "btn sm ghost", type: "button", "data-op": "log", title: W.log_tip, onclick: busy(() => showLog(bid, W)) }, W.log)));
  return sec;
}

async function showLog(bid, W) {
  let text = "";
  try { text = ((await api(`businesses/${bid}/exit/logs?n=200`)) || {}).text || ""; } catch (e) { failed(e); return; }
  const close = modal(h("div", { class: "ex-log" }, h("h2", null, W.log_title),
    text ? h("pre", { class: "ex-logtext" }, text) : h("p", { class: "dim" }, W.log_empty),
    h("div", { class: "mfoot" }, h("button", { class: "btn", type: "button", onclick: () => close() }, W.close))), { wide: true });
}

const day = ts => isNum(ts) ? new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" }) : DASH;
const keyTip = r => r.key && r.key !== r.item ? r.key : null;
const plotLink = (r, W) => h("a", { class: "small ex-plotlink", href: r.plot, title: W.plot_tip }, W.plot_link);
const markBtn = (r, W, ctx, gold) => h("button", { class: gold ? "btn sm primary ex-mark" : "ex-more ex-mark", type: "button",
  title: W.mark_set_tip, onclick: busy(() => markSet(r, W, ctx)) }, W.mark_set);

function toSetSec(v, W, ctx) {
  const rows = (v.table || []).filter(r => r.can_mark);
  if (!rows.length) return null;
  const F = W.facts || {};
  const sec = section("toset", W.to_set, h("span", { class: "ex-count" }, String(rows.length)));
  put(sec, h("ul", { class: "ex-wl" }, rows.map(r => {
    const kind = r.mark_kind || r.action;
    const price = isNum(r.mark_price) ? r.mark_price : r.target;
    const facts = [fill(F.qty, { v: qty(r.qty) }), fill(F.cost, { v: money(r.cost) }),
      isNum(r.predicted_profit) ? fill(F.profit, { v: money(r.predicted_profit) }) : "",
      isNum(r.h_deadline) ? fill(F.close, { v: day(r.h_deadline) }) : ""].filter(Boolean).join(" · ");
    return h("li", { class: "ex-wrow", "data-pos": r.position, "data-kind": kind || null,
      attn: `exit:${ctx.b.id}:${r.position}:${r.task_id || ""}` },
    h("div", { class: "ex-witem" }, h("b", { title: keyTip(r) }, r.item), h("span", { class: "tiny dim" }, facts),
      r.reason ? clamp(r.reason, W, "tiny dim ex-reason") : null),
    h("div", { class: "ex-wprice" }, h("span", { class: "tiny dim" }, (W.set_at || {})[kind] || (W.actions || {})[kind] || kind || ""),
      kind === "cancel" ? null : h("b", { class: "ex-wval" }, money(price))),
    h("div", { class: "ex-wacts" }, markBtn(r, W, ctx, true), plotLink(r, W)),
    r.listing ? listing(r.listing) : null);
  })));
  return sec;
}

function listing(l) {
  const box = h("div", { class: "ex-wlist" });
  import("./listingbox.js").then(m => box.append(m.listingBox(l))).catch(() => {});
  return box;
}

function contentSec(v, W, ctx) {
  const C = v.content;
  if (!C) return null;
  const sec = section("content", C.title);
  const say = on => busy(async () => {
    try { const r = await api(C.consent.path, { body: { on } }); toast(r.said, "success"); } catch (e) { failed(e); }
    await ctx.reload();
  });
  put(sec, h("p", { class: "small" }, C.line, " ", h("a", { href: C.link.href }, C.link.label, " →")),
    C.waiting ? h("p", { class: "small dim" }, C.waiting) : null);
  const K = C.consent;
  if (K) put(sec, K.on ? h("button", { class: "btn sm ghost", type: "button", "data-op": "content-no", tip: K.no_tip, onclick: say(false) }, K.no)
    : h("div", { class: "row" }, h("span", { class: "small" }, K.text),
      h("button", { class: "btn sm primary", type: "button", "data-op": "content-yes", onclick: say(true) }, K.yes)));
  if (C.items.length) {
    const ul = h("ul", { class: "ex-wl" });
    put(sec, h("p", { class: "small" }, h("b", null, C.items_words)), ul);
    import("./taskact.js").then(m => ul.append(...C.items.map(i => h("li", { class: "ex-wrow", "data-pos": i.position },
      h("div", { class: "ex-witem" }, h("b", null, i.item)),
      h("div", { class: "ex-wacts" }, i.actions.map(a => m.actBtn(a, () => ctx.reload()))),
      i.listing ? listing(i.listing) : null)))).catch(() => {});
  }
  return sec;
}

function rowState(r, W) {
  const R = W.row_state || {};
  if (r.can_mark) return { key: "toset", dot: "gold", word: R.toset };
  if (isNum(r.current) && isNum(r.target) && Math.abs(r.current - r.target) < 1e-9) return { key: "live", dot: "green", word: R.live };
  if (r.action === "hold" && !isNum(r.target)) return { key: "held", dot: "grey", word: R.held };
  return { key: r.status || "none", dot: "grey", word: r.status ? (W.statuses || {})[r.status] || r.status : DASH };
}

function positionsSec(v, W, ctx) {
  const rows = v.table || [];
  if (!rows.length) return null;
  const C = W.columns || {};
  const sec = section("positions", W.positions, h("span", { class: "ex-count ex-quiet" }, String(rows.length)),
    h("a", { class: "small ex-plots", href: v.positions_link }, W.plots_link));
  put(sec, h("p", { class: "small dim ex-tintro" }, v.table_words));
  if ((v.table_limits || {}).words) put(sec, h("p", { class: "small ex-limits" }, v.table_limits.words));
  const checklist = v.mode === "checklist";
  const cur = rows.some(r => isNum(r.current));
  const cols = [["item", "", C.item], ["qty", "num", C.qty], ["cost", "num", C.cost], ["predicted", "num", C.predicted],
    ...(cur ? [["current", "num", C.current]] : []), ["target", "num", C.target], ["status", "", C.status], ["close", "num", W.close_out]];
  const label = Object.fromEntries(cols.map(([k, , t]) => [k, t]));
  const td = (k, cls, ...kids) => h("td", { class: cls || null, "data-label": label[k] || "" }, ...kids);
  put(sec, h("div", { class: "ex-tw" }, h("table", { class: "t ex-table ex-ptable" },
    h("thead", null, h("tr", null, cols.map(([, cls, t]) => h("th", { class: cls || null }, t)), h("th", null, ""))),
    h("tbody", null, rows.map(r => {
      const st = rowState(r, W);
      return h("tr", { "data-pos": r.position, "data-status": r.status || null, "data-state": st.key },
        td("item", "ex-item-c", h("b", { title: keyTip(r) }, r.item),
          st.key === "held" && r.reason ? clamp(r.reason, W, "tiny dim ex-reason") : null),
        td("qty", "num", qty(r.qty)),
        td("cost", "num", money(r.cost)),
        td("predicted", "num", money(r.predicted_profit)),
        cur ? td("current", "num", money(r.current)) : null,
        td("target", "num ex-target", money(r.target),
          isNum(r.reference) && r.reference !== r.target ? h("div", { class: "tiny dim ex-ref" }, fill(W.ref, { v: money(r.reference) })) : null),
        td("status", "", h("span", { class: "ex-rst" }, h("i", { class: "ex-fdot", "data-dot": st.dot, "aria-hidden": "true" }), st.word)),
        td("close", "num", day(r.h_deadline)),
        h("td", { class: "ex-acts" }, h("div", null, !r.can_mark && checklist && isNum(r.target) ? markBtn(r, W, ctx, false) : null,
          plotLink(r, W))));
    })))));
  return sec;
}

function markSet(r, W, ctx) {
  const M = W.mark_dialog || {};
  const down = r.mark_kind === "cancel";
  const target = isNum(r.mark_price) ? r.mark_price : r.target;
  return new Promise(resolve => {
    let done = false;
    const price = h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", class: "ex-num ex-mprice",
      value: isNum(target) ? String(target) : "", "aria-label": M.price, autofocus: !down });
    const note = h("input", { type: "text", class: "ex-mnote", maxlength: 500, "aria-label": M.note, placeholder: M.note });
    const err = h("div", { class: "ex-err small", role: "alert", hidden: true });
    const finish = x => { if (!done) { done = true; close(); resolve(x); } };
    async function ok() {
      err.hidden = true;
      const p = Number(price.value);
      if (!down && !(isFinite(p) && p > 0)) { err.textContent = M.invalid; err.hidden = false; price.focus(); return; }
      try {
        const res = await api(`businesses/${ctx.b.id}/exit/prices/set`, { body: { position: r.position, ...(down ? {} : { price: p }), note: note.value.trim(),
          ...(r.listing ? { content: r.listing.sha } : {}) } });
        toast(down ? fill(M.cancel_done, { item: r.item }) : fill(M.done, { item: r.item, price: money(p) }), "success");
        finish(true);
        if (res && res.view) ctx.reload(res.view);
      } catch (e) { err.textContent = errText(e); err.hidden = false; }
    }
    price.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); ok(); } });
    const close = modal(h("div", { class: "ex-mdlg", "data-kind": r.mark_kind || null },
      h("h2", null, down ? M.cancel_title : M.title),
      h("p", { class: "dim" }, fill(down ? M.cancel_text : M.text, { item: r.item })),
      down ? null : h("label", { class: "ex-field" }, h("span", { class: "ex-fl" }, M.price), price),
      h("label", { class: "ex-field" }, h("span", { class: "ex-fl" }, M.note), note),
      err,
      h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", type: "button", onclick: () => finish(false) }, M.cancel),
        h("button", { class: "btn primary ex-mok", type: "button", onclick: busy(ok) }, M.ok))),
    { onClose: () => { if (!done) { done = true; resolve(false); } } });
  });
}

function recentSec(v, W, ctx) {
  const sec = section("recent", W.sections.recent,
    h("a", { class: "small ex-plots", href: v.positions_link }, W.plots_link));
  const list = v.recent || [];
  if (!list.length) { put(sec, h("p", { class: "small ex-none" }, W.recent_empty)); return sec; }
  put(sec, h("ul", { class: "ex-recent" }, list.map(e => h("li", { "data-kind": e.kind, "data-status": e.status, "data-mode": e.mode },
    h("div", { class: "ex-rline" },
      h("span", { class: "tiny dim ex-when" }, e.when),
      h("b", { class: "ex-ritem" }, e.item),
      h("span", { class: "ex-chip ex-kind" }, (W.actions || {})[e.kind] || e.kind),
      h("span", { class: "ex-rprice" }, isNum(e.prev_price) && isNum(e.price) && e.prev_price !== e.price ? `${money(e.prev_price)} → ${money(e.price)}`
        : money(isNum(e.price) ? e.price : e.reference)),
      h("span", { class: "small dim ex-rmode" }, (W.modes || {})[e.mode] || e.mode),
      h("span", { class: "small ex-rstatus", "data-status": e.status }, (W.statuses || {})[e.status] || e.status),
      h("a", { class: "small ex-plotlink", href: e.plot, title: W.plot_tip }, W.plot_link)),
    e.reason ? clamp(e.reason, W, "tiny dim ex-reason") : null))));
  return sec;
}

function howSec(v, W, ctx) {
  const F = W.folds || {};
  const I = v.instrument, G = v.gate || {}, S = v.service || {}, pl = (v.plan_lines || [])[0];
  const n = (v.recent || []).length;
  const R = W.recent_count || {};
  return put(section("how", W.how),
    fold(ctx, "instrument", F.instrument, I ? [I.version_words, I.binding_words].filter(Boolean).join(" · ") : v.no_instrument,
      instrumentSec(v, W, ctx)),
    fold(ctx, "plan", F.plan, pl ? [pl.label, pl.status_words].join(" · ") : (v.build || {}).label, buildSec(v, W, ctx)),
    fold(ctx, "gate", F.gate, G.result_words, gateSec(v, W, ctx), { head: false }),
    fold(ctx, "service", F.service, [S.words, S.mode ? (W.modes || {})[S.mode] || S.mode : ""].filter(Boolean).join(" · "),
      serviceSec(v, W, ctx)),
    fold(ctx, "recent", F.recent, n ? fill(n === 1 ? R.one : R.many, { n }) : W.recent_empty, recentSec(v, W, ctx)));
}

function inFold(sec, head = true) {
  const sh = sec.querySelector(":scope > .ex-sh");
  if (sh) {
    const t = sh.querySelector("h3");
    if (t) t.remove();
    if (!head || !sh.children.length) sh.remove();
  }
  sec.classList.remove("card");
  return sec;
}

function fold(ctx, key, title, sub, body, { head = true } = {}) {
  return kept(ctx.b.id, `fold:${key}`, h("details", { class: "ex-hf", "data-fold": key },
    h("summary", null, h("b", null, title), sub ? h("span", { class: "small dim ex-hsub" }, sub) : null), inFold(body, head)));
}

function openFold(root, key) {
  const d = root.querySelector(`details.ex-hf[data-fold="${key}"]`);
  if (!d) return;
  d.open = true;
  d.scrollIntoView({ block: "start" });
}

function buildSec(v, W, ctx) {
  const B = v.build || {};
  const bid = ctx.b.id;
  const sec = section("build", W.sections.build);
  for (const pl of v.plan_lines || []) {
    put(sec, h("div", { class: "ex-plan", "data-status": pl.status },
      h("div", { class: "ex-planhead" }, h("b", null, pl.label), h("span", { class: "ex-chip", "data-status": pl.status }, pl.status_words),
        h("span", { class: "tiny dim" }, pl.by)),
      h("ul", { class: "ex-evidence" }, (pl.evidence || []).map(e => h("li", { "data-k": e.key, "data-done": e.done ? "1" : "0" },
        h("span", { class: "ex-evl" }, e.label), " ", h("span", { class: "small dim" }, e.text))))));
  }
  const doc = ((v.plans || {}).draft || (v.plans || {}).active || {});
  const P = doc.plan || {};
  const F = W.plan_fields || {};
  const fields = [["reference", (P.reference || {}).source], ["price_formula", P.price_formula], ["venue", P.venue],
    ["floor", isNum(P.floor) ? money(P.floor) : null], ["cap", isNum(P.cap) ? money(P.cap) : null], ["tick", isNum(P.tick) ? String(P.tick) : null],
    ["cadence_why", P.cadence_why], ["data_needs", Array.isArray(P.data_needs) ? P.data_needs.join("; ") : P.data_needs], ["steer", doc.steer]]
    .filter(([, x]) => x !== null && x !== undefined && x !== "");
  if (fields.length) {
    put(sec, kept(bid, "plan", h("details", { class: "ex-fold ex-plandoc" }, h("summary", null, W.plan_details),
      h("dl", { class: "ex-dl" }, fields.map(([k, x]) => [h("dt", null, F[k] || k), h("dd", null, String(x))])))));
  }
  if (B.running) {
    put(sec, h("p", { class: "small ex-running" }, B.running_words, " ",
      h("button", { class: "btn sm ghost", type: "button", onclick: () => import("./console.js").then(m => m.openRun(B.running.id)).catch(() => {}) }, W.open_run)));
  }
  const steer = h("textarea", { class: "ex-steer", rows: 2, placeholder: W.steer_placeholder, "aria-label": W.steer_aria,
    "data-draft": `exit:${bid}:steer`, maxlength: 2000 });
  const go = h("button", { class: "btn sm primary ex-build", type: "button", disabled: B.can ? null : true,
    title: B.can ? W.build_tip : B.why_not || W.build_tip, onclick: busy(async () => {
      try {
        const r = await api(`businesses/${bid}/exit/build`, { body: { steer: steer.value.trim() } });
        steer.value = ""; steer._typed = false;
        toast(W.build_queued, "success");
        ctx.reload(r && r.view);
      } catch (e) { failed(e); }
    }) }, W.build_go);
  put(sec, kept(bid, "rebuild", h("details", { class: "ex-fold ex-rebuild" },
    h("summary", { class: "btn sm ex-rbsum", title: W.build_tip }, B.label),
    h("div", { class: "ex-buildrow" }, steer, go))),
  !B.can && B.why_not ? h("p", { class: "tiny dim ex-why" }, B.why_not) : null);
  return sec;
}
