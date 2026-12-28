import { api, h, toast, failed, busy, confirmAction, PAGE, stale, debounce, sw, helpDot, closePopover, ago, md } from "./core.js";
import * as core from "./core.js";

const CSS_V = "5";
export function stylesheet() {
  sheet("risk", CSS_V);
}

function sheet(name, v) {
  if (typeof document === "undefined") return;
  const want = `css/${name}.css?v=${v}`, mark = new RegExp(`--${name}-css:\\s*${v}(?![\\w.])`);
  for (const s of document.styleSheets) {
    if (!(s.href || "").includes(`css/${name}.css`)) continue;
    let rules = [];
    try { rules = s.cssRules; } catch { continue; }
    for (const r of rules) if (mark.test(r.cssText || "")) return;
  }
  if (!document.querySelector(`link[href$="${want}"]`)) document.head.appendChild(h("link", { rel: "stylesheet", href: `static/${want}` }));
}

const DRAFTS = new Map();
const LIVE = new Map();
const WAITS = new Map();
const PV = new Map();
const STORES = new Map();
const OLDER = new Map();
const POLL_MS = 2000, FIRST_POLL_MS = 500, PREVIEW_MS = 300, WHATIF_WAIT_MS = 3000;
const LEVERS = ["confidence", "on", "match", "signals"];

const pvKey = (v, levers) => {
  const m = (v.evidence || {}).measured || {};
  return `${v.seq ?? 0}|${m.at ?? ""}|${m.source ?? ""}|${JSON.stringify(levers)}`;
};
const sentStill = (req, bid) => !req.draft || JSON.stringify(leversOf(DRAFTS.get(bid) || {})) === JSON.stringify(req.body.levers);
function openHelp(root) {
  const q = root && root.querySelector('.helpq[aria-expanded="true"]');
  return q ? q.dataset.help || "" : null;
}
function reopenHelp(root, key) {
  const q = [...root.querySelectorAll(".helpq")].find(x => (x.dataset.help || "") === key);
  if (q) q.click(); else closePopover();
}
const onPage = bid => [...document.querySelectorAll(".risk-tab")].find(x => x.dataset.bid === String(bid) && x.isConnected) || null;

const round = x => Math.round(Number(x) * 1000) / 1000;
const same = (a, b) => (a === null || b === null ? a === b : Math.abs(Number(a) - Number(b)) < 1e-9);
const sameSet = (a, b) => a.length === b.length && [...a].sort().join("|") === [...b].sort().join("|");
function errLines(e) {
  const d = e && e.body && e.body.detail;
  if (d && Array.isArray(d.errors)) return d.errors.map(String);
  return String((e && e.message) || e || "").split("\n").filter(Boolean);
}
const folds = root => (typeof core.folds === "function" ? core.folds(root) : null);
const restoreFolds = (root, open) => { if (open && typeof core.restoreFolds === "function") core.restoreFolds(root, open); };
const cur = ctx => { const c = LIVE.get(ctx.b.id); return c && c.root.isConnected ? c : ctx; };
const word = (v, key, alt) => (v.words && v.words[key]) || alt || "";
const titleOf = (v, key) => ((v.help || {})[key] || {}).title || "";
const dot = (v, key) => (key ? helpDot(key, (v.help || {})[key]) : null);
const applyWord = v => word(v, "apply", titleOf(v, "option.apply"));
const saidMoved = v => { const w = (v && v.words) || {}; if (w.moved) toast(w.moved, "info", 8000); };
async function openRunOf(id) {
  try { (await import("./console.js")).openRun(id); } catch {  }
}
async function proposeNext(bid, p) {
  let run = null;
  try { run = (await import("./answers.js")).runProposal; } catch { run = null; }
  if (typeof run !== "function") return false;
  await run(bid, p);
  return true;
}
const signed = x => {
  const r = Math.round(Number(x) * 100) / 100;
  return `${r > 0 ? "+" : r < 0 ? "−" : ""}${Math.abs(r).toFixed(2)}`;
};
const keepWord = v => word(v, "discard", "×");

export async function renderRisk(box, b, V, opts = null) {
  stylesheet();
  const nav = PAGE.nav;
  const wi = opts && opts.guest ? null : h("div", { class: "comp-whatif-slot" });
  const whatIf = wi ? import("./competition.js").then(m => m.renderWhatIf(wi, b)).catch(() => wi.replaceChildren()) : null;
  const palette = import("./confidence.js").catch(() => null);
  const v = await api(`businesses/${b.id}/risk`);
  const colors = await palette;
  const cc = colors ? colors.confidenceAttrs : (_, cls) => ({ class: cls });
  if (stale(nav)) return;
  if (whatIf) {
    await Promise.race([whatIf, new Promise(done => setTimeout(done, WHATIF_WAIT_MS))]);
    if (stale(nav)) return;
    box.appendChild(wi);
  }
  const root = h("div", { class: "risk-tab", "data-bid": b.id });
  box.appendChild(root);
  const ctx = { b, nav, root, V, cc, sync: [], ro: !!(opts && opts.guest) };
  const left = WAITS.get(b.id);
  if (left && stale(left.nav)) { clearTimeout(left.timer); WAITS.delete(b.id); }
  const help = openHelp(onPage(b.id));
  LIVE.set(b.id, ctx);
  ctx.reload = async (nv = null) => {
    if (stale(nav) || (ctx.drawn && !root.isConnected)) return;
    if (!nv) {
      try { nv = await api(`businesses/${b.id}/risk`); } catch { return; }
      if (stale(nav) || (ctx.drawn && !root.isConnected)) return;
    }
    draw(root, nv, ctx);
  };
  draw(root, v, ctx);
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => {
    for (const f of ctx.sync) f();
    if (help !== null && root.isConnected) reopenHelp(root, help);
  });
}

function stored(v) {
  const c = v.confidence || {}, rc = c.recon || {}, m = c.model || {};
  return { confidence: m.value ?? null, on: !!rc.on, match: Number((c.match || {}).min) || 0,
    signals: (rc.signals || []).filter(s => s.admitted).map(s => s.id) };
}
function draftFor(bid, v) {
  const d = DRAFTS.get(bid);
  if (!d) return null;
  const s = stored(v);
  if ("confidence" in d && same(d.confidence, s.confidence)) delete d.confidence;
  if ("on" in d && d.on === s.on) delete d.on;
  if ("match" in d && same(d.match, s.match)) delete d.match;
  if ("signals" in d && sameSet(d.signals, s.signals)) delete d.signals;
  if (!(v.can && v.can.edit) || !LEVERS.some(k => k in d)) { DRAFTS.delete(bid); return null; }
  return d;
}
function setDraft(ctx, key, value) {
  const bid = ctx.b.id;
  const d = DRAFTS.get(bid) || {};
  d[key] = value;
  delete d.errs;
  DRAFTS.set(bid, d);
  const left = draftFor(bid, ctx.v);
  paintDraft(ctx);
  if (left) previewSoon(bid);
}
function forget(ctx) {
  DRAFTS.delete(ctx.b.id);
  PV.delete(ctx.b.id);
  for (const f of ctx.root.querySelectorAll("input")) f._typed = false;
}
function leversOf(d) {
  const lv = {}, rc = {};
  if ("confidence" in d) lv.confidence = d.confidence;
  if ("on" in d) rc.on = d.on;
  if ("signals" in d) rc.signals = d.signals;
  if (Object.keys(rc).length) lv.recon = rc;
  if ("match" in d) lv.match = { min: d.match };
  return lv;
}

async function runPreview(bid) {
  const d = DRAFTS.get(bid);
  if (!d) return;
  const st = PV.get(bid) || { seq: 0 };
  PV.set(bid, st);
  if (st.ctrl) st.ctrl.abort();
  const c = st.ctrl = new AbortController();
  const at = LIVE.get(bid);
  if (!at || !at.v) return;
  const my = ++st.seq, levers = leversOf(d), key = pvKey(at.v, levers);
  let ans;
  try { ans = await api(`businesses/${bid}/risk/preview`, { body: { levers }, signal: c.signal }); }
  catch (e) {
    if (e && e.name === "AbortError") return;
    ans = { failed: errLines(e) };
  }
  if (my !== st.seq || PV.get(bid) !== st) return;
  st.key = key; st.ans = ans;
  const ctx = LIVE.get(bid);
  if (ctx && ctx.root.isConnected) paintDraft(ctx);
}
const previewSoon = debounce(runPreview, PREVIEW_MS);

async function send(ctx0, req, more = null) {
  const body = more ? { ...(req.body || {}), ...more } : req.body;
  let r;
  try { r = await api(req.path, { method: req.method, ...(body === null || body === undefined ? {} : { body }) }); }
  catch (e) { refused(cur(ctx0), e, req); return; }
  const ctx = cur(ctx0);
  if (stale(ctx.nav)) return;
  const st = r && r.status;
  if (st === "checking" && r.check && r.check.id) {
    waitFor(ctx, r.check.id, req, more);
    ctx.reload(r.view);
    return;
  }
  if (st === "confirm") {
    if (r.view) ctx.reload(r.view);
    const v = ctx.v;
    const yes = await confirmAction({ title: req.title || v.words["confirm.title"] || v.words.title, text: r.warning || r.said || "",
      okText: req.ok || applyWord(v), steer: false });
    if (!yes) return;
    if (!sentStill(req, ctx.b.id)) { saidMoved(v); paintDraft(cur(ctx)); return; }
    await send(cur(ctx), req, { ...(more || {}), confirm: true });
    return;
  }
  if (req.draft && sentStill(req, ctx.b.id)) forget(ctx);
  if (r && r.said) toast(r.said, st === "unchanged" ? "info" : "success");
  if (r && r.warning && st === "ok") toast(r.warning, "info", 8000);
  ctx.reload((r && r.view) || null);
}

function refused(ctx, e, req) {
  paintDraft(ctx);
  if (e && e.status === 409) {
    toast(errLines(e).join("\n"), "error", 8000);
    ctx.reload();
    return;
  }
  const d = DRAFTS.get(ctx.b.id);
  if (e && e.status === 422 && req.draft && d) {
    d.errs = errLines(e);
    paintDraft(ctx);
    return;
  }
  failed(e);
}

function waitFor(ctx, id, req, more) {
  const bid = ctx.b.id;
  const old = WAITS.get(bid);
  if (old) clearTimeout(old.timer);
  const w = { id, req, more, nav: ctx.nav, timer: 0, words: "" };
  WAITS.set(bid, w);
  const gone = () => {
    WAITS.delete(bid);
    const c = LIVE.get(bid);
    if (c && c.root.isConnected) paintDraft(c);
  };
  const tick = async () => {
    if (WAITS.get(bid) !== w) return;
    if (stale(w.nav)) { gone(); return; }
    let job;
    try { job = await api(`businesses/${bid}/risk/check/${encodeURIComponent(id)}`); }
    catch (e) {
      if (WAITS.get(bid) !== w) return;
      if (e && e.status === 404) {
        WAITS.delete(bid);
        failed(e);
        cur(ctx).reload();
        return;
      }
      w.timer = setTimeout(tick, POLL_MS);
      return;
    }
    if (WAITS.get(bid) !== w) return;
    if (stale(w.nav)) { gone(); return; }
    if (job.status === "checking") {
      w.words = job.words || w.words;
      paintDraft(cur(ctx));
      w.timer = setTimeout(tick, POLL_MS);
      return;
    }
    WAITS.delete(bid);
    if (!sentStill(req, bid) && DRAFTS.has(bid)) saidMoved(cur(ctx).v);
    if (!sentStill(req, bid)) { cur(ctx).reload(); return; }
    await send(cur(ctx), req, { ...(more || {}), check: id });
  };
  w.timer = setTimeout(tick, FIRST_POLL_MS);
  holdActs(cur(ctx));
}

function holdActs(ctx) {
  const on = WAITS.has(ctx.b.id);
  for (const b of ctx.root.querySelectorAll(".risk-act, .risk-mode, .risk-size, .risk-answer")) {
    if (on && !b.disabled) { b.disabled = true; b.dataset.held = "yes"; }
    else if (!on && b.dataset.held) { b.disabled = false; delete b.dataset.held; }
  }
}

function actionButton(a, ctx, cls = "") {
  if (!a || !a.label) return null;
  return h("button", { class: `btn sm ${a.primary ? "primary" : ""} risk-act ${cls}`.replace(/\s+/g, " ").trim(), type: "button",
    "data-act": a.id, disabled: a.disabled || ctx.ro ? true : null, title: (a.disabled && a.why) || a.tip || null,
    onclick: busy(async () => {
      const c = a.confirm;
      if (c) {
        const yes = await confirmAction({ title: c.title, text: c.text, okText: c.ok, danger: !!c.danger, steer: false });
        if (!yes) return;
      }
      await send(cur(ctx), { method: a.method, path: a.path, body: a.body, title: (c && c.title) || a.label, ok: a.label });
    }) }, a.label);
}
const actions = (list, ctx) => {
  const btns = (list || []).map(a => actionButton(a, ctx)).filter(Boolean);
  return btns.length ? h("div", { class: "risk-acts" }, btns) : null;
};
const setLine = s => (s && s.words ? h("p", { class: "tiny muted risk-set" }, s.words) : null);

function draw(root, v, ctx) {
  const help = openHelp(root);
  if (help !== null) closePopover();
  if (ctx.ro && v && v.can) v = { ...v, can: { ...v.can, edit: false, loosen: false, mode: false } };
  ctx.v = v;
  ctx.drawn = true;
  ctx.sync = [];
  ctx.bar = null;
  const W = v.words || {};
  draftFor(ctx.b.id, v);
  const sec = (id, title, helpKey, part, fn) => {
    const s = h("section", { class: "card risk-sec", "data-sec": id },
      h("h3", null, h("span", null, title), dot(v, helpKey)));
    if (part && typeof part === "object" && !Array.isArray(part) && part.error) s.append(h("p", { class: "small risk-err" }, part.error));
    else s.append(...[fn()].flat(Infinity).filter(Boolean));
    return s;
  };
  const next = Array.isArray(v.next) ? v.next : [];
  const exp = (Array.isArray(v.expected) ? v.expected : []).filter(x => x && x.when && x.then);
  const open = folds(root);
  root.replaceChildren(...[
    headSec(v, W, ctx),
    sec("strategy", W["strategy.title"], (v.strategy || {}).help, v.strategy, () => strategySec(v, W, ctx)),
    sec("evidence", W["evidence.title"], (v.evidence || {}).help, v.evidence, () => evidenceSec(v, W, ctx)),
    sec("confidence", W["confidence.title"], null, v.confidence, () => confidenceSec(v, W, ctx)),
    sec("size", W["size.title"], null, v.size, () => sizeSec(v, W, ctx)),
    next.length || exp.length
      ? sec("next", W["next.title"], null, null, () => nextSec(v, W, ctx, next, exp)) : null,
    sec("journal", W["journal.title"], null, null, () => journalSec(v, W, ctx)),
  ].filter(Boolean));
  restoreFolds(root, open);
  paintDraft(ctx);
  const d = DRAFTS.get(ctx.b.id);
  if (d && (PV.get(ctx.b.id) || {}).key !== pvKey(v, leversOf(d))) previewSoon(ctx.b.id);
  if (help !== null && root.isConnected) reopenHelp(root, help);
}

function headSec(v, W, ctx) {
  const bid = ctx.b.id;
  const q = v.question, p = v.proposal, run = v.busy;
  const kids = [
    v.note ? h("p", { class: "small risk-note" }, v.note) : null,
    v.hold ? h("p", { class: "small risk-hold", role: "status" }, v.hold) : null,
    (v.warnings || []).map(x => h("p", { class: "small risk-warning" }, x)),
    q ? h("p", { class: "small risk-question" }, W["question.open"], " ",
      h("a", { href: `#/b/${bid}/tasks?q=${encodeURIComponent(q.task_id)}`, "data-task": String(q.task_id) }, q.title)) : null,
    proposalPanel(v, p, ctx, q),
    run && run.line ? h("p", { class: "small risk-busy", role: "status" }, h("span", null, run.line),
      run.run_id && W["busy.open"] ? h("a", { href: "#", class: "risk-run", "data-run": String(run.run_id),
        onclick: e => { e.preventDefault(); openRunOf(run.run_id); } }, W["busy.open"]) : null) : null,
  ].flat().filter(Boolean);
  return h("section", { class: "card risk-head", "data-sec": "head", "data-seq": String(v.seq ?? 0),
    "data-assessed": v.assessed ? "yes" : "no" }, h("h3", null, W.title), kids);
}

function proposalPanel(v, p, ctx, q) {
  if (!p || typeof p !== "object") return null;
  const bid = ctx.b.id;
  const open = p.task_id && p.status === "asked" && !(q && String(q.task_id) === String(p.task_id)) && word(v, "proposal.open");
  const opts = (Array.isArray(p.options) ? p.options : []).filter(o => o && o.label);
  if (!p.summary && !opts.length) return null;
  const tid = p.status === "asked" && p.task_id && (p.open || (q && String(q.task_id) === String(p.task_id))) ? p.task_id : null;
  const can = !!(v.can && v.can.edit);
  const btns = [];
  let sending = false;
  const answer = o => async e => {
    if (sending || !can || WAITS.has(bid)) return;
    sending = true;
    for (const b of btns) b.disabled = true;
    const pressed = e && e.currentTarget;
    if (pressed) { pressed.classList.add("pending"); pressed.setAttribute("aria-busy", "true"); }
    let r;
    try { r = await api(`tasks/${tid}/answer`, { body: { answer: o.label } }); }
    catch (e) {
      sending = false;
      if (pressed) { pressed.classList.remove("pending"); pressed.removeAttribute("aria-busy"); }
      for (const b of btns) b.disabled = false;
      holdActs(cur(ctx));
      failed(e);
      cur(ctx).reload();
      return;
    }
    const next = r && r.routed && r.routed.propose;
    if (!(next && (await proposeNext(bid, next))) && r && r.said) toast(r.said, r.asked_again ? "info" : "success");
    cur(ctx).reload();
  };
  const optRow = o => {
    if (!tid) return h("li", { "data-action": o.action || "" }, h("span", null, o.label), dot(v, o.help));
    const b = h("button", { class: `btn sm risk-answer${o.recommended ? " primary" : ""}`, type: "button", "data-action": o.action || "",
      "data-task": String(tid), disabled: !can ? true : null, onclick: answer(o) }, o.label);
    btns.push(b);
    return h("li", { "data-action": o.action || "" }, b, dot(v, o.help));
  };
  return h("div", { class: "risk-prop", "data-status": p.status || "", "data-answer": tid ? "yes" : "no" },
    p.summary ? h("p", { class: "small risk-proposal", "data-status": p.status || "" }, p.summary) : null,
    tid && p.body ? h("details", { class: "risk-propbody", open: true },
      h("summary", { class: "small" }, p.body_words || ""), h("div", { class: "md small", html: md(p.body) })) : null,
    opts.length ? h("ul", { class: "small risk-propopts" }, opts.map(optRow)) : null,
    open ? h("p", { class: "small risk-propopen" }, h("a", { href: `#/b/${bid}/tasks?q=${encodeURIComponent(p.task_id)}`,
      "data-task": String(p.task_id) }, open)) : null,
    p.at ? h("p", { class: "tiny muted risk-propat" }, ago(p.at)) : null);
}

function strategySec(v, W, ctx) {
  const s = v.strategy, bid = ctx.b.id;
  const consent = async () => {
    let dialog = null;
    try { dialog = (await import("./riskauto.js")).riskAutoDialog; } catch { dialog = null; }
    if (typeof dialog !== "function") return false;
    if (await dialog(bid)) cur(ctx).reload();
    return true;
  };
  const pick = o => busy(async () => {
    if (o.id === "auto" && (await consent())) return;
    if (o.selected) return;
    await send(cur(ctx), { method: "PUT", path: `businesses/${bid}/risk`, body: { levers: { mode: o.id }, base: cur(ctx).v.seq ?? 0 },
      title: o.label, ok: o.label });
  });
  const modes = (s.options || []).map(o => h("div", { class: "risk-modewrap" },
    h("button", { class: "risk-mode", type: "button", "data-mode": o.id, "aria-pressed": o.selected ? "true" : "false",
      disabled: o.disabled || ctx.ro ? true : null, title: (o.disabled && o.why) || null, "data-tip": o.label,
      onclick: o.selected && o.id !== "auto" ? null : pick(o) },
      h("b", null, o.label), h("span", { class: "small" }, o.sub),
      o.disabled && o.why ? h("span", { class: "tiny risk-why" }, o.why) : null),
    dot(v, o.help)));
  const auto = (s.options || []).find(o => o.id === "auto" && o.selected && !o.disabled);
  const change = auto && !ctx.ro && word(v, "limits.change") ? h("div", { class: "risk-acts" },
    h("button", { class: "btn sm risk-act risk-limitsbtn", type: "button", "data-act": "limits", onclick: busy(consent) },
      word(v, "limits.change"))) : null;
  return [
    h("div", { class: "risk-modes", role: "group", "aria-label": W["strategy.title"] }, modes),
    (s.limits_lines || []).length ? h("ul", { class: "small risk-limits" }, s.limits_lines.map(x => h("li", null, x))) : null,
    change,
    setLine(s.set),
    actions(s.actions, ctx),
  ];
}

function evidenceSec(v, W, ctx) {
  const e = v.evidence, bar = e.bar || [], m = e.measured || {};
  const shown = bar.filter(t => t.share > 0);
  const chk = v.check && !WAITS.has(ctx.b.id) ? v.check : null;
  return [
    h("div", { class: "risk-bar", role: "img", "aria-label": bar.map(t => `${t.label}: ${t.text}`).join("; ") },
      shown.map(t => h("i", { "data-tier": t.id, title: `${t.label}: ${t.text}`,
        style: { width: `${Math.round(Math.max(0, Math.min(1, t.share)) * 1000) / 10}%`, background: `var(${t.var})` } }))),
    h("ul", { class: "small risk-tiers" }, bar.map(t => h("li", { "data-tier": t.id },
      h("i", { class: "risk-sw", style: { background: `var(${t.var})` } }), h("b", null, t.label), " ", h("span", null, t.text)))),
    h("ul", { class: "small risk-floors" }, (e.floors || []).map(f => h("li", { "data-floor": f.id,
      "data-ok": f.ok === true ? "yes" : f.ok === false ? "no" : "unknown", "data-hard": f.hard ? "yes" : "no" },
      h("i", { class: "risk-mark", "aria-hidden": "true" }), h("span", null, f.words), dot(v, f.help)))),
    e.state ? h("p", { class: "small risk-state", "data-source": m.source || "", "data-stale": m.stale ? "yes" : "no" }, e.state) : null,
    e.unsettled && e.unsettled.note ? unsettledNote(e.unsettled) : null,
    m.window_note ? h("p", { class: "tiny dim risk-windownote" }, m.window_note) : null,
    chk ? h("p", { class: "small risk-check", role: "status", "data-check": chk.id }, chk.words) : null,
    actions(e.actions, ctx),
  ];
}

function unsettledNote(u) {
  const p = h("p", { class: "small dim risk-unsettled", "data-unsettled": u.counted ? "counted" : "1" }, u.note);
  import("./unsettled.js").then(mod => {
    const c = mod.chip({ unsettled: true, until: u.until || "", past: !!u.past, counted: !!u.counted, tip: u.tip || "" },
      u.block, { small: true });
    if (c) p.prepend(c, " ");
  }).catch(() => {});
  return p;
}

function histogram(hist, at, axes = null) {
  const box = bars(hist, at);
  if (!box || !axes || typeof axes !== "object") return box;
  const x = axes.x || {}, y = axes.y || {};
  const ticks = t => (Array.isArray(t) ? t : []).filter(k => k && typeof k.at === "number" && k.label !== undefined && k.label !== null);
  const place = k => `${Math.max(0, Math.min(1, k.at)) * 100}%`;
  const fig = h("figure", { class: "risk-fig", "aria-hidden": "true" },
    y.title ? h("span", { class: "tiny muted risk-ytitle" }, y.title) : null,
    h("div", { class: "tiny muted risk-yaxis" }, ticks(y.ticks).sort((a, b) => b.at - a.at).map(k =>
      h("span", { "data-at": String(k.at), title: typeof k.value === "number" ? k.value.toLocaleString() : null }, String(k.label)))),
    box,
    h("div", { class: "tiny muted risk-xaxis" }, ticks(x.ticks).map(k => h("span", { "data-at": String(k.at),
      "data-edge": k.at <= 0 ? "start" : k.at >= 1 ? "end" : null, style: { left: place(k) } }, String(k.label)))),
    x.title ? h("span", { class: "tiny muted risk-xtitle" }, x.title) : null);
  fig._shade = box._shade;
  return fig;
}
function bars(hist, at) {
  const rows = (hist && hist.rows) || [], edges = (hist && hist.edges) || [];
  if (!rows.length || edges.length !== rows.length + 1) return null;
  const top = Math.max(1, ...rows);
  const box = h("div", { class: "risk-hist", "aria-hidden": "true" },
    rows.map((n, i) => h("i", { "data-lo": String(edges[i]), "data-hi": String(edges[i + 1]), title: `${edges[i]}–${edges[i + 1]}: ${n}`,
      style: { height: `${n > 0 ? Math.max(4, Math.round(n / top * 100)) : 0}%` } })));
  box._shade = value => {
    for (const b of box.querySelectorAll("i")) b.dataset.out = Number(b.dataset.hi) <= Number(value) + 1e-9 ? "yes" : "no";
  };
  box._shade(at);
  return box;
}

function slider(ctx, { lever, label, min, max, step, get, set, text, off, onMove }) {
  const bid = ctx.b.id, can = !!(ctx.v.can && ctx.v.can.edit);
  const out = h("output", lever === "confidence" ? ctx.cc(null, "risk-val") : { class: "risk-val" });
  const inp = h("input", { type: "range", class: "risk-range", min: String(min), max: String(max), step: String(step),
    "aria-label": label, "data-draft": `risk:${bid}:${lever}`, "data-lever": lever, disabled: !can || off ? true : null });
  function display(x) {
    out.textContent = text(x);
    if (lever === "confidence") {
      const tone = ctx.cc(x.at)["data-cc"];
      if (tone) out.dataset.cc = inp.dataset.cc = tone;
      else { delete out.dataset.cc; delete inp.dataset.cc; }
    }
    if (onMove) onMove(x.at);
  }
  const paint = () => {
    const x = get();
    inp.value = String(x.at);
    display(x);
  };
  inp.addEventListener("input", () => {
    const x = round(inp.value);
    set(x);
    display({ at: x, value: x });
  });
  paint();
  ctx.sync.push(paint);
  return { inp, out, paint };
}

function scaleMarks(m) {
  const lo = Number(m.min), hi = Number(m.max);
  const list = (Array.isArray(m.marks) ? m.marks : []).filter(k => k && typeof k.at === "number" && k.label);
  if (!(hi > lo) || !list.length) return null;
  const place = x => `${Math.max(0, Math.min(1, (Number(x) - lo) / (hi - lo))) * 100}%`;
  return h("div", { class: "risk-marks", "aria-hidden": "true" },
    typeof m.own === "number" ? h("i", { class: "risk-ownmark", "data-at": String(m.own), title: m.own_words || null,
      style: { left: place(m.own) } }) : null,
    list.map(k => h("span", { class: "risk-tick", "data-at": String(k.at), "data-neutral": k.neutral ? "yes" : "no",
      style: { left: place(k.at) } }, h("b", null, String(k.label)), k.words ? h("span", null, k.words) : null)));
}

function confidenceSec(v, W, ctx) {
  const c = v.confidence, bid = ctx.b.id, can = !!(v.can && v.can.edit);
  const d = () => DRAFTS.get(bid) || {};
  const s = stored(v);
  const num = x => String(round(x));
  const ctl = (id, title, helpKey, ...kids) => h("div", { class: "risk-ctl", "data-ctl": id },
    h("div", { class: "risk-ctlhead" }, h("b", null, title), dot(v, helpKey)), kids);

  const m = c.model || {};
  const conf = () => ("confidence" in d() ? d().confidence : s.confidence);
  const meta = m.after_reset || (s.confidence == null && m.in_force ? m.in_force : null);
  const ownWord = (meta && meta.reset) || W["value.own"];
  const own = h("button", { class: "btn sm ghost risk-own", type: "button", disabled: !can ? true : null, "data-tip": ownWord,
    onclick: () => { setDraft(ctx, "confidence", null); model.paint(); } }, ownWord);
  const model = slider(ctx, { lever: "confidence", label: titleOf(v, m.help), min: m.min, max: m.max, step: m.step,
    get: () => ({ at: conf() ?? (meta ? meta.value : null) ?? m.own ?? 0, value: conf() }),
    set: x => setDraft(ctx, "confidence", x),
    text: x => { own.hidden = x.value === null;
      return x.value === null ? (meta && meta.words || W["value.own.at"]).replace("{v}", signed(x.at)) : signed(x.value); } });
  const marks = scaleMarks(m);
  const picks = (m.sweep || []).length ? h("div", { class: "risk-sweep" }, m.sweep.map(p =>
    h("button", { class: "chip risk-pick", type: "button", "data-correction": String(p.correction), "data-applied": p.applied ? "yes" : "no",
      disabled: !can ? true : null, "data-tip": String(p.correction),
      onclick: () => { setDraft(ctx, "confidence", round(p.correction)); model.paint(); } },
      h("b", ctx.cc(p.correction), num(p.correction)), h("span", { class: "tiny" }, `× ${p.n ?? 0}`)))) : null;

  const rc = c.recon || {};
  const on = () => ("on" in d() ? d().on : s.on);
  const sigs = () => ("signals" in d() ? d().signals : s.signals);
  const boxes = [];
  const signals = h("div", { class: "risk-signals", role: "group", "aria-label": W["lever.recon.signals"] },
    (rc.signals || []).map(g => {
      const cb = h("input", { type: "checkbox", "data-signal": g.id, checked: sigs().includes(g.id), disabled: !can || !on() ? true : null,
        onchange: () => setDraft(ctx, "signals", boxes.filter(x => x.checked).map(x => x.dataset.signal)) });
      boxes.push(cb);
      return h("span", { class: "risk-signal", "data-standard": g.standard ? "yes" : "no" },
        h("label", { class: "small" }, cb, h("span", null, g.label),
          typeof g.rows === "number" ? h("span", { class: "tiny muted" }, String(g.rows)) : null),
        dot(v, g.help));
    }));
  const gated = [];
  const gate = () => { for (const x of gated) x.disabled = !can || !on(); };
  const toggle = sw(titleOf(v, rc.on_help), on(), val => { setDraft(ctx, "on", !!val); gate(); });
  const swIn = toggle.querySelector("input");
  swIn.dataset.lever = "recon.on";
  if (!can) swIn.disabled = true;
  ctx.sync.push(() => { swIn.checked = on(); for (const x of boxes) x.checked = sigs().includes(x.dataset.signal); gate(); });
  const blank = rc.blank || {};
  const blankLine = blank.words ? h("p", { class: "small risk-blank" },
    (blank.methods || []).length ? h("span", null, blank.methods.join(", "), " — ") : null,
    blank.link ? h("a", { href: `#/b/${bid}/${blank.link}` }, blank.words) : blank.words) : null;

  const mt = c.match || {};
  const mhist = histogram(mt.hist, "match" in d() ? d().match : s.match, mt.axes);
  const match = slider(ctx, { lever: "match.min", label: titleOf(v, mt.help), min: 0, max: 1, step: mt.step || 0.1, off: !on(),
    get: () => { const x = "match" in d() ? d().match : s.match; return { at: x, value: x }; },
    set: x => setDraft(ctx, "match", x), text: x => num(x.value), onMove: x => { if (mhist) mhist._shade(x); } });
  gated.push(match.inp, ...boxes);

  ctx.bar = h("div", { class: "risk-draft", "aria-live": "polite" });
  const refs = (c.refs || []).map(r => h("div", { class: "risk-ref", "data-ref": r.id, "data-on": r.on ? "yes" : "no" },
    h("div", { class: "risk-ctlhead" }, h("b", null, r.title), dot(v, r.help)),
    (r.numbers || []).length ? h("p", { class: "small" }, r.numbers.map(n => h("span", { class: "risk-num" }, `${n.label}: ${n.value ?? "—"}`))) : null,
    r.verdict ? h("p", { class: "small" }, r.verdict) : null,
    setLine(r.set), actions(r.actions, ctx)));
  return [
    ctl("model", titleOf(v, m.help), m.help,
      h("div", { class: "risk-row" }, marks ? h("div", { class: "risk-scale" }, model.inp, marks) : model.inp, model.out, own),
      m.active ? h("p", ctx.cc(m.active.cc, "tiny dim risk-active"), m.active.cc == null ? W["confidence.invalid"] :
        W["confidence.active"].replace("{v}", signed(m.active.cc)) + " · " + ({ risk: "Saved", meta: "Temporary", default: "Default" })[m.active.source]) : null,
      m.last && m.active && m.last.cc !== m.active.cc ?
        h("p", ctx.cc(m.last.cc, "tiny dim risk-last"), W["confidence.last"].replace("{v}", signed(m.last.cc)) + " · " + m.last.at) : null,
      m.hint ? h("p", { class: "tiny dim risk-hint" }, m.hint) : null,
      picks, m.sweep_words ? h("p", { class: "small risk-sweepwords" }, m.sweep_words) : null,
      m.cost ? h("p", { class: "tiny dim risk-cost" }, m.cost) : null, setLine(m.set), actionButton(m.undo, ctx, "risk-undo")),
    ctl("recon", titleOf(v, rc.help), rc.help,
      h("div", { class: "risk-switch" }, toggle, dot(v, rc.on_help)), setLine(rc.on_set),
      signals,
      rc.said ? h("p", { class: "small risk-said" }, rc.said) : null,
      blankLine,
      rc.cost ? h("p", { class: "tiny dim risk-cost" }, rc.cost) : null, setLine(rc.set), actionButton(rc.undo, ctx, "risk-undo")),
    ctl("match", titleOf(v, mt.help), mt.help,
      h("div", { class: "risk-over", "data-fig": mhist && mhist.tagName === "FIGURE" ? "yes" : "no" }, mhist,
        h("div", { class: "risk-row" }, match.inp, match.out)),
      mt.said ? h("p", { class: "small risk-said" }, mt.said) : null, setLine(mt.set), actionButton(mt.undo, ctx, "risk-undo")),
    identityBlock(v, bid, ctl),
    ctx.bar,
    refs.length ? h("div", { class: "risk-refs" }, refs) : null,
  ];
}

function identityBlock(v, bid, ctl) {
  const it = v.identity;
  if (!it || !it.words) return null;
  const line = (cls, x) => (x ? h("p", { class: `small ${cls}` }, x) : null);
  const sup = it.support || {};
  const gaps = (it.gaps || []).filter(g => g && g.words);
  const rel = it.relaxations || {};
  const rows = (rel.rows || []).filter(r => r && r.what);
  return ctl("identity", it.title || titleOf(v, it.help), it.help,
    h("p", { class: "small risk-identity", "data-recorded": it.recorded ? "yes" : "no", "data-method": it.method || "" }, it.words),
    sup.level && sup.level !== "production" && sup.why ? line("risk-warning", sup.why) : null,
    line("risk-said", it.spread && it.spread.words),
    line("risk-said", it.single && it.single.words),
    line("risk-said", it.sample && it.sample.words),
    gaps.length ? h("ul", { class: "small risk-gaps" }, gaps.map(g => h("li", { "data-gap": g.what, "data-warn": g.warn ? "yes" : "no" }, g.words))) : null,
    rel.words ? h("p", { class: "small risk-relaxed" }, rel.words) : null,
    rows.length ? h("ul", { class: "tiny muted risk-relaxed-rows" }, rows.map(r => h("li", null,
      [r.when, r.by, r.what, r.verdict].filter(Boolean).join(" · ")))) : null,
    line("tiny dim risk-cost", it.match_note),
    it.recorded ? line("tiny muted", it.own) : null,
    it.link ? h("p", { class: "small risk-identity-link" }, h("a", { href: `#/b/${bid}/${it.link}` }, it.link_words || it.title || "")) : null);
}

function paintDraft(ctx) {
  holdActs(ctx);
  const bar = ctx.bar;
  if (!bar) return;
  const bid = ctx.b.id, v = ctx.v;
  const d = draftFor(bid, v), w = WAITS.get(bid);
  const act = !!w && !w.req.draft;
  bar.hidden = !d && !w;
  bar.dataset.state = w ? "checking" : d ? "draft" : "none";
  bar.dataset.wait = w ? (act ? "action" : "draft") : "";
  if (!d && !w) { bar.replaceChildren(); return; }
  const st = PV.get(bid);
  const pv = !act && d && st && st.key === pvKey(v, leversOf(d)) ? st.ans : null;
  const p = (pv && pv.preview) || null;
  const lines = [];
  if (w) lines.push(h("p", { class: "small risk-check", role: "status", "data-check": w.id }, w.words || (v.check && v.check.words) || ""));
  if (p && p.said) lines.push(h("p", { class: "small risk-pvsaid" }, p.said));
  if (pv && pv.warning) lines.push(h("p", { class: "small risk-warning" }, pv.warning));
  if (p) for (const f of p.floors || []) if (f.ok === false) lines.push(h("p", { class: "tiny risk-pvfloor", "data-floor": f.id }, f.words));
  if (pv && pv.cost) lines.push(h("p", { class: "tiny dim risk-cost" }, pv.cost));
  const errs = act ? [] : [...((pv && pv.failed) || []), ...((d && d.errs) || [])];
  if (errs.length) lines.push(h("div", { class: "small risk-err", role: "alert" }, errs.join("\n")));
  const apply = h("button", { class: "btn sm primary risk-apply", type: "button", disabled: w || !d ? true : null, "data-tip": applyWord(v),
    onclick: busy(async () => {
      const dr = DRAFTS.get(bid);
      if (!dr) return;
      delete dr.errs;
      await send(cur(ctx), { method: "PUT", path: `businesses/${bid}/risk`, body: { levers: leversOf(dr), base: cur(ctx).v.seq ?? 0 },
        title: v.words["confidence.title"], draft: true });
    }) }, applyWord(v));
  const keep = h("button", { class: "btn sm ghost risk-keep", type: "button", "data-tip": keepWord(v), onclick: () => {
    const old = WAITS.get(bid);
    if (old) { clearTimeout(old.timer); WAITS.delete(bid); }
    const c = cur(ctx);
    if (old && !old.req.draft) { paintDraft(c); return; }
    forget(c);
    draw(c.root, c.v, c);
  } }, keepWord(v));
  bar.replaceChildren(...lines, h("div", { class: "risk-acts" }, apply, keep));
}

function sizeSec(v, W, ctx) {
  const z = v.size, bid = ctx.b.id, can = !!(v.can && v.can.edit) && !!z.enabled;
  const store = o => {
    const go = () => send(cur(ctx), { method: "PUT", path: `businesses/${bid}/risk`,
      body: { levers: { size: { rule: o.id } }, base: cur(ctx).v.seq ?? 0 }, title: o.label, ok: o.label });
    const p = (STORES.get(bid) || Promise.resolve()).then(go, go);
    STORES.set(bid, p);
    return p;
  };
  const opts = (z.options || []).map(o => h("span", { class: "risk-sizeopt" },
    h("button", { class: "risk-size", type: "button", "data-rule": o.id, "aria-pressed": o.selected ? "true" : "false",
      disabled: !can ? true : null, "data-tip": o.label, onclick: o.selected ? null : busy(() => store(o)) },
      h("b", null, o.label), h("span", { class: "small" }, o.sub)),
    dot(v, o.help)));
  const now = z.now && z.now.words ? h("p", { class: "small risk-sizenow", "data-rule": z.rule || "" },
    h("span", null, z.now.words), dot(v, z.now.help)) : null;
  const liq = z.liquidity || {};
  return [
    z.why ? h("p", { class: "small risk-sizewhy" }, z.why) : null,
    h("div", { class: "risk-sizes", role: "group", "aria-label": W["size.title"], "data-enabled": z.enabled ? "yes" : "no" }, opts),
    now || setLine(z.set),
    budgetControl(v, z.budget, z.budget_help, ctx),
    liq.words ? h("p", { class: "small risk-liquidity", "data-value": liq.value || "" }, h("span", null, liq.words), dot(v, liq.help)) : null,
  ];
}

function budgetControl(v, bv, helpKey, ctx) {
  if (!bv || bv.error || !bv.url || !bv.save) return null;
  const can = !!(v.can && v.can.edit);
  const inp = h("input", { type: "number", min: "0", step: "any", class: "risk-budin", "data-draft": `risk:${ctx.b.id}:budget`,
    placeholder: bv.placeholder || null, "aria-label": bv.label, disabled: !can ? true : null,
    value: typeof bv.value === "number" && isFinite(bv.value) ? String(bv.value) : "" });
  const save = async x => {
    const r = await api(bv.url, { body: { budget: x } });
    inp._typed = false;
    if (r && r.said) toast(r.said, "success");
    cur(ctx).reload();
  };
  return h("div", { class: "risk-budget" },
    h("div", { class: "risk-ctlhead" }, h("b", null, bv.label), dot(v, helpKey)),
    h("div", { class: "risk-row" }, inp,
      h("button", { class: "btn sm risk-budsave", type: "button", title: bv.save.tip || null, disabled: !can ? true : null, onclick: busy(() => {
        const raw = inp.value.trim(), bad = (inp.validity && inp.validity.badInput) || (raw !== "" && !Number.isFinite(Number(raw)));
        if (bad) { inp.setAttribute("aria-invalid", "true"); inp.focus(); if (bv.invalid) toast(bv.invalid, "error"); return undefined; }
        inp.removeAttribute("aria-invalid");
        return save(raw === "" ? null : Number(raw));
      }) }, bv.save.label),
      bv.clear ? h("button", { class: "btn sm ghost risk-budclear", type: "button", title: bv.clear.tip || null, disabled: !can ? true : null,
        onclick: busy(() => save(null)) }, bv.clear.label) : null),
    bv.set_label ? h("p", { class: "tiny muted risk-set" }, bv.set_label) : null,
    bv.text ? h("p", { class: "tiny dim" }, bv.text) : null);
}

function nextSec(v, W, ctx, next, exp = []) {
  return [
    next.length ? h("ul", { class: "risk-next" }, next.map(n => h("li", { "data-step": n.id, "data-state": n.state || "",
      "data-direction": n.direction || "", "data-enabled": n.enabled ? "yes" : "no" },
      h("div", { class: "risk-ctlhead" }, h("b", null, n.title), dot(v, n.help)),
      n.count && n.count.words ? h("p", { class: "small" }, n.count.words) : null,
      actionButton(n.action, ctx)))) : null,
    exp.length ? h("div", { class: "risk-cal risk-expected" }, h("h4", null, W["expected.title"]),
      h("ul", { class: "small" }, exp.map(x => h("li", null, `${x.when}: ${x.then}`)))) : null,
  ];
}

function journalRow(r, ctx) {
  return h("li", { class: "risk-jrow", "data-row": String(r.id), "data-direction": r.direction || "", "data-verdict": r.verdict || "open" },
    h("div", { class: "risk-jtop" },
      h("span", { class: "tiny muted" }, [r.when, r.who].filter(Boolean).join(" · ")),
      h("span", { class: "tiny risk-verdict" }, r.verdict_words || "")),
    h("div", { class: "small risk-jwhat" }, h("b", null, r.lever), " ", (r.from || r.to) ? h("span", null, `${r.from} → ${r.to}`) : null,
      r.direction_words ? h("span", { class: "tiny risk-dir" }, r.direction_words) : null),
    [r.evidence, r.cost, r.followed].filter(Boolean).map(x => h("div", { class: "tiny dim" }, x)),
    actionButton(r.undo, ctx, "risk-undo"));
}
function journalSec(v, W, ctx) {
  const j = v.journal || {}, rows = j.rows || [], bid = ctx.b.id;
  if (j.error) return [h("p", { class: "small risk-err" }, j.error)];
  if (!rows.length) return [h("p", { class: "small dim risk-jnone" }, W.journal_none)];
  const top = rows[0].id, end = rows[rows.length - 1].id;
  let old = OLDER.get(bid);
  if (old && (old.top !== top || old.end !== end || !j.more)) { OLDER.delete(bid); old = null; }
  const list = h("ul", { class: "risk-journal" }, rows.map(r => journalRow(r, ctx)),
    old ? old.rows.map(r => journalRow(r, ctx)) : null);
  let last = old && old.rows.length ? old.rows[old.rows.length - 1].id : end;
  const more = j.more && !(old && !old.more) ? h("button", { class: "btn sm ghost risk-more", type: "button", "aria-label": W["journal.title"],
    "data-tip": W["journal.title"], onclick: busy(async () => {
      const page = await api(`businesses/${bid}/risk/journal?before=${encodeURIComponent(last)}`);
      const got = (page && page.rows) || [];
      const kept = OLDER.get(bid) && OLDER.get(bid).top === top && OLDER.get(bid).end === end ? OLDER.get(bid) : { top, end, rows: [], more: true };
      kept.rows.push(...got);
      kept.more = !!(page && page.more && got.length);
      OLDER.set(bid, kept);
      if (!list.isConnected) return;
      list.append(...got.map(r => journalRow(r, ctx)));
      holdActs(cur(ctx));
      if (got.length) last = got[got.length - 1].id;
      if (!kept.more) more.remove();
    }) }, word(v, "journal.more", "…")) : null;
  return [list, more];
}
