import { api, h, toast, failed, busy, confirmAction, PAGE, stale, safeUrl } from "./core.js";

export function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/costs.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/costs.css" }));
}

const DRAFTS = new Map();
const LIVE = new Map();
const ASK = new Map();
const OPEN = new Set();
let NEW = 0;

const fill = (tpl, vals) => String(tpl ?? "").replace(/\{(\w+)\}/g, (m, k) =>
  vals && vals[k] !== undefined && vals[k] !== null ? String(vals[k]) : m);
const norm = s => String(s ?? "").trim();
const fromServer = r => ({ key: String(r.id), id: r.id, component: r.component || "", value: r.value || "",
  kind: r.kind || "", kind_label: r.kind_label || "", by_line: r.by_line || "" });
const sameRows = (a, b) => a.length === b.length && a.every((r, i) => (r.id || "") === (b[i].id || "")
  && norm(r.component) === norm(b[i].component) && norm(r.value) === norm(b[i].value));
function errLines(e) {
  const d = e && e.body && e.body.detail;
  if (d && Array.isArray(d.errors)) return d.errors.map(String);
  const x = e && e.detail;
  return (typeof x === "string" ? x : String((e && e.message) || e || "")).split("\n").filter(Boolean);
}
function kept(bid, key, d) {
  const k = `${bid}:${key}`;
  if (OPEN.has(k)) d.open = true;
  d.addEventListener("toggle", () => { if (d.open) OPEN.add(k); else OPEN.delete(k); });
  return d;
}
const openRun = id => import("./console.js").then(m => m.openRun(id)).catch(() => {});
const cur = ctx => { const c = LIVE.get(ctx.b.id); return c && c.root.isConnected ? c : ctx; };

export async function renderCosts(box, b, V) {
  stylesheet();
  const nav = PAGE.nav;
  const v = await api(`businesses/${b.id}/costs`);
  if (stale(nav)) return;
  const root = h("div", { class: "cost-tab", "data-bid": b.id });
  box.appendChild(root);
  const ctx = { b, nav, root, V };
  LIVE.set(b.id, ctx);
  ctx.reload = async (nv = null) => {
    if (stale(nav) || (ctx.drawn && !root.isConnected)) return;
    if (!nv) {
      try { nv = await api(`businesses/${b.id}/costs`); } catch { return; }
      if (stale(nav) || (ctx.drawn && !root.isConnected)) return;
    }
    draw(root, nv, ctx);
  };
  draw(root, v, ctx);
}

function forget(bid) {
  DRAFTS.delete(bid);
  for (const t of document.querySelectorAll("textarea.cost-cell")) t._typed = false;
}
function draftFor(bid, v) {
  const d = DRAFTS.get(bid);
  if (!d) return null;
  if (v.readonly || sameRows(d.rows, (v.rows || []).map(fromServer))) { forget(bid); return null; }
  return d;
}
function ensureDraft(ctx) {
  let d = DRAFTS.get(ctx.b.id);
  if (!d) {
    d = { rows: (ctx.v.rows || []).map(fromServer), base: ctx.v.seq ?? null, errs: null };
    DRAFTS.set(ctx.b.id, d);
  }
  return d;
}
const changedMeanwhile = (d, v) => !!d && d.base !== (v.seq ?? null);

function draw(root, v, ctx) {
  ctx.v = v;
  ctx.drawn = true;
  const W = v.words || {};
  root.replaceChildren(...[headSec(v, W, ctx), tableSec(v, W, ctx), v.readonly ? null : askSec(v, W, ctx),
    historySec(v, W, ctx)].filter(Boolean));
}

function headSec(v, W, ctx) {
  const notice = n => {
    const href = safeUrl(n.href, { hash: true });
    return h("p", { class: "small cost-notice", "data-tone": n.tone || "info" }, href ? h("a", { href }, n.text) : n.text);
  };
  const run = v.running;
  return h("section", { class: "card cost-head", "data-sec": "head" },
    h("h3", null, W.title),
    h("p", { class: "small dim cost-lead" }, W.lead),
    v.version_line ? h("p", { class: "small cost-version" }, v.version_line) : null,
    v.readonly_line ? h("p", { class: "small cost-readonly" }, v.readonly_line) : null,
    v.step ? h("p", { class: "small cost-step" }, v.step) : null,
    (v.notices || []).map(notice),
    run ? h("p", { class: "small cost-running" }, run.line, " ",
      h("a", { href: "#", class: "cost-openrun", onclick: e => { e.preventDefault(); openRun(run.run_id); } }, W.open_run)) : null,
    v.checked ? h("p", { class: "tiny dim cost-checked" }, v.checked) : null);
}

function tableSec(v, W, ctx) {
  const bid = ctx.b.id;
  const d = draftFor(bid, v);
  const rows = d ? d.rows : (v.rows || []).map(fromServer);
  const hints = Object.fromEntries((v.kinds || []).map(k => [k.key, k.hint || k.label]));
  const sec = h("section", { class: "card cost-sec", "data-sec": "table" });
  if (changedMeanwhile(d, v)) sec.append(h("p", { class: "small cost-meanwhile", role: "status" }, fill(W.changed_meanwhile, { seq: v.seq })));
  const top = (d && d.errs && d.errs.top) || [];
  if (top.length) sec.append(h("div", { class: "small cost-err", role: "alert" }, top.join("\n")));
  if (!rows.length) { if (v.empty) sec.append(h("p", { class: "small cost-empty" }, v.empty)); }
  else sec.append(h("div", { class: "cost-tw" }, h("table", { class: "t cost-table" },
    h("thead", null, h("tr", null, h("th", { class: "cost-c" }, W.col_component), h("th", { class: "cost-v" }, W.col_value),
      v.readonly ? null : h("th", { class: "cost-x" }, ""))),
    h("tbody", null, rows.map(r => rowView(r, v, W, ctx, hints, d))))));
  if (!v.readonly) {
    ctx.bar = barView(v, W, ctx);
    sec.append(ctx.bar);
  }
  if ((v.kinds || []).length) {
    sec.append(kept(bid, "kinds", h("details", { class: "cost-kinds" }, h("summary", null, W.kinds_title),
      h("dl", null, v.kinds.filter(k => k.hint).map(k => [h("dt", null, k.label), h("dd", null, k.hint)])))));
  }
  return sec;
}

function rowView(r, v, W, ctx, hints, d) {
  const errs = (d && d.errs && d.errs.rows && d.errs.rows[r.key]) || [];
  const chip = h("span", { class: "cost-kind", "data-kind": r.kind || "none", title: hints[r.kind] || null }, r.kind_label || W.kind_none);
  const by = r.by_line ? h("div", { class: "tiny muted cost-by" }, r.by_line) : null;
  const tr = h("tr", { "data-row": r.key, class: errs.length ? "cost-bad" : null });
  if (v.readonly) {
    tr.append(h("td", { class: "cost-c", "data-label": W.col_component }, h("div", { class: "cost-text cost-comp" }, r.component), chip),
      h("td", { class: "cost-v", "data-label": W.col_value }, h("div", { class: "cost-text" }, r.value), by));
    return [tr];
  }
  const bid = ctx.b.id;
  const cell = (field, ph, label) => {
    const ta = h("textarea", { class: "cost-cell", rows: 2, placeholder: ph, "aria-label": label, value: r[field],
      "data-draft": `costs:${bid}:${r.key}:${field}`, "data-field": field });
    ta.addEventListener("input", () => {
      if (field === "component" && /[\r\n]/.test(ta.value)) ta.value = ta.value.replace(/[\r\n]+/g, " ");
      const dr = ensureDraft(ctx);
      const row = dr.rows.find(x => x.key === r.key);
      if (row) row[field] = ta.value;
      if (dr.errs && dr.errs.rows && dr.errs.rows[r.key]) {
        delete dr.errs.rows[r.key];
        const next = tr.nextElementSibling;
        if (next && next.classList.contains("cost-errrow")) next.remove();
        tr.classList.remove("cost-bad");
      }
      paintBar(ctx);
    });
    return ta;
  };
  const remove = h("button", { class: "btn sm ghost cost-remove", type: "button", title: W.remove_tip,
    "aria-label": r.component ? `${W.remove}: ${r.component}` : W.remove, onclick: () => {
      const dr = ensureDraft(ctx);
      const i = dr.rows.findIndex(x => x.key === r.key);
      if (i < 0) return;
      dr.rows.splice(i, 1);
      if (dr.errs && dr.errs.rows) delete dr.errs.rows[r.key];
      draw(ctx.root, ctx.v, ctx);
      const keys = dr.rows.map(x => x.key);
      const to = keys[Math.min(i, keys.length - 1)];
      const btn = to ? ctx.root.querySelector(`tr[data-row="${to}"] .cost-remove`) : ctx.root.querySelector(".cost-add");
      if (btn) btn.focus({ preventScroll: true });
    } }, W.remove);
  tr.append(
    h("td", { class: "cost-c", "data-label": W.col_component }, cell("component", W.ph_component, W.col_component), chip),
    h("td", { class: "cost-v", "data-label": W.col_value }, cell("value", W.ph_value, W.col_value), by),
    h("td", { class: "cost-x" }, remove));
  const out = [tr];
  if (errs.length) out.push(h("tr", { class: "cost-errrow", "data-for": r.key },
    h("td", { colspan: "3" }, h("div", { class: "small cost-err", role: "alert" }, errs.join("\n")))));
  return out;
}

function barView(v, W, ctx) {
  const bid = ctx.b.id;
  const d = draftFor(bid, v);
  const add = h("button", { class: "btn sm cost-add", type: "button", title: W.add_tip, onclick: () => {
    const dr = ensureDraft(ctx);
    const key = `new-${++NEW}`;
    dr.rows.push({ key, id: null, component: "", value: "", kind: "", kind_label: "", by_line: "" });
    draw(ctx.root, ctx.v, ctx);
    const ta = ctx.root.querySelector(`textarea[data-draft="costs:${bid}:${key}:component"]`);
    if (ta) { ta.focus(); ta.scrollIntoView({ block: "nearest" }); }
  } }, W.add);
  const bar = h("div", { class: "cost-bar" }, add);
  if (!d) return bar;
  bar.append(h("span", { class: "cost-badge", role: "status" }, W.unsaved),
    h("button", { class: "btn sm primary cost-save", type: "button", title: W.save_tip, onclick: busy(() => save(ctx)) }, W.save),
    h("button", { class: "btn sm ghost cost-discard", type: "button", title: W.discard_tip, onclick: () => {
      forget(bid);
      ctx.reload();
    } }, W.discard));
  return bar;
}

function paintBar(ctx) {
  if (!ctx.bar || !ctx.bar.isConnected) return;
  const nb = barView(ctx.v, ctx.v.words || {}, ctx);
  ctx.bar.replaceWith(nb);
  ctx.bar = nb;
}

async function save(ctx0) {
  const W = ctx0.v.words || {}, bid = ctx0.b.id;
  if (!DRAFTS.get(bid)) return;
  const yes = await confirmAction({ title: W.save_confirm_title, text: ctx0.v.save_confirm, okText: W.save_ok, steer: false });
  const d = DRAFTS.get(bid);
  if (!yes || !d) return;
  const ctx = cur(ctx0);
  const sent = d.rows.filter(r => r.id || norm(r.component) || norm(r.value));
  const seen = ctx0.v;
  const base = changedMeanwhile(d, seen) ? seen.seq ?? null : d.base;
  const body = { rows: sent.map(r => ({ ...(r.id ? { id: r.id } : {}), component: r.component, value: r.value,
    ...(r.kind ? { kind: r.kind } : {}) })) };
  body.base = base ?? 0;
  try {
    const r = await api(`businesses/${bid}/costs`, { method: "PUT", body });
    forget(bid);
    toast(r.said, "success");
    cur(ctx).reload(r.view);
  } catch (e) {
    if (e && e.status === 422) {
      const errs = { top: [], rows: {} };
      for (const line of errLines(e)) {
        const m = /^rows\[(\d+)\]/.exec(line);
        const row = m ? sent[Number(m[1])] : null;
        if (row) (errs.rows[row.key] = errs.rows[row.key] || []).push(line);
        else errs.top.push(line);
      }
      d.errs = errs;
      const c = cur(ctx);
      draw(c.root, c.v, c);
      const first = c.root.querySelector(".cost-bad textarea, .cost-err");
      if (first) first.scrollIntoView({ block: "nearest" });
      return;
    }
    if (e && e.status === 409) {
      toast(errLines(e).join("\n"), "error", 8000);
      await cur(ctx).reload();
      return;
    }
    failed(e);
  }
}

function askSec(v, W, ctx) {
  const bid = ctx.b.id;
  const err = h("div", { class: "small cost-err", role: "alert", hidden: true });
  const box = h("textarea", { class: "cost-askbox", rows: 3, maxlength: 2000, placeholder: W.ask_placeholder,
    "aria-label": W.ask_title, "data-draft": `costs:${bid}:ask`, value: ASK.get(bid) || "" });
  box.addEventListener("input", () => { ASK.set(bid, box.value); err.hidden = true; });
  const refused = e => { err.textContent = errLines(e).join("\n"); err.hidden = false; };
  const started = r => {
    toast(r.said, "success");
    if (r.run_id) openRun(r.run_id);
    cur(ctx).reload(r.view);
  };
  const send = h("button", { class: "btn sm primary cost-send", type: "button", disabled: v.busy ? true : null,
    title: v.busy ? W.ask_busy : W.ask_send_tip, onclick: busy(async () => {
      if (!box.value.trim()) { box.focus(); return; }
      err.hidden = true;
      try {
        const r = await api(`businesses/${bid}/costs/instruct`, { body: { instruction: box.value.trim() } });
        ASK.delete(bid);
        box.value = ""; box._typed = false;
        started(r);
      } catch (e) { refused(e); }
    }) }, W.ask_send);
  box.addEventListener("keydown", e => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send.click(); }
  });
  const check = h("button", { class: "btn sm cost-check", type: "button", disabled: v.busy ? true : null,
    title: v.busy ? W.ask_busy : W.check_tip, onclick: busy(async () => {
      err.hidden = true;
      try { started(await api(`businesses/${bid}/costs/check`, { method: "POST" })); }
      catch (e) { refused(e); }
    }) }, W.check);
  return h("section", { class: "card cost-ask", "data-sec": "ask" },
    h("h3", null, W.ask_title),
    h("p", { class: "small dim cost-asklead" }, W.ask_lead),
    box,
    err,
    h("div", { class: "cost-askrow" }, send, check),
    v.busy ? h("p", { class: "tiny dim cost-busy" }, W.ask_busy) : null);
}

function historySec(v, W, ctx) {
  const list = v.history || [];
  if (!list.length) return null;
  return h("section", { class: "card cost-hist", "data-sec": "history" },
    kept(ctx.b.id, "history", h("details", { class: "cost-history" }, h("summary", null, W.history),
      h("ul", null, list.map(x => h("li", { "data-seq": String(x.seq) }, x.line))))));
}
