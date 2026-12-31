import { ago, api, busy, copyButton, h, modal, onLeave, safeUrl, setText, toast } from "./core.js";
import { actBtn, errText, said } from "./taskact.js";
import { put, readFile } from "./identity.js";

if (typeof document !== "undefined" && !document.querySelector('link[href$="css/register.css"]')) {
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/register.css" }));
}

const ENDED = ["done", "failed", "stopped"];
export const isOpen = r => !!r && !ENDED.includes(r.state);
export const isAsk = t => t.category === "register_ask" || t.category === "register_need";
export const hasForm = t => isAsk(t) && !!t.registration && !!(t.registration.agree || t.registration.questions);

export const plain = s => String(s ?? "").replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, "");
const address = s => String(s ?? "").replace(/[\p{C}\p{Z}]/gu, "\ufffd");
const words = e => { const t = errText(e); return /^\s*</.test(t) ? String((e && e.status) || "") : t; };
const route = p => String(p || "").replace(/^\/?(api\/)?/, "");

const linkTo = u => safeUrl(u, { hash: true });
const hostOf = u => { try { return new URL(u).host; } catch { return ""; } };
function link(l) {
  const url = linkTo(l.url || l.href), name = plain(l.title || l.label || l.url || l.href);
  if (!url) return h("span", null, name);
  if (url.startsWith("#")) return h("a", { href: url }, name);
  const bare = [url, String(l.url || l.href), hostOf(url)].includes(name);
  return h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, name, bare ? "" : ` (${hostOf(url)})`, " ↗");
}

const KEEP = new Map();
const SHOWN = new Map();
const FOLDED = new Set();
const SHOW_MS = 60000;
let leaving = false;
function untilLeave() {
  if (leaving) return;
  leaving = true;
  onLeave(() => { leaving = false; KEEP.clear(); SHOWN.clear(); });
}
const keep = (k, v) => { untilLeave(); KEEP.set(k, v); };
const mark = (t, form) => `reg:${t.id}:${(t.registration || {}).id ?? ""}:${form}:`;
const forget = prefix => { for (const k of [...KEEP.keys()]) if (k.startsWith(prefix)) KEEP.delete(k); };

function refocus(el, tid) {
  const a = document.activeElement, was = a && a.dataset ? a.dataset.rgk : "";
  if (!was || !was.startsWith(`${tid}:`)) return;
  requestAnimationFrame(() => {
    if (!el.isConnected || (document.activeElement && document.activeElement !== document.body)) return;
    const to = [...el.querySelectorAll("[data-rgk]")].find(x => x.dataset.rgk === was);
    if (to) to.focus({ preventScroll: true });
  });
}

async function post(path, body, { refresh, sent, bad }) {
  const free = () => { const a = document.activeElement; if (a && a.closest && a.closest(".rg")) a.blur(); };
  try {
    const r = await api(route(path), { body });
    sent();
    free();
    said(r);
    refresh();
  } catch (e) {
    if (e && e.name === "AbortError") return;
    const d = e && e.body && e.body.detail, at = d && typeof d === "object" && d.fields;
    if (e && e.status === 409) { free(); toast(words(e), "error", 8000); refresh(); } else bad(words(e), at || {});
  }
}

const READ_MS = 600;
const SEEN = new Map();
function settle(btns, tid, stamp) {
  if ((SEEN.get(tid) || {}).stamp !== stamp) { SEEN.delete(tid); SEEN.set(tid, { stamp, at: Date.now() }); if (SEEN.size > 200) SEEN.delete(SEEN.keys().next().value); }
  const left = SEEN.get(tid).at + READ_MS - Date.now();
  if (left <= 0) return;
  for (const b of btns) b.disabled = true;
  setTimeout(() => { for (const b of btns) if (!b.classList.contains("pending")) b.disabled = false; }, left);
}

function errorLine() {
  const el = h("p", { class: "rg-err small", role: "alert", hidden: true });
  return { el, say: t => { setText(el, t || ""); el.hidden = !t; } };
}

function empty(box) { box.value = ""; box._typed = false; }

function button(a, after, tid) {
  if (!a || (a.href && !linkTo(a.href))) return null;
  const el = actBtn(a.path ? { ...a, path: route(a.path) } : a, after);
  if (el.tagName === "A" && /^https?:/i.test(a.href)) { el.target = "_blank"; el.rel = "noopener noreferrer"; }
  el.dataset.rgk = `${tid}:act:${a.op || a.label}`;
  return el;
}

function codeBox(t, c, refresh) {
  const id = `rg-code-${t.id}`, err = errorLine(), ok = c.ok || "✓";
  if (!c.ready) {
    return h("div", { class: "rg-part rg-code" }, h("p", { class: "rg-lab" }, plain(c.label)), c.hint ? h("p", { class: "small dim" }, plain(c.hint)) : null, err.el,
      h("div", { class: "row" }, h("button", { class: "btn sm primary", type: "button", "data-op": "ready_for_code", "data-rgk": `${t.id}:ready`,
        onclick: busy(() => post(c.path, {}, { refresh, sent: () => {}, bad: err.say })) }, ok)));
  }
  const box = h("input", { type: "text", id, class: "rg-codein", "data-draft": `${mark(t, "code")}${c.label}`, "data-private": "", maxlength: "40", required: true,
    autocomplete: "one-time-code", inputmode: c.by === "text" ? "numeric" : "text", autocapitalize: "off", spellcheck: "false", "aria-describedby": c.hint ? `${id}-hint` : null });
  const send = busy(async () => {
    err.say("");
    if (!box.value.trim()) empty(box);
    if (!box.reportValidity()) return;
    await post(c.path, { code: box.value.trim() }, { refresh, sent: () => empty(box), bad: x => { err.say(x); box.select(); } });
  });
  const go = h("button", { class: "btn primary", type: "button", "data-op": "code", "data-rgk": `${t.id}:code`, onclick: send }, ok);
  box.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); go.click(); } });
  return h("div", { class: "rg-part rg-code" }, h("label", { class: "rg-lab", for: id }, plain(c.label)),
    h("div", { class: "rg-coderow" }, box, go), c.hint ? h("p", { class: "small dim", id: `${id}-hint` }, plain(c.hint)) : null, err.el);
}

const optionsOf = xs => (xs || []).map(o => Array.isArray(o) ? { value: o[0], label: o[1] } : o && typeof o === "object" ? o : { value: o, label: o });
function choice({ key, id, options, value, required, describe, rgk }) {
  const opts = optionsOf(options);
  if (opts.length > 5) {
    const el = h("select", { id, "data-draft": key, required, "aria-describedby": describe, "data-rgk": rgk }, h("option", { value: "" }), opts.map(o => h("option", { value: String(o.value) }, plain(o.label))));
    el.value = value ?? "";
    return { el, box: el, get: () => el.value };
  }
  const at = KEEP.has(key) ? KEEP.get(key) : String(value ?? "");
  const boxes = opts.map((o, i) => h("input", { type: "radio", name: key, value: String(o.value), checked: at !== "" && String(o.value) === at || null, required,
    "data-rgk": `${rgk}:${i}`, onchange: e => keep(key, e.target.value) }));
  return { el: h("div", { class: "rg-radios" }, opts.map((o, i) => h("label", { class: "vault-check" }, boxes[i], h("span", null, plain(o.label))))),
    box: boxes[0], group: true, get: () => (boxes.find(b => b.checked) || {}).value || "", clear: () => boxes.forEach(b => { b.checked = false; }) };
}

function questionsForm(t, q, W, refresh) {
  const pre = mark(t, "q"), err = errorLine();
  const items = (q.items || []).map(x => {
    const id = `rg-q-${t.id}-${x.n}`, key = `${pre}${x.n}:${x.text}`, rgk = `${t.id}:q:${x.n}`, required = x.required || null;
    const has = Array.isArray(x.options) && x.options.length;
    const f = has ? choice({ key, id, options: x.options, value: x.answer, required, rgk })
      : (el => ({ el, box: el, get: () => el.value.trim(), clear: () => empty(el) }))(h("textarea", { id, rows: 2, maxlength: "1000", "data-draft": key, "data-private": "", required, value: x.answer || "" }));
    const name = [plain(x.text), x.required ? h("span", { class: "rg-must", "aria-hidden": "true" }, " *") : W.optional ? h("span", { class: "muted" }, ` (${W.optional})`) : null];
    const el = f.group ? h("fieldset", { class: "rg-q" }, h("legend", { class: "rg-lab" }, name), f.el) : h("div", { class: "rg-q" }, h("label", { class: "rg-lab", for: id }, name), f.el);
    return { x, f, el };
  });
  const send = busy(async () => {
    err.say("");
    for (const { x, f } of items) if (x.required && !f.get()) { if (!f.group) empty(f.box); f.box.reportValidity(); return; }
    await post(q.path, { stamp: q.stamp, answers: Object.fromEntries(items.map(({ x, f }) => [x.n, f.get()]).filter(([, v]) => v)) }, { refresh, bad: err.say,
      sent: () => { for (const { f } of items) if (f.clear) f.clear(); else empty(f.box); forget(pre); } });
  });
  return h("div", { class: "rg-part rg-questions" }, q.warn ? h("p", { class: "rg-notice small", role: "note" }, plain(q.warn)) : null,
    q.intro ? h("p", { class: "small" }, plain(q.intro)) : null, items.map(i => i.el), err.el,
    h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", "data-op": "answers", "data-rgk": `${t.id}:q:ok`, onclick: send }, q.ok || "✓")));
}

function agreeForm(t, a, W, refresh) {
  const pre = mark(t, "agree"), err = errorLine();
  const items = (a.items || []).map(x => {
    const id = `rg-a-${t.id}-${x.key}`, key = pre + x.key, rgk = `${t.id}:a:${x.key}`, about = `${id}-say`;
    const say = h("div", { class: "hint", id: about, "data-private": "" });
    const tell = bad => { put(say, bad ? h("span", { class: "neg" }, bad) : plain(x.hint)); if (box) { if (bad) box.setAttribute("aria-invalid", "true"); else box.removeAttribute("aria-invalid"); } };
    const top = kids => h("div", { class: "rg-lab" }, kids);
    let box = null, el = null, get = () => "", clear = () => {}, file = null;
    if (x.have) {
      tell("");
      return { x, el: h("div", { class: "rg-item rg-have" }, top([h("b", null, plain(x.label)), h("span", { class: "pos" }, ` ✓ ${x.have === true ? W.saved || "" : plain(x.have)}`)]), say) };
    }
    const attrs = { id, required: x.required || null, "aria-describedby": about, "data-rgk": rgk, "data-private": "" };
    if (x.kind === "doc") {
      box = h("input", { ...attrs, type: "file", accept: a.accept || ".pdf,.jpg,.jpeg,.png", onchange: () => {
        box._typed = false;
        if (box.files[0]) keep(key, box.files[0]); else KEEP.delete(key);
        tell("");
      } });
      if (KEEP.has(key)) try { const d = new DataTransfer(); d.items.add(KEEP.get(key)); box.files = d.files; } catch { KEEP.delete(key); }
      file = () => box.files[0] || null;
      clear = () => { empty(box); KEEP.delete(key); };
      el = box;
    } else if (x.kind === "choice") {
      const c = choice({ key, id, options: x.options, required: x.required || null, describe: about, rgk });
      box = c.box; el = c.el; get = c.get; clear = () => { if (c.clear) c.clear(); else empty(box); };
    } else {
      const secret = x.kind !== "date" && x.secret !== false;
      box = h("input", { ...attrs, type: x.kind === "date" ? "date" : "text", "data-draft": key, maxlength: String(x.max || 200), autocomplete: "off", spellcheck: "false", autocapitalize: "off", class: secret ? "rg-dots" : null });
      box.addEventListener("input", () => { if (box.hasAttribute("aria-invalid")) tell(""); });
      get = () => box.value.trim(); clear = () => empty(box); el = box;
      if (secret && W.show) {
        const eye = h("button", { class: "btn sm ghost", type: "button", "aria-pressed": "false", "aria-label": `${W.show}: ${plain(x.label)}`, "data-tip": W.show, onclick: () => {
          const on = !box.classList.toggle("rg-dots");
          setText(eye, on ? W.hide || W.show : W.show);
          eye.setAttribute("aria-pressed", String(on));
        } }, W.show);
        el = h("div", { class: "rg-secret" }, box, eye);
      }
    }
    tell("");
    const name = [plain(x.label), x.required ? h("span", { class: "rg-must", "aria-hidden": "true" }, " *") : W.optional ? h("span", { class: "muted" }, ` (${W.optional})`) : null];
    const list = el.classList.contains("rg-radios");
    return { x, box, get, clear, file, tell, el: list ? h("fieldset", { class: "rg-item" }, h("legend", { class: "rg-lab" }, name), el, say)
      : h("div", { class: "rg-item" }, h("label", { class: "rg-lab", for: id }, name), el, say) };
  });
  const asked = items.filter(i => i.box);
  const send = async (path, more) => {
    err.say("");
    for (const i of asked) i.tell("");
    for (const i of asked) {
      if (i.x.required && !(i.file ? i.file() : i.get())) { i.box.reportValidity(); return; }
      if (i.file && i.file() && a.file_max && i.file().size > a.file_max) { i.tell(W.too_big || "✗"); i.box.focus(); return; }
    }
    const values = {}, files = [];
    for (const i of asked) {
      const f = i.file && i.file();
      if (f) files.push({ kind: i.x.key, name: f.name, data: await readFile(f) });
      else if (!i.file && i.get()) values[i.x.key] = i.get();
    }
    await post(path, { ...more, stamp: a.stamp, values, files }, { refresh,
      sent: () => { for (const i of asked) i.clear(); forget(pre); },
      bad: (x, at) => {
        let first = null;
        for (const i of asked) if (at[i.x.key]) { i.tell(plain(at[i.x.key])); first = first || i.box; }
        if (!first) err.say(/^413$/.test(x) ? W.too_big || x : x);
        if (first) first.focus();
      } });
  };
  const ok = h("button", { class: "btn primary", type: "button", "data-op": "agree", "data-rgk": `${t.id}:a:ok`, onclick: busy(() => send(a.path, {})) }, a.ok || "✓");
  const others = (a.other || []).map(o => o.form && o.path ? h("button", { class: "btn sm" + (o.quiet ? " ghost" : ""), type: "button", tip: o.tip, "data-op": o.op, "data-rgk": `${t.id}:a:${o.op}`,
    onclick: busy(() => send(o.path, o.body || {})) }, o.label) : button(o, refresh, t.id));
  settle([ok, ...others.filter((x, i) => x && a.other[i].form)], t.id, JSON.stringify([(t.registration || {}).id, a.stamp, a.items, a.ok]));
  return h("div", { class: "rg-part rg-agree" }, a.intro ? h("p", null, plain(a.intro)) : null, a.note ? h("p", { class: "small dim" }, plain(a.note)) : null,
    a.warn ? h("p", { class: "rg-notice small", role: "note" }, a.warn) : null,
    a.stored ? h("p", { class: "small dim", "data-part": "stored" }, `${plain(a.stored.text)} `, link(a.stored), ".") : null,
    h("div", { class: "rg-items" }, items.map(i => i.el)), err.el,
    h("div", { class: "row topts" }, ok, others));
}

function valuesBox(t, r, W, refresh) {
  const v = r.values;
  const copier = (name, text) => { const b = copyButton(W.copy, null, text, { cls: "btn sm ghost", done: W.copied || "✓" }); b.setAttribute("aria-label", `${W.copy}: ${name}`); b.dataset.tip = W.copy; return b; };
  const row = (x, i) => {
    const name = plain(x.label), key = `${t.id}:v:${r.id}:${i}`;
    if (!x.reveal) {
      return h("div", { class: "rg-val" }, h("span", { class: "rg-k" }, name), h("span", { class: "rg-v", "data-private": "" }, plain(x.value)),
        W.copy ? copier(name, () => String(x.value ?? "")) : null);
    }
    const cell = h("span", { class: "rg-v rg-mono", "data-private": "" });
    const copy = W.copy ? copier(name, () => (SHOWN.get(key) || {}).text || "") : null;
    const draw = () => {
      const s = SHOWN.get(key), on = !!s && s.until > Date.now();
      if (s && !on) SHOWN.delete(key);
      setText(cell, on ? s.text : "••••••••");
      setText(eye, (on ? W.hide : W.show) || "•");
      eye.setAttribute("aria-pressed", String(on));
      if (copy) copy.hidden = !on;
      clearTimeout(cell._t);
      if (on) cell._t = setTimeout(draw, s.until - Date.now() + 50);
    };
    const eye = h("button", { class: "btn sm ghost", type: "button", "data-tip": W.show || "•", "data-op": "reveal", "data-rgk": key, onclick: busy(async () => {
      if (SHOWN.has(key)) { SHOWN.delete(key); draw(); return; }
      let got;
      try { got = await api(`registrations/${encodeURIComponent(r.id)}/reveal`, { body: { key: x.key } }); } catch (e) { toast(words(e), "error", 8000); if (e && e.status === 409) refresh(); return; }
      if (!got || !got.value) return;
      untilLeave();
      SHOWN.set(key, { text: String(got.value), until: Date.now() + SHOW_MS });
      setTimeout(() => { const s = SHOWN.get(key); if (s && s.until <= Date.now()) SHOWN.delete(key); }, SHOW_MS + 100);
      draw();
    }) }, W.show || "•");
    eye.setAttribute("aria-label", `${W.show || ""}: ${name}`);
    draw();
    return h("div", { class: "rg-val" }, h("span", { class: "rg-k" }, name), cell, eye, copy);
  };
  return h("div", { class: "rg-part rg-values" }, v.intro ? h("p", { class: "small" }, plain(v.intro)) : null, (v.items || []).map(row));
}

const lettersBox = (t, letters) => h("div", { class: "rg-letters" }, letters.map((l, i) => {
  const key = `${t.id}:${l.id ?? i}`;
  const d = h("details", { class: "rg-letter", "data-part": key, open: FOLDED.has(key) || null }, h("summary", null, h("span", { class: "rg-lstate" }, plain(l.state)), " · ", h("b", null, plain(l.to)),
    l.subject ? ` · ${plain(l.subject)}` : "", l.at ? h("span", { class: "muted" }, ` · ${ago(l.at)}`) : null), h("div", { class: "rg-text small" }, plain(l.text)));
  d.addEventListener("toggle", () => { FOLDED[d.open ? "add" : "delete"](key); });
  return d;
}));

const TONES = ["run", "wait", "you", "ok", "bad"];
const tone = r => TONES.includes(r.tone) ? r.tone : "wait";
export const dot = r => h("span", { class: `rg-dot rg-${tone(r)}`, role: "img", "aria-label": plain(r.line), title: plain(r.line) });

export function regBox(t, refresh) {
  const r = t.registration, W = r.words || {};
  const acts = (r.actions || []).map(a => button(a, refresh, t.id)).filter(Boolean);
  const vals = r.values ? valuesBox(t, r, W, refresh) : null, first = !!vals && !!r.values.first;
  const el = h("div", { class: `rg rg-${tone(r)}`, "data-reg": r.id === undefined ? null : String(r.id) },
    r.line ? h("p", { class: "rg-line" }, h("span", { class: `rg-dot rg-${tone(r)}`, "aria-hidden": "true" }), h("span", null, plain(r.line))) : null,
    (r.notes || []).map(n => h("p", { class: "rg-note small" }, plain(n.text), (n.links || []).map((l, i) => [i ? " · " : " ", link(l)]))),
    first ? vals : null,
    r.code ? codeBox(t, r.code, refresh) : null,
    r.questions ? questionsForm(t, r.questions, W, refresh) : null,
    r.agree ? agreeForm(t, r.agree, W, refresh) : null,
    acts.length ? h("div", { class: "row topts rg-acts" }, acts) : null,
    first ? null : vals,
    (r.letters || []).length ? lettersBox(t, r.letters) : null);
  refocus(el, t.id);
  return el;
}

export function offerBtn(t, refresh) {
  const o = t.offer;
  return h("button", { class: "btn sm rg-offer" + (o.main ? " primary" : " ghost"), type: "button", tip: o.tip, "data-op": "register", onclick: busy(async () => {
    try { await consentDialog(o.path, { refresh, tid: t.id }); } catch (e) {
      if (e && e.name === "AbortError") return;
      toast(words(e), "error", 8000);
      if (e && e.status === 409) refresh();
    }
  }) }, o.label);
}

export async function consentDialog(path, { refresh, tid } = {}) {
  const url = route(path), root = h("div", { class: "rg-dlg" });
  let D = await api(url), picked = {}, seq = 0, over = false, waits = false, typed = null, tickAt = null;
  const open = new Set(), ticks = new Map();
  let since = performance.now(), wake = 0;
  const title = h("h2", { tabindex: "-1", id: `rg-title-${tid}`, autofocus: true });

  const itemsOf = d => (d.uses && d.uses.items) || [];
  const isOn = it => ticks.has(it.key) ? ticks.get(it.key) : it.group !== "sensitive" && !!it.on;
  const whose = d => JSON.stringify([(d.where || {}).url || "", ((d.uses || {}).profile || {}).value || ""]);
  const take = d => {
    if (whose(d) !== whose(D)) for (const it of [...itemsOf(D), ...itemsOf(d)]) if (it.group === "sensitive") ticks.delete(it.key);
    if (((d.where || {}).url || "") !== ((D.where || {}).url || "")) typed = null;
    if (d.sha !== D.sha) since = performance.now();
    D = d;
  };
  const change = async patch => {
    const before = picked, mine = ++seq;
    picked = { ...picked, ...patch };
    const q = new URLSearchParams(Object.entries(picked).filter(([k, v]) => k !== "captchas" && v !== undefined && v !== null).map(([k, v]) => [k, v === true ? "1" : String(v)]));
    waits = true;
    draw();
    let bad = "";
    try { const d = await api(q.toString() ? `${url}?${q}` : url); if (mine === seq) take(d); } catch (e) { bad = words(e) || "✗"; if (mine === seq) picked = before; }
    if (mine !== seq || over) return;
    waits = false;
    draw(bad);
  };
  const chosen = () => {
    const U = D.uses || {}, P = D.place || {}, v = (k, x) => picked[k] !== undefined ? picked[k] : (x || {}).value;
    return { url: (D.where || {}).url || "", profile: (U.profile || {}).value, mailbox: (U.mailbox || {}).value, phone: (U.phone || {}).value, place: P.value,
      captchas: P.captchas ? v("captchas", P.captchas) : undefined, second: !!picked.second };
  };
  const send = async () => {
    const need = root.querySelector("input.rg-tick");
    if (need && !need.checked) { need.reportValidity(); return; }
    try {
      const r = await api(url, { body: { sha: D.sha, choices: chosen(), agreed: { items: itemsOf(D).filter(isOn).map(i => i.key), ticks: need ? ["address"] : [] } } });
      close();
      said(r);
      refresh();
    } catch (e) {
      const d = e && e.body && e.body.detail;
      if (e && e.status === 409 && d && d.dialog) { take(d.dialog); if (!over) draw(words(e)); return; }
      if (e && e.status === 409) { close(); toast(words(e), "error", 8000); refresh(); return; }
      if (!over) draw(words(e) || "✗");
    }
  };

  const linkBtn = (x, cls = "btn sm") => {
    const to = linkTo(x.href);
    return to && x.label ? h("a", { class: cls, href: to, onclick: () => { if (to.startsWith("#")) close(); }, ...(to.startsWith("#") ? {} : { target: "_blank", rel: "noopener noreferrer" }) }, x.label) : null;
  };
  const line = (key, label, folded, body) => {
    const on = open.has(key), W = ((D.where || {}).change || {}).label || "";
    return h("section", { class: "rg-sec", "data-sec": key, "aria-labelledby": `rg-h-${key}` },
      h("div", { class: "rg-head" }, h("h3", { id: `rg-h-${key}` }, label),
        h("button", { class: "btn sm ghost rg-chg", type: "button", "data-k": `chg:${key}`, "aria-expanded": String(on), "aria-label": `${W}: ${label}`, "data-tip": label,
          onclick: () => { open[on ? "delete" : "add"](key); draw(); } }, W, h("span", { "aria-hidden": "true" }, on ? " ▴" : " ▾"))),
      folded, on ? h("div", { class: "rg-more" }, body()) : null);
  };
  const whereLine = w => {
    const box = () => {
      const inp = h("input", { type: "text", inputmode: "url", id: "rg-url", maxlength: "2000", autocomplete: "off", autocapitalize: "off", spellcheck: "false", "data-k": "url",
        value: typed ?? w.url ?? "", oninput: () => { typed = inp.value; }, onkeydown: e => { if (e.key === "Enter") { e.preventDefault(); go.click(); } } });
      const go = h("button", { class: "btn sm", type: "button", "data-k": "url:ok", onclick: () => { if (inp.value.trim()) change({ url: inp.value.trim() }); else inp.focus(); } }, (w.change || {}).ok || (w.change || {}).label || "✓");
      return [h("label", { for: "rg-url" }, (w.change || {}).hint || w.label), h("div", { class: "rg-coderow" }, inp, go)];
    };
    if (!w.url && !w.domain) open.add("where");
    return line("where", w.label, [
      w.domain ? h("p", { class: "rg-domain", dir: "ltr" }, address(w.domain)) : null,
      w.ascii && w.ascii !== w.domain ? h("p", { class: "rg-domain rg-ascii", dir: "ltr" }, address(w.ascii)) : null,
      w.url ? h("p", { class: "rg-url", dir: "ltr" }, address(w.url)) : null,
      w.by ? h("p", { class: "small dim" }, plain(w.by)) : null,
      w.form_note ? h("p", { class: "rg-notice small", role: "note" }, plain(w.form_note)) : null,
      w.note && w.note.text ? h("div", { class: "rg-notice small", role: "note" }, w.note.text, w.note.source ? h("div", { class: "tiny dim" }, linkTo(w.note.source) ? link({ url: w.note.source, title: w.note.source }) : plain(w.note.source)) : null) : null,
      w.warn ? h("div", { class: "rg-notice rg-warn", role: "note" }, h("p", null, plain(w.warn)), w.tick ? h("label", { class: "vault-check" },
        h("input", { type: "checkbox", class: "rg-tick", required: true, "data-k": "tick", checked: tickAt === w.url || null, onchange: e => { tickAt = e.target.checked ? w.url : null; } }), h("span", null, plain(w.tick))) : null) : null,
    ], box);
  };
  const select = (key, f) => {
    if (!f || !(f.options || []).length) return null;
    const el = h("select", { id: `rg-${key}`, "data-k": key, "aria-describedby": `rg-${key}-tip`, onchange: () => change({ [key]: el.value }) }, f.options.map(o => h("option", { value: o.value ?? "" }, plain(o.label))));
    el.value = (waits ? picked[key] : null) ?? f.value ?? "";
    const at = f.options.find(o => String(o.value ?? "") === el.value) || {};
    return h("div", { class: "field" }, h("label", { for: `rg-${key}` }, f.label), el, h("div", { class: "hint", id: `rg-${key}-tip` }, plain(at.tip)));
  };
  const item = it => h("label", { class: "vault-check rg-use" }, h("input", { type: "checkbox", "data-k": `item:${it.key}`, "data-item": it.key, checked: isOn(it) || null, "aria-describedby": it.tip ? `rg-i-${it.key}` : null,
    onchange: e => { ticks.set(it.key, e.target.checked); draw(); } }), h("span", null, h("b", null, it.label), it.tip ? h("span", { class: "rg-tip", id: `rg-i-${it.key}` }, it.tip) : null));
  const usesLine = u => {
    const all = itemsOf(D), on = all.filter(isOn), secret = all.filter(i => i.group === "sensitive");
    const must = !open.has("uses") && u.profile && u.profile.must;
    return line("uses", u.label, [u.summary ? h("p", null, plain(u.summary)) : null, u.lacks ? h("p", { class: "small dim" }, plain(u.lacks)) : null, must ? select("profile", u.profile) : null,
      on.length && !open.has("uses") ? h("ul", { class: "rg-chips" }, on.map(i => h("li", { class: i.group === "sensitive" ? "rg-chip rg-secretchip" : "rg-chip", "data-on": i.key }, i.label))) : null], () => [
      select("profile", u.profile), select("mailbox", u.mailbox), select("phone", u.phone),
      all.filter(i => i.group !== "sensitive").map(item),
      secret.length ? h("div", { class: "rg-sens", role: "group", "aria-labelledby": "rg-sens-intro" }, h("p", { class: "small", id: "rg-sens-intro" }, u.intro_sensitive || ""), secret.map(item)) : null]);
  };
  const radios = (key, name, options, value, on) => h("fieldset", { class: "rg-place" }, name ? h("legend", null, name) : null, (options || []).map((o, i) => h("div", { class: "rg-opt" },
    h("label", { class: "vault-check" }, h("input", { type: "radio", name: `rg-${key}`, value: String(o.value), "data-k": `${key}:${i}`, checked: String(o.value) === String(value) || null, onchange: () => on(o.value) }),
      h("span", null, h("b", null, o.label), o.tip ? h("span", { class: "rg-tip" }, o.tip) : null, o.ready === false && o.why ? h("span", { class: "rg-tip gold" }, plain(o.why)) : null)),
    o.ready === false && o.href ? linkBtn({ href: o.href, label: o.button }) : null)));
  const placeLine = p => {
    const C = p.captchas, at = C ? picked.captchas ?? C.value : null, told = C && picked.captchas !== undefined ? optionsOf(C.options).find(o => o.value === at) : null;
    return line("place", p.label, [p.summary ? h("p", null, plain(p.summary)) : null, p.about && !open.has("place") ? h("p", { class: "small dim" }, plain(p.about)) : null, told ? h("p", { class: "small dim" }, `${C.label} ${told.label}`) : null], () => [
      radios("place", "", p.options, (waits ? picked.place : null) ?? p.value, v => change({ place: v })),
      C ? radios("captchas", C.label, optionsOf(C.options), at, v => { picked = { ...picked, captchas: v }; draw(); }) : null]);
  };
  const foot = () => {
    const b = (x, cls, k, fn, off) => h("button", { class: `btn ${cls}`, type: "button", "data-k": k, tip: x.tip, disabled: off || null, onclick: fn }, x.label);
    const mine = D.mine && D.mine.label ? D.mine : null, ok = D.ok && D.ok.label ? D.ok : null, left = since + READ_MS - performance.now(), no = !!ok && !!ok.disabled;
    clearTimeout(wake);
    if (ok && !no && !waits && left > 0) wake = setTimeout(() => { const o = root.querySelector('[data-k="ok"]'); if (o && !waits) o.disabled = false; }, left);
    return h("div", { class: "mfoot rg-foot" }, h("button", { class: "btn ghost", type: "button", "data-k": "cancel", onclick: () => close() }, D.cancel),
      mine && !mine.primary ? b(mine, "", "mine", () => close()) : null,
      ok ? b(ok, mine && mine.primary ? "" : "primary", "ok", busy(send), no || waits || left > 0) : null,
      mine && mine.primary ? b(mine, "primary", "mine", () => close()) : null);
  };
  const draw = (bad = "") => {
    const a = document.activeElement, at = a && root.contains(a) && a.dataset ? a.dataset.k : "";
    setText(title, D.title);
    const told = bad ? h("div", { class: "banner error rg-told", role: "alert", tabindex: "-1" }, bad) : null, A = D.already && !picked.second ? D.already : null;
    const have = D.have && linkBtn(D.have, "rg-havelink");
    if (waits) root.setAttribute("aria-busy", "true"); else root.removeAttribute("aria-busy");
    put(root, title, told, A ? [
      h("p", null, plain(A.text)),
      h("div", { class: "mfoot rg-foot" }, h("button", { class: "btn ghost", type: "button", "data-k": "cancel", onclick: () => close() }, D.cancel),
        A.second && A.second.label ? h("button", { class: "btn", type: "button", "data-k": "second", disabled: waits || null, onclick: () => change({ second: true }) }, A.second.label) : null,
        A.use ? linkBtn(A.use, "btn primary") : null),
    ] : [
      D.sub ? h("p", { class: "dim" }, plain(D.sub)) : null,
      have ? h("p", { class: "rg-have1" }, have) : null,
      (D.blocked || []).map(x => h("div", { class: "banner warn rg-blocked", role: "note" }, h("div", { class: "grow" }, plain(x.text)), linkBtn(x))),
      D.where ? whereLine(D.where) : null, D.uses ? usesLine(D.uses) : null, D.place ? placeLine(D.place) : null,
      (D.fixed || []).length ? h("ul", { class: "rg-fixed small dim" }, D.fixed.map(x => h("li", null, x))) : null,
      foot(),
    ]);
    if (told) { title.scrollIntoView({ block: "center" }); told.focus({ preventScroll: true }); return; }
    if (!root.isConnected) return;
    const to = at ? [...root.querySelectorAll("[data-k]")].find(x => x.dataset.k === at && !x.disabled) : null;
    if (to) to.focus({ preventScroll: true }); else if (at) title.focus({ preventScroll: true });
  };

  const unleave = onLeave(() => close());
  draw();
  const close = modal(root, { onClose: () => {
    over = true;
    unleave();
    setTimeout(() => {
      const card = document.querySelector(`details.task[data-tid="${Number(tid) || 0}"]`);
      for (const s of card ? [card.querySelector(".rg-offer"), card.querySelector(":scope > summary")] : []) {
        if (s && (!document.activeElement || document.activeElement === document.body)) s.focus({ preventScroll: true });
      }
    }, 0);
  } });
  close.box.setAttribute("aria-labelledby", title.id);
}
