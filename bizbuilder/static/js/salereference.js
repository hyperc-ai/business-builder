import { api, h, toast, busy, PAGE, stale, debounce, lifecycle, onBus, editing } from "./core.js";

const PENDING = new Map();
const REFUSED = new Map();
const OPEN = new Map();
const mq = q => (typeof matchMedia === "function" ? matchMedia(q) : null);
const PHONE = mq("(max-width: 760px)");
const isPhone = () => !!(PHONE && PHONE.matches);
let again = null;
if (PHONE && PHONE.addEventListener) PHONE.addEventListener("change", () => { if (again) again(); });
const FOLLOW = ["instrument", "changes"];
const FALLBACK_ON = ["previous_valid", "fallback_source"];

export async function renderSaleReference(box, b) {
  const nav = PAGE.nav;
  if (!(b && b.instrument && b.instrument.route)) { follow(box, b, nav); return; }
  const fk = focusKey(typeof document !== "undefined" ? document.querySelector("#main .wf-saleref-slot") : null);
  let v;
  try { v = await api(`businesses/${b.id}/data/sale-reference`); }
  catch { if (!stale(nav)) box.replaceChildren(); return; }
  if (stale(nav)) return;
  draw(box, b, v, nav);
  if (fk) whenAttached(box, nav, () => refocus(box, fk));
  follow(box, b, nav);
}

function whenAttached(el, nav, fn, n = 0) {
  if (stale(nav)) return;
  if (el.isConnected) { fn(); return; }
  if (n < 300) requestAnimationFrame(() => whenAttached(el, nav, fn, n + 1));
}

async function reload(box, b, nav) {
  if (stale(nav) || !box.isConnected) return;
  let v;
  try { v = await api(`businesses/${b.id}/data/sale-reference`); }
  catch { return; }
  if (stale(nav) || !box.isConnected) return;
  const fk = focusKey(box);
  draw(box, b, v, nav);
  refocus(box, fk);
}

function follow(box, b, nav) {
  const life = lifecycle(box);
  const run = () => {
    if (!life.alive() || !box.isConnected) return;
    if (editing(box)) { soon(); return; }
    reload(box, b, nav);
  };
  const soon = debounce(run, 700);
  life.on(onBus("state", ev => { if (ev && ev.business_id === b.id && FOLLOW.includes(ev.text)) soon(); }));
}

const focusKey = root => {
  const a = document.activeElement;
  return a && root && root.contains(a) ? ((a.closest("[data-fk]") || {}).dataset || {}).fk || null : null;
};
function refocus(root, fk) {
  if (!fk || !root) return;
  const t = root.querySelector(`[data-fk="${CSS.escape(fk)}"]`);
  if (t && document.activeElement !== t && !t.disabled) t.focus({ preventScroll: true });
}

const shown = x => (x === null || x === undefined ? "" : String(x));
function same(f, raw) {
  const a = String(raw).trim(), s = shown(f.value).trim();
  if (f.kind === "number" && a !== "" && s !== "" && isFinite(+a) && isFinite(+s)) return +a === +s;
  return a === s;
}
function typed(f, raw) {
  const s = String(raw).trim();
  if (f.kind === "number") return s === "" ? null : (isFinite(+s) ? +s : s);
  return s;
}
const baseOf = v => v.base ?? v.seq ?? (v.version && typeof v.version === "object" ? v.version.seq : v.version) ?? null;
function refusal(e) {
  const d = e && e.detail;
  if (typeof d === "string" && d) return d;
  if (d && typeof d === "object") return d.detail || d.words || d.message || d.said || String(e.message || "");
  return String((e && e.message) || e || "");
}

function draw(box, b, v, nav) {
  again = () => { if (box.isConnected) { const fk = focusKey(box); draw(box, b, v, nav); refocus(box, fk); } };
  if (!v || !v.present) { box.replaceChildren(); PENDING.delete(b.id); return; }
  const was = REFUSED.get(b.id);
  if (was && was.base === null) was.base = baseOf(v);
  else if (was && (String(was.base ?? "") !== String(baseOf(v) ?? "") || (was.code === "waiting" && !v.waiting))) {
    REFUSED.delete(b.id);
  }
  const fields = (v.fields || []).filter(f => f && f.id);
  const byId = new Map(fields.map(f => [f.id, f]));
  const P = PENDING.get(b.id) || new Map();
  for (const [id, raw] of [...P]) if (!byId.has(id) || same(byId.get(id), raw)) P.delete(id);
  if (P.size) PENDING.set(b.id, P); else PENDING.delete(b.id);
  const cur = id => (P.has(id) ? P.get(id) : shown((byId.get(id) || {}).value));

  function active(f) {
    const when = Array.isArray(f.when) ? f.when : f.when && typeof f.when === "object" ? [f.when] : null;
    const deps = when ? [...new Set(when.flatMap(c => Object.keys(c || {})))].filter(k => byId.has(k))
      : (f.id === "fallback_source" && byId.has("missing_reference") ? ["missing_reference"] : []);
    if (!deps.some(k => P.has(k))) return !!f.active;
    if (when) return when.some(c => Object.entries(c || {}).every(([k, vals]) =>
      byId.has(k) ? (Array.isArray(vals) ? vals : [vals]).map(String).includes(cur(k)) : !!f.active));
    return FALLBACK_ON.includes(cur("missing_reference"));
  }
  const dirty = () => fields.some(f => P.has(f.id) && active(f));

  const id = fid => `wf-saleref-${b.id}-${fid}`;
  const rows = new Map();
  const err = h("p", { class: "small neg wf-saleref-error", role: "alert" });
  const blank = v.empty_hint ? h("p", { class: "tiny muted wf-saleref-empty" }, v.empty_hint) : null;
  const BAD = new Set();
  const go = h("button", { class: "btn sm primary", "data-fk": "save", tip: v.save_tip || null, onclick: busy(async () => {
    if (!dirty() || BAD.size || v.waiting || v.disabled) return;
    const values = {};
    for (const f of fields) if (P.has(f.id) && active(f)) values[f.id] = typed(f, P.get(f.id));
    let r;
    try {
      r = await api(`businesses/${b.id}/data/sale-reference`, { method: "PUT", body: { values, base: baseOf(v) } });
    } catch (e) {
      const d = e && e.detail && typeof e.detail === "object" ? e.detail : {};
      REFUSED.set(b.id, { words: refusal(e), base: d.code === "stale" ? null : baseOf(v), code: d.code || "" });
      if (e && e.status === 409) await reload(box, b, nav);
      if (err.isConnected) update();
      return;
    }
    PENDING.delete(b.id);
    REFUSED.delete(b.id);
    if (r && r.said) toast(r.said, "success");
    if (stale(nav) || !box.isConnected) return;
    if (r && r.view) draw(box, b, r.view, nav); else await reload(box, b, nav);
    const t = box.querySelector(".wf-saleref-fold > summary") || box.querySelector(".wf-saleref h4");
    if (t) t.focus({ preventScroll: true });
  }) }, v.save_words);

  function update() {
    for (const f of fields) { const row = rows.get(f.id); if (row) row.hidden = !active(f); }
    go.disabled = !dirty() || BAD.size > 0 || !!v.waiting || !!v.disabled;
    const bad = fields.filter(f => BAD.has(f.id) && active(f));
    const said = bad.length && v.bad_number ? bad.map(f => String(v.bad_number).replace("{label}", f.label)).join(" ")
      : (REFUSED.get(b.id) || {}).words || "";
    err.textContent = said;
    err.hidden = !said;
  }
  function changed(f, raw, bad = false) {
    if (bad) { BAD.add(f.id); P.delete(f.id); }
    else { BAD.delete(f.id); if (same(f, raw)) P.delete(f.id); else P.set(f.id, raw); }
    if (P.size) PENDING.set(b.id, P); else PENDING.delete(b.id);
    REFUSED.delete(b.id);
    update();
  }

  for (const f of fields) {
    const hid = f.help ? `${id(f.id)}-help` : null;
    const common = { id: id(f.id), "data-fk": `field-${f.id}`, "data-field": f.id, "data-draft": `saleref:${b.id}:${f.id}`,
      "aria-describedby": hid, disabled: v.disabled || null };
    let el;
    if (f.kind === "enum") {
      const opts = f.options || [];
      const val = cur(f.id);
      el = h("select", { ...common, onchange: () => changed(f, el.value) },
        opts.some(o => String(o.id) === val) ? null : h("option", { value: val, selected: true }, val || f.placeholder || ""),
        opts.map(o => h("option", { value: o.id, selected: String(o.id) === val || null }, o.label)));
    } else if (f.kind === "number") {
      el = h("input", { ...common, type: "number", class: "wf-saleref-num", min: f.min ?? null, max: f.max ?? null,
        step: f.integer ? "1" : "any", placeholder: f.placeholder || null, value: cur(f.id),
        oninput: () => changed(f, el.value, !!(el.validity && el.validity.badInput)) });
    } else {
      el = h("textarea", { ...common, rows: "2", placeholder: f.placeholder || null, value: cur(f.id),
        oninput: () => changed(f, el.value) });
    }
    rows.set(f.id, h("div", { class: "wf-saleref-field", "data-field": f.id },
      h("label", { for: id(f.id), class: "wf-saleref-label" }, f.label),
      f.help ? h("p", { class: "small dim wf-saleref-help", id: hid }, f.help) : null, el));
  }
  update();

  const rv = v.revision || null, sb = v.set || null;
  const block = h("div", { class: "wf-saleref", "data-base": shown(baseOf(v)) },
    h("h4", { style: { margin: 0 }, tabindex: "-1", "data-fk": "title" }, v.title),
    v.lead ? h("p", { class: "small dim wf-saleref-lead" }, v.lead) : null,
    v.profile_words ? h("div", { class: "tiny muted wf-saleref-profile" }, v.profile_words) : null,
    v.waiting ? h("div", { class: "banner warn small wf-saleref-wait" }, v.waiting) : null,
    v.disabled && v.why ? h("p", { class: "tiny muted wf-saleref-why" }, v.why) : null,
    h("div", { class: "wf-saleref-fields" }, [...rows.values()]), blank,
    rv && (rv.words || rv.value) ? h("p", { class: "small wf-saleref-rev" }, rv.words && rv.value && !String(rv.words).includes(String(rv.value))
      ? [rv.words, " ", h("b", { class: "mono" }, String(rv.value))] : (rv.words || String(rv.value))) : null,
    sb && sb.words ? h("p", { class: "tiny muted wf-saleref-setby" }, sb.words) : null,
    h("div", { class: "row wf-saleref-row" }, go), err);
  if (!isPhone()) { box.replaceChildren(block); return; }
  const fold = h("details", { class: "lb-fold wf-saleref-fold", "data-fold": "sale-reference",
    open: OPEN.get(b.id) || dirty() || REFUSED.has(b.id) ? true : null,
    ontoggle: () => { if (fold.open) OPEN.set(b.id, true); else OPEN.delete(b.id); } },
    h("summary", { "data-fk": "fold" }, v.fold_label || v.title), block);
  box.replaceChildren(fold);
}
