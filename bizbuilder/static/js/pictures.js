import { api, h, toast, busy, PAGE, stale, lifecycle, onBus, debounce, editing, modal, patchChildren, safeUrl, usd, int,
  isNum, meterBar, copyButton, setText } from "./core.js";
import { sheet } from "./sheet.js";
import { errText } from "./taskact.js";
import { readFile } from "./identity.js";
import { put, link } from "./picturesettings.js";

const CSS_V = "2";
const PARTS = ["review", "pictures", "permissions", "setup"];
const ROWS = 20, THUMBS = 60;
const TEXT_SHORT = 320;
const BATCH = 500;
const ACT = 100;
const KEPT = new Map();

function kept(bid) {
  if (!KEPT.has(bid)) {
    KEPT.set(bid, {
      typed: new Map(),
      open: new Map(),
      review: { state: null, venue: "", q: "", stack: [], ticks: new Map(), edit: new Map(), moved: new Set(), notes: [] },
      pics: { show: "", site: "", stack: [], ticks: new Map(), item: false, notes: [] },
      went: "",
    });
  }
  return KEPT.get(bid);
}

const fill = (tpl, vals) => String(tpl ?? "").replace(/\{(\w+)\}/g, (m, k) => vals && vals[k] !== undefined && vals[k] !== null ? String(vals[k]) : m);
const count = (pair, n) => fill(pair[n === 1 ? 0 : 1], { n: int(n) });
const list = v => Array.isArray(v) ? v : [];
const price = v => usd(v, isNum(v) && v < 0.1 && Math.round(v * 1000) % 10 ? 3 : 2);
function day(v) {
  const d = isNum(v) ? new Date(v * 1000) : /^\d{4}-\d\d-\d\d/.test(String(v || "")) ? new Date(`${String(v).slice(0, 10)}T00:00:00Z`) : null;
  return d && isFinite(d) ? d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }) : String(v || "");
}
const theirs = (text, cls = "", tag = "span") => h(tag, { class: "pics-theirs" + (cls ? ` ${cls}` : ""), dir: "auto" }, text);
const around = (tpl, vals) => String(tpl || "").split(/(\{\w+\})/).map(x => {
  const k = /^\{(\w+)\}$/.exec(x);
  return k && vals[k[1]] !== undefined ? theirs(vals[k[1]]) : x;
});
const src = (id, small = false) => `api/images/${Number(id)}${small ? "?thumb=1" : ""}`;
const btn = (label, tip, fn, cls = "", fk = null) =>
  h("button", { class: "btn sm" + (cls ? ` ${cls}` : ""), type: "button", tip: tip || null, "data-fk": fk, onclick: fn }, label);

function typed(ctx, key, el, stored = "") {
  const T = ctx.S.typed;
  el.dataset.fk = key;
  el.value = T.has(key) ? T.get(key) : stored ?? "";
  const note = () => { if (el.value === String(stored ?? "")) T.delete(key); else T.set(key, el.value); };
  el.addEventListener("input", note);
  el.addEventListener("change", note);
  return el;
}
const forget = (ctx, start) => { for (const k of [...ctx.S.typed.keys()]) if (k.startsWith(start)) ctx.S.typed.delete(k); };

function fold(ctx, key, summary, body, { open = false, cls = "" } = {}) {
  const O = ctx.S.open;
  const d = h("details", { class: "pics-fold" + (cls ? ` ${cls}` : "") }, h("summary", { "data-fk": `fold:${key}` }, summary), body);
  d.open = O.has(key) ? O.get(key) : open;
  d.addEventListener("toggle", () => { if (d.open !== (O.has(key) ? O.get(key) : open)) O.set(key, d.open); });
  return d;
}

const labelled = (label, input, hint) => h("div", { class: "field" }, h("label", null, h("span", null, label), input), hint ? h("div", { class: "hint" }, hint) : null);
const checkbox = (label, on, fn, { fk = null, tip = null, cls = "", value = null } = {}) =>
  h("label", { class: "pics-check" + (cls ? ` ${cls}` : ""), tip }, h("input", { type: "checkbox", checked: !!on, "data-fk": fk, value, onchange: e => fn && fn(e.target.checked) }), h("span", null, label));
function radios(name, options, value, change) {
  let now = value;
  const el = h("div", { class: "pics-radios", role: "radiogroup" }, options.map(([v, label, hint]) => h("label", { class: "pics-check" },
    h("input", { type: "radio", name, value: v, checked: v === now, onchange: () => { now = v; if (change) change(v); } }),
    h("span", null, label, hint ? h("span", { class: "hint pics-block" }, hint) : null))));
  return { el, get: () => now };
}

function why(ctx, e) {
  const names = Object.fromEntries(list(ctx.v.form).flatMap(g => g.fields.map(f => [f.key, f.label])));
  return errText(e).split("\n").map(x => {
    const m = /^([a-z_]+): (.+)$/.exec(x), name = m && names[m[1]];
    return name ? `${name}: ${m[2]}` : x;
  }).join("\n");
}
const oops = (ctx, e) => { if (!e || e.name !== "AbortError") toast(why(ctx, e), "error", 8000); };
const act = (ctx, fn) => {
  const run = busy(async e => {
    try { return await fn(e); }
    catch (x) { oops(ctx, x); if (x && [404, 409].includes(x.status)) await ctx.reload(); return undefined; }
  });
  return async e => {
    const at = e && e.currentTarget, had = at && at === document.activeElement, fk = at && at.dataset ? at.dataset.fk : null;
    const r = await run(e), now = document.activeElement;
    if (had && (!now || now === document.body) && !document.querySelector("#overlay .modal")) {
      const to = at.isConnected ? at : fk ? ctx.root.querySelector(`[data-fk="${CSS.escape(fk)}"]`) : null;
      const go = to && !to.disabled ? to : ctx.root.querySelector(".pics-part.on");
      if (go) go.focus({ preventScroll: true });
    }
    return r;
  };
};

function dialog(ctx, { title, text, body, ok, danger = false, wide = false, enter = false, cancel, go, away, after }) {
  return new Promise(resolve => {
    let done = false;
    const err = h("p", { class: "pics-err small", role: "alert", hidden: true });
    const say = t => { err.textContent = t || ""; err.hidden = !t; };
    const finish = r => { if (!done) { done = true; close(); resolve(r); } };
    const run = busy(async () => {
      say("");
      try { const r = await go(say); if (r !== undefined) finish(r); } catch (e) { say(why(ctx, e)); }
    });
    const okBtn = h("button", { class: `btn ${danger ? "danger" : "primary"} pics-ok`, type: "button", onclick: async e => { await run(e); if (after) after(); } }, ok);
    const close = modal(h("div", { class: "pics-dlg" }, h("h2", null, title), text ? h("p", { class: "dim" }, text) : null, body, err,
      h("div", { class: "mfoot" }, h("button", { class: "btn ghost", type: "button", onclick: () => { if (away) away(); finish(null); } }, cancel || ctx.W.cancel), okBtn)),
    { wide, onClose: () => { if (!done) { done = true; resolve(null); } } });
    close.box.pics = { okBtn, say, finish };
    if (enter) close.box.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing && e.target.matches("input:not([type=radio], [type=checkbox])")) { e.preventDefault(); okBtn.click(); } });
    close.box.addEventListener("input", e => { if (e.target.matches("textarea, input:not([type=file], [type=checkbox], [type=radio])")) say(""); });
  });
}
function askText(ctx, { label, hint, need, max = 500, go, ...more }) {
  const ta = h("textarea", { rows: 3, maxlength: String(max) });
  return dialog(ctx, { ...more, body: [more.body, labelled(label, ta, hint)], go: say => {
    const t = ta.value.trim();
    if (!t && need) { say(need); return undefined; }
    return go(t);
  } });
}

function pager(ctx, P, { total, more, here, size, go }) {
  if (!P.stack.length && !more) return null;
  const from = P.stack.length * size + 1, W = ctx.W;
  const to = async fn => { fn(); await go(); ctx.top(); };
  return h("nav", { class: "pics-pager", "aria-label": fill(W.page, { a: int(from), b: int(from + here - 1), n: int(total) }) },
    h("button", { class: "btn sm", type: "button", "data-fk": "prev", disabled: P.stack.length ? null : true, onclick: act(ctx, () => to(() => P.stack.pop())) }, W.prev),
    h("span", { class: "small dim" }, fill(W.page, { a: int(from), b: int(from + here - 1), n: int(total) })),
    h("button", { class: "btn sm", type: "button", "data-fk": "next", disabled: more ? null : true, onclick: act(ctx, () => to(() => P.stack.push(more))) }, W.next));
}

function notesBox(ctx, P, draw) {
  if (!P.notes.length) return null;
  return h("div", { class: "banner warn pics-notes", role: "status" }, h("ul", { class: "grow" }, P.notes.map(n => h("li", null, n.name ? [theirs(n.name), ": "] : null, theirs(n.why)))),
    btn(ctx.W.close, null, () => { P.notes = []; draw(); }, "ghost", "notes"));
}

const held = (ctx, x) => x.unknown ? ctx.W.pics.nobody_said : x.why;

const img = (ctx, x, small) => {
  const el = h("img", { src: src(x.id, small), alt: x.alt || x.badge || "", loading: small ? "lazy" : null, decoding: "async" });
  el.addEventListener("error", () => el.replaceWith(h("span", { class: "pics-gone tiny muted" }, ctx.W.no_file)), { once: true });
  return el;
};
const thumb = (ctx, x, all, fk) => h("button", { class: "pics-thumb", type: "button", "data-fk": fk, "data-id": x.id, "aria-label": fill(ctx.W.pics.open, { id: x.id, badge: x.badge }),
  onclick: () => lookAt(ctx, all, all.indexOf(x)) }, img(ctx, x, true));

function lookAt(ctx, all, at) {
  const P = ctx.W.pics, pic = h("div", { class: "pics-bigpic" }), about = h("div", { class: "pics-about small" });
  let i = Math.max(0, at);
  const step = n => { i = (i + n + all.length) % all.length; draw(); };
  const arrows = all.length > 1 ? [btn(P.newer, null, () => step(-1), "pics-back", "big:prev"), btn(P.older, null, () => step(1), "pics-on", "big:next")] : [];
  const draw = () => {
    const x = all[i];
    put(pic, img(ctx, x, false));
    put(about, h("p", null, h("b", null, theirs(x.badge)), ` · ${x.state_label}`, x.w && x.h ? ` · ${fill(P.size, { w: x.w, h: x.h })}` : "", all.length > 1 ? ` · ${i + 1} / ${all.length}` : ""),
      x.why ? h("p", null, theirs(held(ctx, x))) : null, x.check && P.check[x.check] ? h("p", null, P.check[x.check]) : null,
      x.note && x.note !== x.why ? h("p", { class: "dim" }, theirs(x.note)) : null, x.alt ? h("p", { class: "dim" }, theirs(x.alt)) : null,
      x.unit ? h("p", { class: "dim" }, around(P.unit, { unit: x.unit })) : null,
      x.added_on ? h("p", { class: "muted tiny" }, fill(x.added_by ? P.added_by : P.added, { day: day(x.added_on), who: x.added_by }), " · ",
        h("a", { href: src(x.id), target: "_blank", rel: "noopener" }, P.whole)) : null);
  };
  draw();
  const close = modal(h("div", { class: "pics-dlg pics-big" }, h("h2", { class: "pics-sr" }, P.big), pic, about,
    h("div", { class: "mfoot" }, arrows, h("button", { class: "btn", type: "button", autofocus: true, onclick: () => close() }, ctx.W.close))), { wide: true });
  close.box.addEventListener("keydown", e => {
    if (all.length < 2 || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    step(e.key === "ArrowLeft" ? -1 : 1);
  });
}

function fromAddress(S, at) {
  const has = k => (at.get(k) || "").trim();
  if (/^\d+$/.test(has("permission"))) { S.open.set(`grant:${has("permission")}`, true); return "permissions"; }
  if (has("show") === "unknown" || has("show") === "unlooked") { Object.assign(S.pics, { show: has("show"), site: "", stack: [] }); return "pictures"; }
  if (has("venue")) Object.assign(S.review, { venue: has("venue"), state: "", q: "", stack: [] });
  else if (has("part") === "review") Object.assign(S.review, { venue: "", state: null, q: "", stack: [] });
  return PARTS.includes(has("part")) ? has("part") : "review";
}

export async function renderPictures(box, b, V) {
  sheet("pictures", CSS_V);
  const nav = PAGE.nav, bid = b.id, S = kept(bid), at = (V && V.params) || new URLSearchParams();
  const v = await api(`businesses/${bid}/pictures`);
  if (stale(nav)) return;
  const root = h("div", { class: "pics-tab", "data-bid": bid });
  const ctx = { b, bid, V, S, nav, root, v, W: v.words, part: fromAddress(S, at), made: {}, seq: 0, down: 0, lists: null };
  const path = rest => `businesses/${bid}/${rest}`;
  ctx.get = rest => api(path(rest));
  ctx.post = (rest, body = {}, method = "POST") => api(path(rest), { method, body });

  const note = h("p", { class: "small pics-note" }), nav_ = h("nav", { class: "pics-parts", "aria-label": ctx.W.parts_aria }), body = h("div", { class: "pics-body" });
  root.append(h("div", { class: "pics-head" }, h("p", { class: "dim" }, ctx.W.intro), note), nav_, body);
  const head = () => {
    put(note, ctx.v.note);
    note.hidden = !ctx.v.note;
    const c = ctx.v.counts, n = { review: ctx.v.guest ? 0 : (ctx.lists || {}).look || 0, pictures: c.unknown, permissions: c.open };
    patchChildren(nav_, PARTS.map(p => ({ key: p, sig: `${p === ctx.part}|${n[p] || 0}`, make: () =>
      h("a", { class: "pics-part" + (p === ctx.part ? " on" : ""), href: `#/b/${bid}/pictures${p === "review" ? "" : `?part=${p}`}`, "data-part": p, "data-fk": `part:${p}`,
        "aria-current": p === ctx.part ? "page" : null, onclick: e => { if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return; e.preventDefault(); ctx.go(p); } },
      ctx.W.parts[p], n[p] ? h("span", { class: "count quiet" }, int(n[p])) : null) })));
  };

  const quietly = draw => {
    const a = document.activeElement, fk = a && root.contains(a) ? a.dataset.fk : null;
    const sel = fk && /^(INPUT|TEXTAREA)$/.test(a.tagName) && a.selectionStart !== null && a.type !== "checkbox" ? [a.selectionStart, a.selectionEnd] : null;
    draw();
    const to = fk && !a.isConnected ? root.querySelector(`[data-fk="${CSS.escape(fk)}"]`) : null;
    if (!to || to === document.activeElement) return;
    to.focus({ preventScroll: true });
    if (sel && to.setSelectionRange) try { to.setSelectionRange(...sel); } catch {  }
  };
  ctx.draw = () => quietly(() => { head(); const m = ctx.made[ctx.part]; if (m && m.ready) m.draw(); });
  const read = async () => {
    const seq = ++ctx.seq, part = ctx.part, m = ctx.made[part];
    const [nv, take] = await Promise.all([ctx.get("pictures"), m.load()]);
    if (stale(nav) || part !== ctx.part) return undefined;
    if (seq !== ctx.seq) return ctx.reading;
    ctx.v = nv;
    take();
    m.ready = true;
    if (m.el.parentNode !== body) put(body, m.el);
    ctx.draw();
    return undefined;
  };
  ctx.reload = () => (ctx.reading = read());
  const open = async () => {
    const part = ctx.part, m = ctx.made[part] ||= makers[part](ctx);
    head();
    body.dataset.part = part;
    if (m.ready) { put(body, m.el); ctx.draw(); } else put(body, h("p", { class: "muted small", role: "status" }, ctx.W.loading));
    try { await ctx.reload(); }
    catch (e) {
      if (stale(nav) || part !== ctx.part || m.ready) { if (m.ready) oops(ctx, e); return; }
      put(body, h("div", { class: "banner error", role: "alert" }, h("div", { class: "grow" }, h("b", null, ctx.W.failed), " ", why(ctx, e)), btn(ctx.W.again, null, busy(open), "", "again")));
      return;
    }
    if (part === ctx.part && m.ready && m.after) m.after();
  };
  ctx.go = async part => {
    if (part !== ctx.part) {
      ctx.part = part;
      try { history.pushState(null, "", `#/b/${bid}/pictures${part === "review" ? "" : `?part=${part}`}`); } catch {  }
    }
    await open();
  };
  ctx.top = () => into(nav_);

  let timer = 0;
  const follow = async () => {
    clearTimeout(timer);
    if (!root.isConnected || stale(nav)) return;
    if (editing(root) || Date.now() - ctx.down < 4000 && ctx.down) { timer = setTimeout(follow, 500); return; }
    try { await ctx.reload(); } catch {  }
  };
  root.addEventListener("pointerdown", () => { ctx.down = Date.now(); });
  const life = lifecycle(root), soon = debounce(follow, 600), up = () => setTimeout(() => { ctx.down = 0; }, 0);
  life.on(onBus("state", ev => { if (ev && ev.text === "pictures" && (!ev.business_id || ev.business_id === bid)) soon(); }));
  for (const t of ["pointerup", "pointercancel"]) { window.addEventListener(t, up); life.on(() => window.removeEventListener(t, up)); }
  let closed = !!b.archived;
  life.every(3000, () => { const now = !!(V && V.b && V.b.archived); if (now !== closed) { closed = now; soon(); } });

  const files = e => [...((e.dataTransfer || {}).types || [])].includes("Files");
  root.addEventListener("dragover", e => { if (files(e)) { e.preventDefault(); root.classList.toggle("dropping", !!ctx.v.may); } });
  root.addEventListener("dragleave", e => { if (!root.contains(e.relatedTarget)) root.classList.remove("dropping"); });
  root.addEventListener("drop", e => {
    root.classList.remove("dropping");
    if (!files(e)) return;
    e.preventDefault();
    if (ctx.v.may) addPhotos(ctx, [...e.dataTransfer.files]);
  });

  box.appendChild(root);
  await open();
  for (const el of document.querySelectorAll(".pics-tab input, .pics-tab select, .pics-tab textarea")) el._typed = false;
}

function into(el) {
  let sc = el.parentElement;
  while (sc && sc !== document.body && !/(auto|scroll)/.test(getComputedStyle(sc).overflowY)) sc = sc.parentElement;
  if (sc && sc !== document.body) sc.scrollTop += el.getBoundingClientRect().top - sc.getBoundingClientRect().top - 12;
  else el.scrollIntoView({ block: "start" });
}

const NO_LISTINGS = { rows: [], total: 0, more: 0, counts: {}, venues: [], engine: null, make: null, shops: [] };
async function listings(ctx, q) {
  const d = await ctx.get(`listings?${new URLSearchParams(q)}`), c = d.counts || {};
  return { ...NO_LISTINGS, ...d, all: Object.entries(c).reduce((n, [k, x]) => n + (k === "look" ? 0 : Number(x) || 0), 0), look: Number(c.look) || 0 };
}
const missing = ctx => Number(((ctx.lists || {}).make || {}).n_missing) || 0;
const makeWords = ctx => count(((ctx.lists || {}).make || {}).texts_only ? ctx.W.make.button_free : ctx.W.make.button, missing(ctx));

function makeBanner(ctx) {
  if (!missing(ctx) || !ctx.v.may) return null;
  return h("div", { class: "banner info pics-make" }, h("div", { class: "grow" }, theirs(ctx.lists.make.line)),
    btn(makeWords(ctx), ctx.W.make.tip, () => makeDialog(ctx), "primary", "make"));
}
const ordered = async (ctx, x) => { const r = await api(x.path, { method: "POST", body: x.body || {} }); toast(r.said || ctx.W.make.asked, "success", 7000); };
function says(ctx) {
  const A = ctx.v.access, L = (ctx.lists || {}).make || {}, U = L.unused;
  return [A ? h("div", { class: "banner warn pics-access" }, h("div", { class: "grow" }, A.text), A.href ? link(ctx.W.setup.venue_task, A.href, "btn sm")
    : A.button && ctx.v.may ? btn(A.button, null, act(ctx, async () => { toast((await ctx.post(`access/${encodeURIComponent(A.venue)}`)).said, "success"); await ctx.reload(); }), "primary", "says:access") : null) : null,
  U ? h("div", { class: "banner warn pics-unused" }, h("div", { class: "grow" }, U.text), ctx.v.may ? btn(U.button, null, act(ctx, async () => { await ordered(ctx, U); await ctx.reload(); }), "primary", "says:unused") : null) : null,
  L.goes_on ? h("div", { class: "banner info pics-goes" }, h("div", { class: "grow" }, L.goes_on)) : null];
}
function consentBanner(ctx) {
  const E = (ctx.lists || {}).engine, T = ctx.W.setup;
  if (!E || !E.plan || E.consent || !ctx.v.may) return null;
  return h("div", { class: "banner warn pics-consent" }, h("div", { class: "grow" }, h("b", null, T.consent), h("div", { class: "small" }, T.consent_text[E.plan.required ? "held" : "plain"])),
    btn(T.consent_yes, null, act(ctx, () => consent(ctx)), "primary", "consent"));
}
async function consent(ctx) {
  const r = await ctx.post("exit-content-consent", { on: true });
  toast(r.said, "success");
  await ctx.reload();
}
const settings = (ctx, words) => ctx.v.member ? h("a", { class: "btn sm", href: "#/settings?s=pictures" }, words) : null;

function review(ctx) {
  const T = ctx.W.review, R = ctx.S.review, W = ctx.W;
  const top = h("div"), filters = h("div", { class: "pics-filters" }), tools = h("div", { class: "pics-tools" }), notes = h("div"),
    grid = h("div", { class: "pics-grid" }), foot = h("div");
  const el = h("section", { class: "pics-review", "aria-label": W.parts.review }, top, filters, tools, notes, grid, foot);
  let d = NO_LISTINGS;

  const load = async () => {
    const ask = () => listings(ctx, { ...(R.state ? { state: R.state } : {}), ...(R.venue ? { venue: R.venue } : {}), ...(R.q ? { q: R.q } : {}),
      ...(R.stack.length ? { before: R.stack[R.stack.length - 1] } : {}), n: ROWS });
    const first = R.state === null;
    let got = await ask();
    if (first) {
      if (R.state === null) R.state = got.look && !ctx.v.guest ? "look" : "";
      if (R.state) got = await ask();
    }
    if (!list(got.rows).length && R.stack.length) { R.stack.pop(); return load(); }
    return () => { d = ctx.lists = got; for (const r of d.rows) meet(r); };
  };
  const meet = r => {
    const t = R.ticks.get(r.id), E = R.edit.get(r.id);
    if (t && t.sha !== r.sha) { R.ticks.delete(r.id); R.moved.add(r.id); }
    else if (t) R.ticks.set(r.id, tick(r));
    if (!E || E.sha === r.sha) return;
    for (const k of ["title", "description", "images"]) if (same(E[k], E.was[k])) E[k] = now(r)[k];
    Object.assign(E, { was: now(r), sha: r.sha, over: true, n: E.n + 1 });
  };
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const now = r => ({ title: r.title || "", description: r.description || "", images: list(r.images).map(x => x.id) });
  const unlooked = r => list(r.images).filter(x => x.check === "not_checked" && x.state !== "rejected").map(x => x.id);
  const tick = r => ({ sha: r.sha, name: r.title || r.item || r.item_key || "", can: list(r.can), look: unlooked(r) });
  const tickable = r => ctx.v.may && (list(r.can).some(x => x === "approve" || x === "back") || unlooked(r).length > 0);

  const again = async () => { R.stack = []; await ctx.reload(); };
  const search = h("input", { type: "search", class: "pics-search", placeholder: T.search, "aria-label": T.search, value: R.q, "data-fk": "search", autocomplete: "off" });
  const find = debounce(() => { if (search.value.trim() !== R.q) { R.q = search.value.trim(); again().catch(e => oops(ctx, e)); } }, 350);
  search.addEventListener("input", find);
  search.addEventListener("keydown", e => { if (e.key === "Escape" && search.value) { e.preventDefault(); search.value = ""; find(); } });

  const drawFilters = () => {
    const names = T.states, c = d.counts || {};
    const keys = ["", ...["look", "draft", "refused", "ready", "used"].filter(k => k === R.state || (k === "draft" ? c.draft > (c.look || 0) : c[k]))];
    const chip = k => h("button", { class: "chip" + ((R.state || "") === k ? " on" : ""), type: "button", "aria-pressed": String((R.state || "") === k), "data-fk": `state:${k}`, "data-state": k,
      onclick: act(ctx, () => { R.state = k; return again(); }) }, names[k] || k, ` ${int(k ? c[k] || 0 : d.all)}`);
    const venues = list(d.venues);
    const pick = venues.length > 1 || R.venue ? h("select", { "aria-label": T.venue, "data-fk": "venue", onchange: e => { R.venue = e.target.value; again().catch(x => oops(ctx, x)); } },
      h("option", { value: "" }, `${T.venue}: ${W.all}`), venues.map(x => h("option", { value: x.key }, x.name)), R.venue && !venues.some(x => x.key === R.venue) ? h("option", { value: R.venue }, R.venue) : null) : null;
    if (pick) pick.value = R.venue;
    const chips = h("div", { class: "pics-chips", role: "group", "aria-label": T.state }, keys.map(chip));
    if (!search.isConnected) put(filters, chips, pick, search);
    else { filters.firstChild.replaceWith(chips); const was = filters.querySelector("select"); if (was) was.remove(); if (pick) search.before(pick); }
  };

  const send = async (rest, body, method) => ctx.post(`listings/${rest}`, body, method);
  const approve = async () => {
    const items = [...R.ticks].filter(([, t]) => t.can.includes("approve")).map(([id, t]) => ({ id, sha: t.sha })), was = new Map(R.ticks);
    R.notes = [];
    for (let i = 0; i < items.length; i += ACT) {
      let r;
      try { r = await send("approve", { items: items.slice(i, i + ACT) }); }
      catch (e) { if (e.status !== 409 || !e.detail || typeof e.detail !== "object") throw e; r = e.detail; }
      for (const id of list(r.done)) { R.ticks.delete(id); R.moved.delete(id); }
      for (const x of list(r.changed)) { R.ticks.delete(x.id); R.moved.add(x.id); }
      R.notes.push(...list(r.changed).map(x => ({ name: x.title || (was.get(x.id) || {}).name || `#${x.id}`, why: T.was_changed })),
        ...list(r.refused).map(x => ({ name: (was.get(x.id) || {}).name || `#${x.id}`, why: x.why })));
      toast(r.said, list(r.done).length ? "success" : "warn");
    }
    await ctx.reload();
  };
  const back = async () => {
    const ids = [...R.ticks].filter(([, t]) => t.can.includes("back")).map(([id]) => id);
    const r = await askText(ctx, { title: count(T.back_title, ids.length), label: T.back_label, hint: T.back_hint, need: T.back_need, max: 1000, ok: T.back_go,
      text: ((ctx.lists || {}).make || {}).back,
      go: async text => {
        let r;
        for (let i = 0; i < ids.length; i += ACT) { r = await send("back", { ids: ids.slice(i, i + ACT), note: text }); for (const id of list(r.done)) R.ticks.delete(id); }
        return r;
      } });
    if (!r) return;
    toast(r.said, "success", 7000);
    await ctx.reload();
  };
  const looked = async ids => {
    for (let i = 0; i < ids.length; i += BATCH) toast((await ctx.post("images/looked", { ids: ids.slice(i, i + BATCH) })).said, "success");
    await ctx.reload();
  };

  const drawTools = () => {
    const mine = d.rows.filter(tickable), on = mine.filter(r => R.ticks.has(r.id)).length;
    if (!ctx.v.may || !mine.length && !R.ticks.size) { put(tools); return; }
    const all = [...R.ticks.values()], can = k => all.filter(t => t.can.includes(k)).length;
    const look = [...new Set(all.filter(t => !t.can.includes("approve")).flatMap(t => t.look))];
    const off = all.length - on, box = checkbox(W.tick_all, mine.length && on === mine.length, yes => { for (const r of mine) if (yes) setTick(r, true); else R.ticks.delete(r.id); ctx.draw(); }, { fk: "tickall" });
    box.querySelector("input").indeterminate = on > 0 && on < mine.length;
    const go = (n, words, words_n, tip, fn, cls, fk) => {
      const x = btn(n ? fill(words_n, { n: int(n) }) : words, n ? tip : all.length ? T.none_approve : T.none_ticked, act(ctx, fn), cls, fk);
      if (!n) x.disabled = true;
      return x;
    };
    put(tools, box, h("span", { class: "small dim pics-ticked", role: "status" }, all.length ? [fill(W.ticked, { n: int(all.length) }), off ? `, ${fill(W.elsewhere, { n: int(off) })}` : ""] : ""),
      h("div", { class: "pics-acts" }, look.length ? btn(fill(T.looked, { n: int(look.length) }), T.looked_tip, act(ctx, () => looked(look)), "", "looked") : null,
        go(can("back"), T.back, T.back_n, T.back_hint, back, "", "back"), go(can("approve"), T.approve, T.approve_n, T.approve_tip, approve, "primary", "approve"),
        all.length ? btn(W.untick, null, () => { R.ticks.clear(); ctx.draw(); }, "ghost", "untick") : null));
  };
  const setTick = (r, on) => { if (on) { R.ticks.set(r.id, tick(r)); R.moved.delete(r.id); } else R.ticks.delete(r.id); };

  const card = r => {
    const E = R.edit.get(r.id), title = r.title || T.no_title, pics = list(r.images), venue = r.venue_name || r.venue || "";
    const hidden = ctx.v.guest && !r.description && !pics.length;
    return h("article", { class: "card pics-item", "data-id": r.id, "data-state": r.state, "aria-labelledby": `pics-t${r.id}` },
      h("div", { class: "pics-ih" },
        tickable(r) && !E ? h("label", { class: "pics-tick" }, h("input", { type: "checkbox", checked: R.ticks.has(r.id), "data-fk": `tick:${r.id}`, "aria-label": fill(T.tick, { title }), onchange: e => { setTick(r, e.target.checked); ctx.draw(); } })) : null,
        h("div", { class: "grow" }, h("h3", { id: `pics-t${r.id}` }, r.title ? theirs(r.title) : hidden ? theirs(r.item || r.item_key || "") : h("span", { class: "muted" }, title)),
          h("p", { class: "tiny muted" }, venue ? h("span", null, venue) : null, r.item && r.item !== r.title ? [venue ? " · " : "", `${T.item}: `, theirs(r.item)] : null)),
        h("span", { class: `badge ${{ ready: "s-green", used: "s-blue", refused: "s-amber" }[r.state] || (list(r.can).includes("approve") ? "s-amber" : "s-grey")}` }, r.state_label || T.states[r.state] || r.state)),
      R.moved.has(r.id) ? h("div", { class: "banner warn pics-moved" }, T.was_changed) : null,
      hidden ? h("p", { class: "small muted" }, T.hidden) : null,
      E ? editor(r, E) : [
        hidden ? null : pics.length ? h("div", { class: "pics-strip" }, pics.map((x, i) => h("figure", null, thumb(ctx, x, pics, `pic:${r.id}:${x.id}`),
          h("figcaption", { class: "tiny" }, i === 0 ? h("span", { class: "pics-first" }, `${T.first_one}. `) : null, theirs(x.badge),
            x.check === "not_checked" ? h("span", { class: "gold" }, ` ${W.pics.unlooked}`) : null, x.state !== "usable" ? h("span", { class: "neg" }, ` ${x.state_label}`) : null)))) : h("p", { class: "small muted" }, T.no_pictures),
        hidden ? null : text(r)],
      problems(list(r.problems), r.state === "refused" ? T.problems : T.waits, "pics-problems"), problems(list(r.warnings), T.warnings, "pics-warnings"),
      E ? null : details(r),
      h("div", { class: "pics-ifoot" }, h("div", { class: "tiny muted grow" }, [r.approved ? (r.approved_on ? fill(T.approved, { day: day(r.approved_on) }) : T.approved_plain) : "",
        r.listed ? fill(r.changed ? T.changed : T.listed, { venue }) : "", r.updated_on ? fill(T.updated, { day: day(r.updated_on) }) : ""].filter(Boolean).join(" ")),
      !E && ctx.v.may && list(r.can).includes("edit") ? btn(T.edit, null, () => { R.edit.set(r.id, { ...now(r), was: now(r), sha: r.sha, over: false, err: "", n: 0, cards: [] }); ctx.draw(); focus(`edit:${r.id}:title`); }, "", `edit:${r.id}`) : null));
  };
  const focus = fk => { const x = ctx.root.querySelector(`[data-fk="${CSS.escape(fk)}"]`); if (x) x.focus(); };
  const problems = (rows, title, cls) => rows.length ? h("div", { class: `pics-says ${cls}` }, h("b", { class: "tiny" }, title), h("ul", null, rows.map(x => h("li", null, theirs(x))))) : null;
  const text = r => {
    const t = String(r.description || ""), key = `text:${r.id}`, all = ctx.S.open.get(key) || t.length <= TEXT_SHORT + 80;
    if (!t) return h("p", { class: "small muted" }, T.no_text);
    return h("div", { class: "pics-text" }, theirs(all ? t : `${t.slice(0, TEXT_SHORT).trimEnd()} …`, "pics-desc small", "div"),
      t.length > TEXT_SHORT + 80 ? h("button", { class: "pics-link small", type: "button", "aria-expanded": String(!!all), "data-fk": key, onclick: () => { ctx.S.open.set(key, !all); ctx.draw(); } }, all ? T.less : fill(T.whole, { n: int(t.length - TEXT_SHORT) })) : null);
  };
  const details = r => {
    const a = Array.isArray(r.aspects) ? r.aspects.map(x => Array.isArray(x) ? x : [x && x.name, x && x.value]) : Object.entries(r.aspects || {});
    const rows = [[T.category, r.category], [T.condition, r.condition], ...a.map(([k, x]) => [k, Array.isArray(x) ? x.join(", ") : x])].filter(([, x]) => x !== undefined && x !== null && x !== "");
    if (!rows.length && !r.unit_ref) return null;
    return fold(ctx, `item:${r.id}`, T.details, [r.unit_ref ? h("p", { class: "small" }, around(T.unit, { unit: r.unit_ref })) : null,
      h("dl", { class: "pics-dl small" }, rows.map(([k, x]) => [h("dt", null, theirs(k)), h("dd", null, theirs(String(x)))]))], { cls: "small" });
  };

  const editor = (r, E) => {
    const id = r.id, max = Number((list(d.venues).find(x => x.key === r.venue) || {}).title_max) || 0;
    const title = h("input", { type: "text", value: E.title, "data-fk": `edit:${id}:title`, autocomplete: "off" }), n = h("div", { class: "hint", role: "status" });
    const ta = h("textarea", { rows: 8, "data-fk": `edit:${id}:text` });
    ta.value = E.description;
    const say = () => { const len = [...title.value].length; n.textContent = max ? fill(T.count, { n: int(len), max: int(max) }) : fill(T.count_free, { n: int(len) }); n.classList.toggle("neg", !!max && len > max); };
    title.addEventListener("input", () => { E.title = title.value; say(); });
    ta.addEventListener("input", () => { E.description = ta.value; });
    title.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); save.click(); } });
    say();
    const move = fn => { fn(); E.n += 1; ctx.draw(); };
    const known = new Map([...list(r.images), ...E.cards].map(x => [x.id, x]));
    const put_in = cards => move(() => { E.cards.push(...cards); E.images = [...new Set([...E.images, ...cards.map(x => x.id)])]; });
    const more = act(ctx, async () => {
      const got = await choosePictures(ctx, E.images);
      if (Array.isArray(got)) put_in(got);
      else if (got === "new") await addPhotos(ctx, [], { item: { id: r.unit_ref || r.item_key, name: r.item || r.item_key }, then: async cards => { put_in(cards); await ctx.reload(); } });
    });
    const save = btn(W.save, null, act(ctx, async () => {
      E.err = max && [...E.title.trim()].length > max ? fill(T.too_long, { venue: r.venue_name || r.venue, max: int(max) }) : "";
      if (E.err) { E.n += 1; ctx.draw(); return; }
      const body = Object.fromEntries(["title", "description", "images"].filter(k => !same(E[k], E.was[k])).map(k => [k, E[k]]));
      if (!Object.keys(body).length) { R.edit.delete(id); ctx.draw(); toast(W.nothing); return; }
      let a;
      try { a = await send(String(id), { sha: E.sha, ...body }, "PUT"); }
      catch (e) {
        const fresh = e.status === 409 && e.detail && typeof e.detail === "object" ? e.detail.row || e.detail : null;
        if (!fresh || fresh.id !== id) { E.err = why(ctx, e); E.n += 1; ctx.draw(); return; }
        d.rows = d.rows.map(x => x.id === id ? fresh : x);
        meet(fresh);
        ctx.draw();
        return;
      }
      R.edit.delete(id);
      R.ticks.delete(id);
      R.moved.delete(id);
      toast(a.said, "success");
      await ctx.reload();
      const on = document.activeElement;
      if (!on || on === document.body || on.closest(`.pics-item[data-id="${id}"]`)) focus(`edit:${id}`);
    }), "primary", `edit:${id}:save`);
    return h("div", { class: "pics-edit" },
      E.over ? h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("p", null, T.saved_over), h("details", { class: "small" }, h("summary", null, T.now), h("p", null, h("b", null, theirs(E.was.title))), theirs(E.was.description, "pics-desc", "div")))) : null,
      labelled(T.title, title), n, labelled(T.text, ta),
      E.images.length ? h("div", { class: "pics-strip" }, E.images.map((x, i) => known.has(x) ? h("figure", null, thumb(ctx, known.get(x), list(r.images), null), h("figcaption", { class: "pics-order" },
        i ? h("button", { class: "pics-link tiny", type: "button", "data-fk": `edit:${id}:first:${x}`, onclick: () => move(() => { E.images = [x, ...E.images.filter(y => y !== x)]; }) }, T.first) : h("span", { class: "tiny pics-first" }, T.first_one),
        h("button", { class: "pics-link tiny", type: "button", "data-fk": `edit:${id}:out:${x}`, onclick: () => move(() => { E.images = E.images.filter(y => y !== x); }) }, T.out))) : null)) : null,
      h("div", { class: "row" }, btn(T.more, null, more, "", `edit:${id}:more`)),
      E.err ? h("p", { class: "pics-err small", role: "alert" }, E.err) : null,
      h("div", { class: "row" }, save, btn(W.cancel, null, () => { R.edit.delete(id); ctx.draw(); focus(`edit:${id}`); }, "ghost", `edit:${id}:cancel`)));
  };

  const draw = () => {
    const none = !d.all && !R.q && !R.venue, shut = ctx.v.guest && !d.rows.length && d.all > 0;
    put(top, none ? startPanel(ctx) : [consentBanner(ctx), ...says(ctx), makeBanner(ctx)]);
    for (const x of [filters, tools, notes, grid, foot]) x.hidden = none || shut && x !== grid;
    if (none) return;
    if (shut) { put(grid, h("p", { class: "empty" }, count(T.guest_has, d.all))); return; }
    drawFilters();
    drawTools();
    put(notes, notesBox(ctx, R, ctx.draw));
    const sig = r => { const E = R.edit.get(r.id); return JSON.stringify([r, R.ticks.has(r.id), R.moved.has(r.id), E ? [E.n, E.sha] : 0, ctx.v.may, ctx.S.open.get(`text:${r.id}`)]); };
    patchChildren(grid, d.rows.length ? d.rows.map(r => ({ key: String(r.id), sig: sig(r), make: () => card(r) }))
      : [{ key: "none", sig: `none${R.state}`, make: () => h("p", { class: "empty" }, R.state === "look" && !R.q && !R.venue ? T.none_look : T.none) }]);
    put(foot, pager(ctx, R, { total: d.total, more: d.more === true ? (d.rows[d.rows.length - 1] || {}).id : d.more, here: d.rows.length, size: ROWS, go: ctx.reload }));
  };
  return { el, load, draw };
}

async function choosePictures(ctx, have) {
  const T = ctx.W.review, picked = new Map(), stack = [];
  const grid = h("div", { class: "pics-choose" }), foot = h("div", { class: "row" });
  const read = async () => {
    const got = await ctx.get(`images?${new URLSearchParams({ state: "usable", n: THUMBS, ...(stack.length ? { before: stack[stack.length - 1] } : {}) })}`);
    const rows = list(got.images).filter(x => !have.includes(x.id));
    put(grid, rows.length ? rows.map(x => h("label", { class: "pics-pick", "data-id": x.id }, h("input", { type: "checkbox", checked: picked.has(x.id), "aria-label": fill(ctx.W.pics.tick, { id: x.id }),
      onchange: e => { if (e.target.checked) picked.set(x.id, x); else picked.delete(x.id); paint(); } }), img(ctx, x, true), h("span", { class: "tiny" }, theirs(x.alt || x.badge)))) : h("p", { class: "muted small" }, T.more_empty));
    put(foot, stack.length ? btn(ctx.W.prev, null, act(ctx, () => { stack.pop(); return read(); })) : null, got.more ? btn(ctx.W.next, null, act(ctx, () => { stack.push(got.more); return read(); })) : null);
  };
  await read();
  let box = null;
  const paint = () => { if (box) setText(box.okBtn, picked.size ? count(T.more_go, picked.size) : T.more_go[0]); };
  const done = dialog(ctx, { title: T.more_title, text: T.more_text, wide: true, ok: T.more_go[0], body: [h("div", { class: "row" }, btn(T.more_new, null, () => box && box.finish("new"), "", "more:new")), grid, foot],
    go: say => { if (!picked.size) { say(T.more_none); return undefined; } return [...picked.values()]; } });
  const shown = document.querySelector("#overlay .modal");
  box = shown && shown.pics;
  return done;
}

function startPanel(ctx) {
  const T = ctx.W.start, c = ctx.v.counts, may = ctx.v.may, n = missing(ctx), L = ctx.lists || {};
  const say = L.make && L.make.line && (n || L.venue === "") ? theirs(L.make.line) : T.make_text;
  const step = (done, title, words, ...acts) => h("li", { "data-done": done ? "1" : null }, h("span", { class: "pics-num", "aria-hidden": "true" }, done ? "✓" : null),
    h("div", null, h("b", null, title), words ? h("p", { class: "small dim" }, words) : null, title === T.photos ? asked : null, may ? h("div", { class: "row" }, acts) : null));
  const have = [c.pictures ? count(T.have_pictures, c.pictures) : "", c.active ? count(T.have_permissions, c.active) : ""].filter(Boolean).join(" ");
  const asked = c.open ? h("p", { class: "small gold" }, count(T.asked, c.open), " ", may ? btn(T.asked_go, null, act(ctx, () => ctx.go("permissions")), "", "start:asked") : null) : null;
  return h("div", { class: "card pics-start" }, h("h2", null, T.title), h("p", null, T.text), ctx.v.guest ? h("p", { class: "muted" }, T.guest) : null,
    ctx.v.guest ? null : h("ol", null,
      step(have, T.photos, have || T.photos_text, btn(T.photos_go, null, () => addPhotos(ctx), c.pictures ? "" : "primary", "start:photos"), btn(T.rights_go, null, () => addPermission(ctx), "", "start:rights")),
      step(ctx.v.key, T.key, ctx.v.key ? T.key_done : T.key_text, ctx.v.key ? null : btn(T.key_go, null, act(ctx, () => ctx.go("setup")), "", "start:key")),
      step(false, T.make, say, n ? btn(makeWords(ctx), ctx.W.make.tip, () => makeDialog(ctx), "primary", "start:make") : null)),
    consentBanner(ctx), says(ctx));
}

async function makeDialog(ctx) {
  const M = ctx.W.make;
  let v;
  try { v = await ctx.get("listings/make"); } catch (e) { oops(ctx, e); return; }
  const n = h("input", { type: "number", min: "1", max: String(v.n_missing), step: "1", inputmode: "numeric", class: "pics-n", value: String(v.n) });
  const kinds = list(v.kinds).map(k => ({ k, el: h("input", { type: "number", min: "0", step: "1", inputmode: "numeric", class: "pics-n", value: String(k.count) }) }));
  const model = h("select", null, list(v.models).map(m => h("option", { value: m.id }, isNum(m.usd_per_1000) ? fill(M.price, { name: m.name, usd: price(m.usd_per_1000) }) : m.name)));
  model.value = v.model;
  const line = h("p", { class: "pics-estimate", role: "status" }), stop = h("div"), more = h("div");
  const whole = (el, lo, hi) => { const x = Number(el.value); return el.value.trim() && Number.isInteger(x) && x >= lo && x <= hi ? x : null; };
  const read = () => {
    const a = whole(n, 1, v.n_missing), k = Object.fromEntries(kinds.map(x => [x.k.key, whole(x.el, 0, 99)]));
    return a === null ? fill(M.bad_n, { n: int(v.n_missing) }) : Object.values(k).includes(null) ? M.bad_kind : { n: a, kinds: k, model: model.value };
  };
  let asked = 0, box = null, fresh = true, first = true;
  const paint = () => {
    const E = v.estimate || {}, ok = v.ok && fresh, notes = list(v.notes);
    put(line, fresh ? E.line : M.wait);
    if (first) put(more, notes.length ? h("div", { class: "banner info pics-also" }, h("div", { class: "grow" }, h("b", null, M.notes), h("ul", null, notes.map(x => h("li", null, x.text, " ",
      x.path ? btn(x.button, null, act(ctx, async e => { const at = e.currentTarget; await ordered(ctx, x); at.replaceWith(h("span", { class: "dim" }, M.asked)); }), "", "make:unused") : x.href ? link(x.button || ctx.W.setup.venue_link, x.href) : null))))) : null);
    first = false;
    put(stop, fresh && list(v.blocked).length ? h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("b", null, M.blocked),
      h("ul", null, v.blocked.map(x => h("li", null, x.text, " ", x.href ? link(x.button || ctx.W.setup.venue_link, x.href) : null))))) : null);
    if (!box) return;
    setText(box.okBtn, E.usd > 0 ? fill(M.go, { usd: price(E.usd) }) : M.go_free);
    box.okBtn.disabled = !ok;
  };
  const ask = debounce(async () => {
    const q = read(), at = ++asked;
    box.say(typeof q === "string" ? q : "");
    if (typeof q === "string") return;
    try {
      const got = await ctx.get(`listings/make?${new URLSearchParams({ n: q.n, model: q.model, kinds: Object.entries(q.kinds).map(([k, x]) => `${k}:${x}`).join(",") })}`);
      if (at !== asked) return;
      v = got; fresh = true;
      paint();
    } catch (e) { if (at === asked) { put(line); box.say(why(ctx, e)); } }
  }, 350);
  for (const el of [n, model, ...kinds.map(x => x.el)]) el.addEventListener("input", () => { fresh = false; asked += 1; paint(); ask(); });
  const done = dialog(ctx, { title: v.title || M.title, text: v.intro, wide: false, ok: M.go_free,
    body: [more, labelled(M.n, n, fill(M.n_hint, { n: int(v.n_missing) })), h("fieldset", { class: "pics-kinds" }, h("legend", null, M.kinds), kinds.map(x => labelled(x.k.label, x.el, x.k.hint))), labelled(M.model, model), line, stop], after: () => paint(),
    go: async say => {
      const q = read();
      if (typeof q === "string") { say(q); return undefined; }
      try { return await ctx.post("listings/make", { ...q, usd: v.estimate.usd }); }
      catch (e) {
        if (e.status !== 409 || !e.detail || typeof e.detail !== "object" || !e.detail.estimate) throw e;
        v = e.detail;
        fresh = true;
        paint();
        say(e.detail.said || M.changed);
        return undefined;
      }
    } });
  const shown = document.querySelector("#overlay .modal");
  box = shown && shown.pics;
  paint();
  const r = await done;
  if (!r) return;
  toast(r.said, "success");
  await ctx.reload().catch(() => {  });
}

const SHOW = { unknown: { show: "unknown" }, unlooked: { show: "unlooked" }, web: { show: "web" }, upload: { kind: "upload" }, made: { kind: "made" }, listing: { kind: "listing" },
  held: { state: "held" }, rejected: { state: "rejected" } };

function pictures(ctx) {
  const T = ctx.W.pics, P = ctx.S.pics, W = ctx.W;
  const filters = h("div", { class: "pics-filters" }), jobs = h("p", { class: "small dim", role: "status" }), tools = h("div", { class: "pics-tools" }), notes = h("div"),
    grid = h("div", { class: "pics-tiles" }), foot = h("div");
  const el = h("section", { class: "pics-pics", "aria-label": W.parts.pictures }, filters, jobs, tools, notes, grid, foot);
  let d = { images: [], total: 0, more: 0, counts: {}, jobs: {} };
  const load = async () => {
    const got = await ctx.get(`images?${new URLSearchParams({ ...(SHOW[P.show] || {}), ...(P.site ? { site: P.site } : {}), ...(P.stack.length ? { before: P.stack[P.stack.length - 1] } : {}), n: THUMBS })}`);
    if (!got.images.length && P.stack.length) { P.stack.pop(); return load(); }
    return () => { d = got; for (const x of d.images) if (P.ticks.has(x.id)) P.ticks.set(x.id, x); };
  };
  const again = () => { P.stack = []; P.ticks.clear(); return ctx.reload(); };
  const pick = (label, value, options, set, fk) => {
    const s = h("select", { "aria-label": label, "data-fk": fk, onchange: e => { set(e.target.value); again().catch(x => oops(ctx, x)); } }, options.map(([k, x]) => h("option", { value: k }, x)));
    s.value = value;
    return s;
  };
  const drawFilters = () => {
    const c = ctx.v.counts, n = { "": c.pictures, unknown: c.unknown, unlooked: c.unlooked, held: d.counts.held, rejected: d.counts.rejected };
    const shows = Object.entries(T.filters).filter(([k]) => !["unknown", "unlooked", "held", "rejected"].includes(k) || n[k] || k === P.show).map(([k, x]) => [k, n[k] ? `${x} (${int(n[k])})` : x]);
    const sites = [...new Set([...list(ctx.v.sites), P.site].filter(Boolean))];
    put(filters, pick(T.show, P.show, shows, x => { P.show = x; }, "show"),
      sites.length ? pick(T.site, P.site, [["", T.any_site], ...sites.map(x => [x, x])], x => { P.site = x; }, "site") : null,
      ctx.v.may ? btn(T.add, T.drop_hint, () => addPhotos(ctx), "primary pics-add", "add") : null);
  };
  const ids = () => [...P.ticks.keys()];
  const origin = async more => {
    const all = ids(), left = [];
    for (let i = 0; i < all.length; i += BATCH) {
      const r = await ctx.post("images/origin", { ids: all.slice(i, i + BATCH), ...more });
      left.push(...list(r.left));
      toast(r.said, r.done.length ? "success" : "warn");
    }
    P.ticks.clear();
    await sureAbout(ctx, left, more, P);
    await ctx.reload();
  };
  const batch = async (rest, more = {}) => {
    const all = ids();
    let said = "";
    for (let i = 0; i < all.length; i += BATCH) said = (await ctx.post(`images/${rest}`, { ids: all.slice(i, i + BATCH), ...more })).said;
    P.ticks.clear();
    toast(said, "success");
    await ctx.reload();
    return true;
  };
  const showsItem = async all => {
    const f = await itemField(ctx), own = all.some(x => x.kind === "upload"), it = h("input", { type: "checkbox" });
    if (!f.any) f.box = h("p", { class: "muted" }, T.none);
    const r = await dialog(ctx, { title: T.shows_title, text: T.shows_text, ok: W.save,
      body: [f.box, own ? h("label", { class: "pics-check" }, it, h("span", null, T.this_item, h("span", { class: "hint pics-block" }, T.this_item_tip))) : null],
      go: async say => {
        const what = f.get(), ids_ = all.filter(x => x.state !== "rejected").map(x => x.id);
        if (!what) { say(T.shows_unknown); return undefined; }
        let got;
        for (let i = 0; i < ids_.length; i += BATCH) got = await ctx.post("images/shows", { ids: ids_.slice(i, i + BATCH), unit: "", shows: "", ...what, ...(own && it.checked ? { this_item: true } : {}) });
        return got;
      } });
    if (!r) return;
    P.ticks.clear();
    toast(r.said, "success");
    await ctx.reload();
  };
  const drawTools = () => {
    const shown = d.images, on = shown.filter(x => P.ticks.has(x.id)).length, all = [...P.ticks.values()];
    if (!ctx.v.may || !shown.length && !all.length) { put(tools); return; }
    const has = fn => all.some(fn), live = x => x.state !== "rejected", off = all.length - on;
    const box = checkbox(W.tick_all, shown.length && on === shown.length, yes => { for (const x of shown) if (yes) P.ticks.set(x.id, x); else P.ticks.delete(x.id); ctx.draw(); }, { fk: "tickall" });
    box.querySelector("input").indeterminate = on > 0 && on < shown.length;
    const files = has(x => live(x) && x.kind === "upload");
    put(tools, box, h("span", { class: "small dim pics-ticked", role: "status" }, all.length ? [fill(W.ticked, { n: int(all.length) }), off ? `, ${fill(W.elsewhere, { n: int(off) })}` : ""] : ""),
      all.length ? h("div", { class: "pics-acts" },
        files ? checkbox(T.this_item, P.item, x => { P.item = x; }, { fk: "thisitem", tip: T.this_item_tip, cls: "small" }) : null,
        files ? btn(T.own, T.own_tip, act(ctx, () => origin({ own: true, this_item: P.item })), "primary", "own") : null,
        files && list(ctx.v.covers).length ? btn(T.covered, null, act(ctx, async () => { const g = await whichPermission(ctx); if (g) await origin({ grant_id: g, this_item: P.item }); }), "", "covered") : null,
        has(live) ? btn(T.shows_go, T.shows_text, act(ctx, () => showsItem(all)), "", "shows") : null,
        has(x => live(x) && x.check === "not_checked") ? btn(T.looked, T.looked_tip, act(ctx, () => batch("looked")), "", "looked") : null,
        has(live) ? btn(T.reject, T.reject_text, act(ctx, () => askText(ctx, { title: count(T.reject_title, all.length), text: T.reject_text, label: T.reject_label, ok: T.reject, danger: true, go: text => batch("reject", { why: text }) })), "danger", "reject") : null,
        has(x => !live(x)) ? btn(T.restore, null, act(ctx, () => batch("restore")), "", "restore") : null,
        btn(W.untick, null, () => { P.ticks.clear(); ctx.draw(); }, "ghost", "untick")) : shown.some(x => x.unknown) ? h("span", { class: "small dim pics-acts" }, T.tick_unknown) : null);
  };
  const tile = x => h("figure", { class: "pics-tile", "data-id": x.id, "data-state": x.state },
    h("div", { class: "pics-tp" }, thumb(ctx, x, d.images, `pic:${x.id}`),
      ctx.v.may ? h("label", { class: "pics-tick" }, h("input", { type: "checkbox", checked: P.ticks.has(x.id), "data-fk": `tick:${x.id}`, "aria-label": fill(T.tick, { id: x.id }), onchange: e => { if (e.target.checked) P.ticks.set(x.id, x); else P.ticks.delete(x.id); ctx.draw(); } })) : null),
    h("figcaption", { class: "tiny" }, h("b", null, theirs(x.badge)), x.state !== "usable" ? h("div", { class: x.state === "rejected" ? "neg" : "gold" }, x.state_label) : null,
      x.why ? h("div", { class: "muted pics-why", title: held(ctx, x) }, theirs(held(ctx, x))) : x.check === "not_checked" ? h("div", { class: "gold" }, T.unlooked) : null));
  const draw = () => {
    if (ctx.v.guest) { put(grid, h("p", { class: "empty" }, ctx.v.counts.pictures ? count(T.guest_has, ctx.v.counts.pictures) : T.empty_guest)); return; }
    drawFilters();
    const n = (d.jobs.queued || 0) + (d.jobs.running || 0);
    put(jobs, n ? fill(n === 1 ? T.working_one : T.working, { n: int(n) }) : "", d.library === false && ctx.v.member ? ` ${(d.words || {}).no_library || ""}` : "");
    drawTools();
    put(notes, notesBox(ctx, P, ctx.draw));
    patchChildren(grid, d.images.length ? d.images.map(x => ({ key: String(x.id), sig: JSON.stringify([x, P.ticks.has(x.id), ctx.v.may]), make: () => tile(x) }))
      : [{ key: "none", sig: String(!!ctx.v.counts.pictures), make: () => h("p", { class: "empty" }, ctx.v.counts.pictures ? T.none : T.empty) }]);
    put(foot, pager(ctx, P, { total: d.total, more: d.more, here: d.images.length, size: THUMBS, go: ctx.reload }));
  };
  return { el, load, draw };
}

async function itemField(ctx, preset = null) {
  const T = ctx.W.pics, id = "pics-items", known = new Map();
  let pieces = [];
  try { pieces = list((await ctx.get("listings/pieces")).pieces); } catch {  }
  if (preset && !pieces.some(x => x.id === preset.id)) pieces.unshift(preset);
  for (const x of pieces) known.set(x.name.trim().toLowerCase(), x);
  const el = h("input", { type: "text", list: id, autocomplete: "off", placeholder: T.shows_none, "data-k": "shows" });
  if (preset) el.value = (pieces.find(x => x.id === preset.id) || preset).name;
  return { any: pieces.length > 0, el, box: pieces.length ? [labelled(T.shows, el, T.shows_hint), h("datalist", { id }, pieces.map(x => h("option", { value: x.name })))] : null,
    get: () => { const t = el.value.trim().toLowerCase(); return !t ? {} : known.has(t) ? { unit: known.get(t).id, shows: known.get(t).name } : null; } };
}

function whichPermission(ctx) {
  const T = ctx.W.pics, s = h("select", null, list(ctx.v.covers).map(g => h("option", { value: g.id }, g.name)));
  return dialog(ctx, { title: T.covered_title, text: T.covered_text, body: labelled(T.covered_label, s), ok: T.covered_go, go: () => Number(s.value) || undefined });
}

async function sureAbout(ctx, left, more, P) {
  const T = ctx.W.pics, near = left.filter(x => x.near);
  P.notes = left.filter(x => !x.near).slice(0, 50).map(x => ({ name: x.name || `#${x.id}`, why: x.why }));
  if (!near.length) return;
  const r = await dialog(ctx, { title: T.sure_title, ok: count(more.own ? T.sure_own : T.sure_grant, near.length),
    body: h("ul", { class: "pics-near" }, near.slice(0, 60).map(x => h("li", null, img(ctx, { id: x.id }, true), theirs(x.why, "small")))),
    go: () => ctx.post("images/origin", { ids: near.map(x => x.id), ...more, sure: true }) });
  if (!r) { P.notes = [...P.notes, ...near.slice(0, 50).map(x => ({ name: `#${x.id}`, why: x.why }))]; return; }
  P.notes = [...P.notes, ...list(r.left).slice(0, 50).map(x => ({ name: `#${x.id}`, why: x.why }))];
  toast(r.said, "success");
}

async function addPhotos(ctx, dropped = [], { item: preset = null, then = null } = {}) {
  const shows = await itemField(ctx, preset);
  const T = ctx.W.pics, most = ctx.v.file_mb * 1048576, chosen = [];
  const covers = list(ctx.v.covers), names = h("ul", { class: "pics-files small" }), progress = h("p", { class: "small", role: "status" });
  let running = false, stopped = false, work = null;
  const pickFile = h("input", { type: "file", multiple: true, accept: "image/png,image/jpeg,image/webp,image/gif", class: "pics-sr", tabindex: "-1", "aria-hidden": "true" });
  const drop = h("div", { class: "pics-drop" }, h("p", null, T.drop), h("button", { class: "btn", type: "button", autofocus: true, onclick: () => pickFile.click() }, T.choose), pickFile,
    h("p", { class: "tiny muted" }, fill(T.add_text, { mb: ctx.v.file_mb })));
  let box = null;
  const take = files => {
    const bad = [];
    for (const f of files) {
      if (!/^image\/(png|jpe?g|webp|gif)$/i.test(f.type)) bad.push(fill(T.not_picture, { name: f.name }));
      else if (f.size > most) bad.push(fill(T.too_big, { name: f.name, mb: ctx.v.file_mb }));
      else if (!chosen.some(x => x.name === f.name && x.size === f.size && x.lastModified === f.lastModified)) chosen.push(f);
    }
    if (box) box.say(bad.slice(0, 6).join("\n"));
    paint();
  };
  const paint = () => {
    put(names, chosen.slice(0, 8).map(f => h("li", null, theirs(f.name), " ", h("button", { class: "pics-link", type: "button", disabled: running || null, "aria-label": fill(T.drop_one, { name: f.name }), onclick: () => { chosen.splice(chosen.indexOf(f), 1); paint(); } }, "×"))),
      chosen.length > 8 ? h("li", { class: "muted" }, fill(T.and_more, { n: int(chosen.length - 8) })) : null);
    if (box) { setText(box.okBtn, chosen.length ? count(T.send, chosen.length) : T.send_none); }
  };
  pickFile.addEventListener("change", () => { take([...pickFile.files]); pickFile.value = ""; });
  drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", e => { e.preventDefault(); e.stopPropagation(); drop.classList.remove("over"); take([...e.dataTransfer.files]); });
  const grant = covers.length ? h("select", { "aria-label": T.covered_label }, covers.map(g => h("option", { value: g.id }, g.name))) : null;
  const whose = radios("pics-whose", [["own", T.mine, T.own_hint], ...(covers.length ? [["grant", T.theirs]] : [])], "own", v => { if (grant) grant.hidden = v !== "grant"; });
  if (grant) grant.hidden = true;
  const item = h("input", { type: "checkbox" });
  let added = 0, notes = [];
  const near = [], cards = [], word = () => ({ ...(whose.get() === "own" ? { own: true } : { grant_id: Number(grant.value) }), this_item: item.checked, ...shows.get() });
  const done = dialog(ctx, { title: T.add, ok: T.send_none, wide: true, cancel: ctx.W.close,
    body: [drop, names, shows.box, h("fieldset", null, h("legend", null, T.whose), whose.el, grant, h("label", { class: "pics-check" }, item, h("span", null, T.this_item, h("span", { class: "hint pics-block" }, T.this_item_tip)))),
      covers.length ? null : h("p", { class: "tiny muted" }, T.need_permission), progress],
    go: say => (work = sendAll(say)) });
  async function sendAll(say) {
    if (!chosen.length) { say(T.none_chosen); return undefined; }
    if (!shows.get()) { say(T.shows_unknown); shows.el.focus(); return undefined; }
    running = true;
    notes = [];
    const all = [...chosen], how = word();
    try {
      for (const [i, f] of all.entries()) {
        if (stopped) break;
        put(progress, fill(T.sending, { i: int(i + 1), n: int(all.length) }));
        try {
          const r = await ctx.post("images", { files: [{ name: f.name, data: await readFile(f) }], ...how });
          added += r.images.length;
          cards.push(...r.images);
          for (const x of list(r.left)) if (x.near) near.push(x); else notes.push({ name: f.name, why: x.why });
        } catch (e) {
          if (!e || ![413, 422].includes(e.status)) throw e;
          notes.push({ name: f.name, why: errText(e).replace(`${f.name}: `, "") });
        }
        chosen.splice(chosen.indexOf(f), 1);
        paint();
      }
    } finally { running = false; put(progress, added ? fill(T.sent, { n: int(added) }) : ""); }
    if (!notes.length) return true;
    say([T.left, ...notes.slice(0, 20).map(x => `${x.name}: ${x.why}`)].join("\n"));
    return undefined;
  }
  const shown = document.querySelector("#overlay .modal");
  box = shown && shown.pics;
  take(dropped);
  await done;
  stopped = true;
  if (work) await work.catch(() => {  });
  if (!added) return;
  toast(fill(T.sent, { n: int(added) }), "success");
  await sureAbout(ctx, near, word(), ctx.S.pics);
  ctx.S.pics.notes = [...ctx.S.pics.notes, ...notes.slice(0, 50)];
  if (then) { await then(cards); return; }
  Object.assign(ctx.S.pics, { show: "", site: "", stack: [] });
  if (ctx.root.isConnected) await ctx.go("pictures");
}

function permissions(ctx) {
  const T = ctx.W.rights, W = ctx.W;
  const head = h("div", { class: "pics-rh" }), rows = h("div", { class: "pics-grants" });
  const el = h("section", { class: "pics-rights", "aria-label": W.parts.permissions }, head, rows);
  let d = { grants: [], words: {}, venues: [] };
  const load = async () => { const got = await ctx.get("rights"); return () => { d = got; }; };
  ctx.rights = () => d;
  const draw = () => {
    put(head, h("p", { class: "dim" }, T.text), ctx.v.may ? btn(T.add, null, () => addPermission(ctx), "primary", "addright") : null);
    const mail = JSON.stringify([d.mailbox, d.others, ctx.v.may]);
    patchChildren(rows, d.grants.length ? d.grants.map(g => ({ key: String(g.id), sig: JSON.stringify(g) + mail, make: () => grantCard(ctx, d, g) }))
      : [{ key: "none", sig: "none", make: () => h("p", { class: "empty" }, T.empty) }]);
  };
  const after = () => {
    const id = new URLSearchParams(location.hash.split("?")[1] || "").get("permission"), here = `${PAGE.nav}:${id}`;
    if (!id || ctx.S.went === here) return;
    ctx.S.went = here;
    const x = rows.querySelector(`[data-k="${CSS.escape(id)}"]`);
    if (!x) { toast(W.not_there, "warn"); return; }
    x.open = true;
    const go = (n = 60) => requestAnimationFrame(() => { if (x.isConnected) into(x); else if (n) go(n - 1); });
    go();
  };
  return { el, load, draw, after };
}

async function onGrant(ctx, rest, body, method) {
  const r = await ctx.post(`rights/${rest}`, body, method);
  toast(r.said, r.ok ? "success" : "warn", r.ok ? 5000 : 9000);
  ctx.S.open.set(`grant:${r.grant.id}`, true);
  await ctx.reload();
  return r;
}

function grantCard(ctx, d, g) {
  const T = ctx.W.rights, can = k => ctx.v.may && list(g.can).includes(k), open = ["draft", "waiting"].includes(g.status), id = g.id;
  const day_ = g.valid_until ? fill(T.until, { day: day(g.valid_until) }) : "";
  const sum = h("span", { class: "pics-gs" }, h("span", { class: "grow" }, theirs(g.who, "pics-who"), list(g.sites).join() !== g.who ? [" ", theirs(list(g.sites).join(", "), "small muted")] : null),
    day_ && g.status === "active" ? h("span", { class: "tiny muted" }, day_) : null, h("span", { class: `badge ${{ active: "s-green", draft: "s-amber", waiting: "s-amber" }[g.status] || "s-grey"}` }, g.status_label));
  const facts = [g.why && g.why !== ctx.W.asked_why ? around(T.why, { why: g.why }) : null, g.confirmed_on ? fill(T.confirmed, { day: day(g.confirmed_on) }) : null, g.ended_on ? [fill(T.ended, { day: day(g.ended_on) }), ". ", g.end_why ? around(T.end_why, { why: g.end_why }) : null] : null,
    g.follows ? fill(T.follows, { id: g.follows }) : null].filter(Boolean);
  const part = (title, ...kids) => { const k = kids.flat(Infinity).filter(Boolean); return k.length ? h("section", { class: "pics-gp" }, h("h4", null, title), ...k) : null; };
  const blank = open && !list(g.table).some(x => x.from || x.yes && ["photos", "texts", "logos"].includes(x.field));
  const edit = can("edit") ? btn(blank ? T.edit_first : T.edit, T.edit_hint, () => editPermission(ctx, g), "", `gedit:${id}`) : null;
  const acts = [can("again") ? btn(T.again, T.again_tip, act(ctx, () => onGrant(ctx, `${id}/again`, {})), "", `again:${id}`) : null,
    can("withdraw") ? btn(T.withdraw, null, () => withdraw(ctx, d, g), "danger", `withdraw:${id}`) : null,
    can("refuse") ? btn(T.refuse, null, act(ctx, () => askText(ctx, { title: T.refuse_title, text: T.refuse_text, label: T.refuse_label, ok: T.refuse, danger: true, go: text => onGrant(ctx, `${id}/refuse`, { why: text }) })), "ghost", `refuse:${id}`) : null].filter(Boolean);
  const card = fold(ctx, `grant:${id}`, sum, h("div", { class: "pics-gb" },
    facts.length ? h("div", { class: "small dim pics-facts" }, facts.map(x => h("p", null, x))) : null,
    list(g.hosts).map(x => hostQuestion(ctx, g, x)),
    letterPart(ctx, d, g, can, part),
    list(g.proofs).length || can("proof") ? part(T.proofs, proofs(ctx, g, can)) : null,
    part(T.table, blank ? h("p", { class: "small muted" }, T.table_none) : [h("p", { class: "tiny muted" }, T.table_hint), rightsTable(ctx, g)], g.scope_note ? h("p", { class: "small" }, `${T.note}: `, theirs(g.scope_note)) : null, edit),
    open ? confirmPart(ctx, d, g, can, part) : null,
    acts.length ? h("div", { class: "row pics-gacts" }, acts) : null), { open: list(g.hosts).length > 0 || open && list(d.grants).filter(x => ["draft", "waiting"].includes(x.status)).length < 3, cls: "card pics-grant" });
  card.dataset.id = id;
  card.dataset.status = g.status;
  return card;
}

const rightsTable = (ctx, g) => h("div", { class: "pics-table", role: "table" }, list(g.table).map(x => h("div", { class: "pics-tr", role: "row", "data-field": x.field, "data-yes": x.yes ? "1" : "0" },
  h("span", { class: "pics-tl", role: "rowheader" }, x.label), h("span", { role: "cell", class: "pics-tw" }, h("span", { class: x.yes ? "pics-yes" : "pics-no" }, theirs(x.words)),
    x.from ? h("span", { class: "tiny muted pics-block" }, around(ctx.W.rights.read_from, { quote: x.from })) : null,
    x.from_missing ? h("span", { class: "tiny gold pics-block" }, theirs(x.from_missing)) : null))));

function hostQuestion(ctx, g, x) {
  const T = ctx.W.rights, vals = { host: x.host, who: g.who, site: list(g.sites).join(", "), page: x.page };
  const say = yes => act(ctx, () => onGrant(ctx, `${g.id}/host`, { host: x.host, yes }));
  return h("div", { class: "banner warn pics-host", "data-host": x.host }, h("div", { class: "grow" }, h("b", null, around(T.host, vals)), h("p", { class: "small" }, around(T.host_text, vals)),
    x.page ? h("p", { class: "tiny muted" }, around(T.host_seen, vals)) : null, x.note ? h("p", { class: "small" }, theirs(x.note)) : null,
    ctx.v.may ? h("div", { class: "row" }, btn(T.host_yes, null, say(true), "primary", `host:${x.host}:yes`), btn(T.host_no, null, say(false), "", `host:${x.host}:no`)) : null));
}

function letterPart(ctx, d, g, can, part) {
  const T = ctx.W.rights, L = g.letter, id = g.id, S = ctx.S, open = ["draft", "waiting"].includes(g.status);
  if (!open) return null;
  if (!L) {
    return can("edit") && !list(g.proofs).some(p => p.counts) ? part(T.letter, h("p", { class: "small dim" }, T.letter_none),
      btn(T.letter_make, T.letter_make_tip, act(ctx, async () => { const r = await ctx.post("pictures/ask", { grant_id: id }); toast(r.said, "success"); S.open.set(`grant:${r.grant.id}`, true); await ctx.reload(); }), "", `lmake:${id}`)) : null;
  }
  const state = L.state === "sent" ? h("p", { class: "small" }, fill(T.letter_on, { day: day(L.sent_on) })) : L.state === "sending" ? h("p", { class: "small", role: "status" }, T.letter_sending)
    : L.state === "unconfirmed" ? h("p", { class: "small gold" }, T.letter_unsure) : L.state === "failed" ? h("p", { class: "small neg" }, around(T.letter_failed, { why: L.why })) : null;
  if (!can("letter")) {
    return part(T.letter, state, L.state === "unconfirmed" && ctx.v.may ? btn(T.letter_found, null, act(ctx, () => onGrant(ctx, `${id}/letter/sent`, {})), "", `lfound:${id}`) : null,
      fold(ctx, `letter:${id}`, T.letter_read, [h("p", { class: "small" }, h("b", null, theirs(L.subject))), theirs(L.body, "pics-desc small", "div")], { cls: "small" }));
  }
  const key = k => `letter:${id}:${k}`;
  const to = typed(ctx, key("to"), h("input", { type: "email", autocomplete: "off", spellcheck: "false" }), L.to), subject = typed(ctx, key("subject"), h("input", { type: "text", maxlength: "300" }), L.subject);
  const body = typed(ctx, key("body"), h("textarea", { rows: 14, maxlength: "20000" }), L.body), gap = h("p", { class: "small gold", role: "status" }, T.letter_sign_gap);
  const mine = () => ({ to: to.value.trim(), subject: subject.value, body: body.value });
  const changed = () => ["to", "subject", "body"].some(k => S.typed.has(key(k)));
  const M = d.mailbox || {};
  const saved = async () => {
    if (!changed()) return L;
    const r = await ctx.post(`rights/${id}/letter`, mine(), "PUT");
    forget(ctx, `letter:${id}:`);
    return r.grant.letter;
  };
  const save = btn(T.letter_save, null, act(ctx, async () => { await saved(); toast(T.saved, "success"); await ctx.reload(); }), "", `lsave:${id}`);
  const send = btn(T.letter_send, M.ok ? fill(T.letter_send_tip, { address: M.address }) : null, act(ctx, async () => {
    const x = await saved();
    const r = await dialog(ctx, { title: T.letter_ask, text: fill(T.letter_ask_text, { to: x.to, address: M.address }), body: h("div", { class: "pics-preview" }, h("p", null, h("b", null, x.subject)), h("div", { class: "pics-desc small" }, x.body)), ok: T.letter_ask_go,
      go: () => ctx.post(`rights/${id}/letter/send`, { sha: x.sha }) });
    if (r) toast(r.said, r.ok ? "success" : "warn", r.ok ? 5000 : 9000);
    await ctx.reload();
  }), "primary", `lsend:${id}`);
  const look = () => {
    gap.hidden = !body.value.includes(ctx.v.sign);
    save.disabled = !changed();
    send.disabled = !M.ok || !gap.hidden || !to.value.trim();
  };
  for (const x of [to, subject, body]) x.addEventListener("input", look);
  look();
  return part(T.letter, state, h("p", { class: "small dim" }, T.letter_text), labelled(T.letter_to, to), labelled(T.letter_subject, subject), labelled(T.letter_body, body), gap,
    M.ok ? null : h("p", { class: "small dim" }, M.words),
    h("div", { class: "row" }, M.ok ? send : null, copyButton(T.letter_copy, T.letter_copy_tip, () => `${subject.value}\n\n${body.value}`, { cls: "btn sm pics-copy", done: T.letter_copied, select: body, failed: T.letter_copy_self }), save,
      btn(T.letter_marked, T.letter_marked_tip, act(ctx, async () => { await saved(); await onGrant(ctx, `${id}/letter/sent`, {}); }), "ghost", `lmark:${id}`)));
}

function proofs(ctx, g, can) {
  const T = ctx.W.rights, id = g.id, key = k => `proof:${id}:${k}`;
  const rows = list(g.proofs).length ? h("ul", { class: "pics-proofs" }, g.proofs.map(p => h("li", { "data-id": p.id },
    h("div", { class: "grow" }, theirs(p.name || p.kind), h("div", { class: "tiny muted" }, [p.sender ? around(T.proof_from, { sender: p.sender }) : null, p.sender && p.sent_on ? ", " : null, p.sent_on ? fill(T.proof_day, { day: day(p.sent_on) }) : null]),
      p.note ? h("div", { class: "tiny gold" }, p.note) : null),
    ctx.v.member ? h("a", { class: "btn sm", href: `api/rights/proofs/${Number(p.id)}`, download: "", "aria-label": `${T.proof_open}: ${p.name}` }, T.proof_open) : null,
    can("proof") ? h("button", { class: "btn sm ghost", type: "button", "data-fk": `pdrop:${p.id}`, "aria-label": `${T.proof_drop}: ${p.name}`, onclick: () => dialog(ctx, { title: T.proof_drop, text: around(T.proof_drop_ask, { name: p.name }), ok: T.proof_drop, danger: true,
      go: () => onGrant(ctx, `${id}/proofs/${p.id}`, undefined, "DELETE") }) }, T.proof_drop) : null))) : h("p", { class: "small muted" }, T.proofs_none);
  if (!can("proof")) return rows;
  const file = h("input", { type: "file", accept: ".pdf,.png,.jpg,.jpeg,.eml,application/pdf,image/png,image/jpeg,message/rfc822", class: "pics-sr", tabindex: "-1", "aria-hidden": "true" });
  const send = async files => { for (const f of files) await onGrant(ctx, `${id}/proofs`, { name: f.name, data: await readFile(f) }); };
  const choose = btn(T.proof_file, null, () => file.click(), "primary", `pfile:${id}`);
  file.addEventListener("change", () => { const f = [...file.files]; file.value = ""; if (f.length) act(ctx, () => send(f))({ currentTarget: choose }); });
  const drop = h("div", { class: "pics-drop pics-small" }, choose, file, h("span", { class: "tiny muted" }, T.proof_file_hint));
  drop.addEventListener("dragover", e => { e.preventDefault(); e.stopPropagation(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", e => { e.preventDefault(); e.stopPropagation(); drop.classList.remove("over"); ctx.root.classList.remove("dropping"); const f = [...e.dataTransfer.files]; if (f.length) act(ctx, () => send(f))({ currentTarget: choose }); });
  const text = typed(ctx, key("text"), h("textarea", { rows: 6, maxlength: "40000" })), sender = typed(ctx, key("sender"), h("input", { type: "email", autocomplete: "off" })), date = typed(ctx, key("date"), h("input", { type: "date", max: new Date().toISOString().slice(0, 10) }));
  const paste = fold(ctx, `paste:${id}`, T.proof_paste, [labelled(T.proof_text, text), h("div", { class: "grid g2" }, labelled(T.proof_sender, sender), labelled(T.proof_date, date)),
    btn(T.proof_add, null, act(ctx, async () => {
      const gone = [[text, T.proof_text], [sender, T.proof_sender], [date, T.proof_date]].filter(([x]) => !x.value.trim());
      if (gone.length) { toast(fill(ctx.W.missing, { what: gone.map(([, x]) => x).join(", ") }), "warn"); gone[0][0].focus(); return; }
      await ctx.post(`rights/${id}/proofs`, { text: text.value, sender: sender.value.trim(), date: date.value }).then(r => toast(r.said, "success"));
      forget(ctx, `proof:${id}:`);
      ctx.S.open.set(`paste:${id}`, false);
      await ctx.reload();
    }), "primary", `padd:${id}`)], { cls: "small" });
  return [h("p", { class: "small dim" }, T.proofs_text), rows, drop, paste];
}

function confirmPart(ctx, d, g, can, part) {
  const T = ctx.W.rights, warn = list(g.warnings).length ? h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("b", null, T.warnings), h("ul", null, g.warnings.map(x => h("li", null, theirs(x)))))) : null;
  if (list(g.lacks).length) return can("confirm") || can("edit") ? part(T.confirm_title, h("p", { class: "small" }, T.lacks), h("ul", { class: "small pics-lacks" }, g.lacks.map(x => h("li", null, theirs(x))))) : null;
  if (!can("confirm")) return warn;
  const key = `yes:${g.id}:${g.sha}`, S = ctx.S, others = list(d.others), also = o => `also:${g.id}:${g.sha}:${o.id}`;
  const go = btn(T.confirm, null, act(ctx, async () => {
    await onGrant(ctx, `${g.id}/confirm`, { sha: g.sha, also: others.filter(o => S.open.get(also(o))).map(o => o.id) });
    S.open.delete(key);
  }), "primary", `confirm:${g.id}`);
  go.disabled = !S.open.get(key);
  return part(T.confirm_title, warn, h("p", { class: "small dim" }, T.confirm_text),
    checkbox(theirs(g.statement), S.open.get(key), x => { S.open.set(key, x); go.disabled = !x; }, { fk: `yes:${g.id}`, cls: "pics-statement" }),
    others.length ? fold(ctx, `also:${g.id}`, d.words.also, h("div", { class: "pics-others" }, others.map(o => checkbox(theirs(o.name), S.open.get(also(o)), x => S.open.set(also(o), x), { fk: `also:${g.id}:${o.id}`, value: o.id }))), { cls: "small" }) : null, go);
}

function withdraw(ctx, d, g) {
  const T = ctx.W.rights, ends = radios("pics-after", Object.entries((d.words || {}).after_end || {}), (g.fields || {}).after_end || "take_down");
  return askText(ctx, { title: T.withdraw_title, text: T.withdraw_text, body: h("fieldset", null, h("legend", null, T.withdraw_after), ends.el), label: T.withdraw_label, ok: T.withdraw, danger: true,
    go: text => onGrant(ctx, `${g.id}/withdraw`, { why: text, after_end: ends.get() }) });
}

async function addPermission(ctx) {
  const T = ctx.W.rights, F = Object.fromEntries(list(ctx.v.form).flatMap(g => g.fields.map(f => [f.key, f])));
  const S = ctx.S.typed, text = (k, type = "text") => typed(ctx, `new:${k}`, h("input", { type, autocomplete: "off", spellcheck: "false", maxlength: String(F[k].max || 300) }));
  const site = text("sites"), org = text("grantor_org"), name = text("grantor_name"), mail = text("grantor_contact");
  const how = radios("pics-how", [["ask", T.add_ask, T.add_ask_hint], ["have", T.add_have, T.add_have_hint]], S.get("new:how") || "ask", x => S.set("new:how", x));
  const r = await dialog(ctx, { title: T.add_title, ok: T.add_go, enter: true, away: () => forget(ctx, "new:"),
    body: [labelled(F.sites.label, site, F.sites.hint), h("div", { class: "grid g2" }, labelled(F.grantor_org.label, org), labelled(F.grantor_name.label, name)), labelled(F.grantor_contact.label, mail), how.el],
    go: async say => {
      if (!site.value.trim()) { say(fill(ctx.W.missing, { what: F.sites.label })); site.focus(); return undefined; }
      const fields = { sites: site.value.trim(), grantor_org: org.value.trim(), grantor_name: name.value.trim(), grantor_contact: mail.value.trim() };
      return how.get() === "ask" ? ctx.post("pictures/ask", { fields }) : ctx.post("rights", { fields });
    } });
  if (!r) return;
  forget(ctx, "new:");
  toast(r.said, "success");
  ctx.S.open.set(`grant:${r.grant.id}`, true);
  await ctx.go("permissions");
  const x = ctx.root.querySelector(`.pics-grant[data-id="${Number(r.grant.id)}"]`);
  if (x) into(x);
}

async function editPermission(ctx, g) {
  const T = ctx.W.rights, d = ctx.rights(), was = g.fields || {}, get = new Map(), pre = `form:${g.id}:`, S = ctx.S.typed;
  const keep = (k, v) => S.set(pre + k, v), had = (k, v) => S.has(pre + k) ? S.get(pre + k) : v;
  const words = v => Array.isArray(v) ? v.join(", ") : v === "any" ? "" : String(v ?? "");
  const box = { text: 1, list: 1, long: 1, day: 1 };
  const field = f => {
    const v = was[f.key], id = `pics-f-${f.key}`, hint = f.hint ? h("div", { class: "hint" }, f.hint) : null;
    if (f.type === "yes") {
      let on = had(f.key, !!v);
      get.set(f.key, () => on ? 1 : 0);
      return h("div", { class: "field", "data-field": f.key }, checkbox(f.label, on, x => { on = x; keep(f.key, x); }), hint);
    }
    if (f.type === "choice") {
      const s = h("select", { id }, v ? null : h("option", { value: "" }, T.choose), f.options.map(o => h("option", { value: o.key }, o.label)));
      s.value = had(f.key, v || "");
      s.addEventListener("change", () => keep(f.key, s.value));
      get.set(f.key, () => s.value);
      return h("div", { class: "field", "data-field": f.key }, h("label", { for: id }, f.label), s, hint);
    }
    if (f.type === "venues" || f.type === "names") {
      const named = f.type === "venues" ? list(d.venues) : [], keys = named.map(x => x.key), old = list(had(f.key, v) === "any" ? [] : had(f.key, v));
      let any = had(f.key, v) === "any";
      const on = new Set(old.filter(x => keys.includes(x)));
      const rest = h("input", { type: "text", id, value: old.filter(x => !keys.includes(x)).join(", "), autocomplete: "off" });
      const read = () => any ? "any" : [...on, ...rest.value.split(",").map(x => x.trim()).filter(Boolean)];
      const some = h("div", { class: "pics-some", hidden: any || null }, named.map(x => checkbox(x.name, on.has(x.key), y => { if (y) on.add(x.key); else on.delete(x.key); keep(f.key, read()); })),
        h("label", { class: "small", for: id }, named.length ? T.other_names : T.names), rest, h("div", { class: "hint" }, T.names_hint));
      rest.addEventListener("input", () => keep(f.key, read()));
      get.set(f.key, read);
      return h("fieldset", { class: "field", "data-field": f.key }, h("legend", null, f.label), checkbox(T.every, any, x => { any = x; some.hidden = x; keep(f.key, read()); }), some, hint);
    }
    const el = f.type === "long" ? h("textarea", { id, rows: 3, maxlength: String(f.max || 1000) }) : h("input", { id, type: f.type === "day" ? "date" : "text", maxlength: f.type === "text" ? String(f.max || 300) : null, autocomplete: "off" });
    el.value = had(f.key, words(v));
    el.addEventListener("input", () => keep(f.key, el.value));
    get.set(f.key, () => f.type === "list" ? el.value.split(/[\s,;]+/).filter(Boolean) : el.value.trim());
    return h("div", { class: "field", "data-field": f.key }, h("label", { for: id }, f.label), el, hint);
  };
  const norm = (f, v) => JSON.stringify(f.type === "yes" ? (v ? 1 : 0) : box[f.type] && f.type !== "list" ? String(v ?? "") : v === "any" ? v : Array.isArray(v) ? [...v].sort() : v ?? "");
  const groups = list(ctx.v.form);
  const r = await dialog(ctx, { title: T.edit, text: T.edit_hint, wide: true, ok: ctx.W.save, away: () => forget(ctx, pre),
    body: h("div", { class: "pics-form" }, groups.map(x => h("fieldset", { class: "pics-group" }, h("legend", null, x.title), x.fields.map(field)))),
    go: async () => {
      const fields = {};
      for (const f of groups.flatMap(x => x.fields)) { const v = get.get(f.key)(); if (norm(f, v) !== norm(f, was[f.key])) fields[f.key] = v; }
      if (!Object.keys(fields).length) return { said: ctx.W.nothing, grant: g };
      return ctx.post(`rights/${g.id}`, { fields }, "PUT");
    } });
  if (!r) return;
  forget(ctx, pre);
  toast(r.said, "success");
  await ctx.reload();
}

function setup(ctx) {
  const T = ctx.W.setup, W = ctx.W;
  const el = h("section", { class: "pics-setup", "aria-label": W.parts.setup });
  let spend = null, access = { rows: [] };
  const load = async () => {
    const got = await Promise.all([ctx.v.guest ? null : ctx.get("images/spend"), ctx.get("access"), listings(ctx, { n: 1 })]);
    return () => { [spend, access, ctx.lists] = got; };
  };
  const go = (part, words) => btn(words, null, act(ctx, () => ctx.go(part)), "", `to:${part}`);
  const extra = { rights: () => [go("permissions", T.to_rights), go("pictures", T.to_pictures)], limit: () => settings(ctx, T.settings), key: () => ctx.v.key ? null : settings(ctx, T.settings),
    make: () => missing(ctx) && ctx.v.may ? btn(makeWords(ctx), W.make.tip, () => makeDialog(ctx), "primary", "make") : null };
  const step = x => h("li", { class: "pics-step", "data-key": x.key, "data-state": x.state }, h("span", { class: `badge ${{ done: "s-green", todo: "s-amber", look: "s-amber" }[x.state] || "s-grey"}` }, x.state_label),
    h("div", null, h("div", null, x.title), x.text ? h("div", { class: "tiny muted" }, x.text) : null, h("div", { class: "row" }, list(x.links).map(l => link(l.label, l.url, "small")), (extra[x.key] || (() => null))())));
  const read = x => x.source ? h("p", { class: "tiny muted" }, link(x.read_on ? fill(T.venue_source, { day: day(x.read_on) }) : T.venue_link, x.source)) : null;
  const venue = x => {
    const rules = (list((ctx.lists || {}).venues).find(y => y.key === x.venue) || {}).rules, names = { ...T.venue_states, ...((access.words || {}).states || {}) };
    return h("li", { class: "pics-venue", "data-venue": x.venue, "data-state": x.state }, h("div", { class: "pics-vh" }, h("b", { class: "grow" }, x.name || x.venue), h("span", { class: `badge ${{ ready: "s-green", missing: "s-amber" }[x.state] || "s-grey"}` }, names[x.state] || x.state)),
      x.words ? h("p", { class: "small" }, x.words) : null,
      list(x.steps).length ? fold(ctx, `venue:${x.venue}`, T.venue_steps, [h("ol", { class: "small" }, x.steps.map(y => h("li", null, y))), read(x)], { cls: "small", open: x.state === "missing" && x.venue === sells() }) : read(x),
      list(rules).length ? fold(ctx, `rules:${x.venue}`, fill(T.venue_rules, { venue: x.name }), h("ul", { class: "small" }, rules.map(y => h("li", null, y.words, y.source ? [" ", link(y.read_on ? fill(T.venue_source, { day: day(y.read_on) }) : T.venue_link, y.source, "tiny")] : null))), { cls: "small" }) : null,
      h("div", { class: "row" }, x.button && ctx.v.may ? btn(x.button, null, act(ctx, async () => { const r = await ctx.post(`access/${encodeURIComponent(x.venue)}`); toast(r.said, "success"); await ctx.reload(); }), x.venue === sells() ? "primary" : "", `access:${x.venue}`) : null,
        x.href && ctx.v.member ? link(String(x.href).startsWith("#/") ? T.venue_task : T.venue_link, x.href, "small") : null));
  };
  const shop = x => {
    const key = `shop:${x.venue}:${x.territory}`, say = [[true, T.shop_yes], [false, T.shop_no]];
    return h("li", { class: "pics-shop", "data-venue": x.venue }, h("p", { class: "small" }, theirs(x.question)),
      ctx.v.may ? h("div", { class: "pics-chips", role: "group", "aria-label": x.question }, say.map(([only, words]) => h("button", { class: "chip" + (x.only === only ? " on" : ""), type: "button",
        "aria-pressed": String(x.only === only), "data-fk": `${key}:${only}`, onclick: act(ctx, async () => {
          if (x.only === only) return;
          toast((await ctx.post("listings/shop", { venue: x.venue, territory: x.territory, only })).said, "success");
          await ctx.reload();
        }) }, words))) : x.only === null ? null : h("p", { class: "small dim" }, x.only ? T.shop_yes : T.shop_no),
      x.only === null ? h("p", { class: "tiny gold" }, T.shop_open) : null);
  };
  const sells = () => (ctx.lists || {}).venue || (((ctx.lists || {}).engine || {}).plan || {}).venue || "";
  const draw = () => {
    const E = (ctx.lists || {}).engine, s = spend, shops = list((ctx.lists || {}).shops);
    put(el, consentBanner(ctx),
      h("div", { class: "card" }, h("h3", null, T.title), h("p", { class: "small dim" }, T.text), h("ol", { class: "pics-steps" }, list(ctx.v.steps).map(step))),
      s ? h("div", { class: "card pics-spend" }, meterBar({ label: T.spend, frac: s.cap ? s.spent / s.cap : 1, right: `${price(s.spent)} / ${usd(s.cap)}`, state: s.left > 0 ? "ok" : "empty" }), h("p", { class: "small" }, s.line),
        h("p", { class: "small dim" }, s.left > 0 ? fill(T.spend_left, { pictures: int(s.pictures_left), listings: int(s.listings_left), per: int(ctx.v.per) }) : T.spend_none), settings(ctx, T.spend_change)) : null,
      list(access.rows).length ? h("div", { class: "card" }, h("h3", null, T.venues), h("p", { class: "small dim" }, T.venues_text), h("ul", { class: "pics-venues" }, [...access.rows].sort((a, z) => (z.venue === sells()) - (a.venue === sells())).map(venue))) : null,
      shops.length ? h("div", { class: "card" }, h("h3", null, T.shops), h("p", { class: "small dim" }, T.shops_text), h("ul", { class: "pics-venues" }, shops.map(shop))) : null,
      E && E.plan && E.consent && ctx.v.member ? h("div", { class: "card pics-consented" }, h("p", { class: "small" }, T.consent_where), h("a", { class: "btn sm", href: `#/b/${ctx.bid}/execute?show=selling` }, T.to_execute)) : null);
  };
  return { el, load, draw };
}

const makers = { review, pictures, permissions, setup };
