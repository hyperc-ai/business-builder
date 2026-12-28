import { api, h, toast, busy, PAGE, stale, debounce, liveAgo } from "./core.js";
import * as biz from "./business.js";

const pending = new Map();
const DIGITS = /^[0-9]+$/;
let seq = 0, ctrl = null;
let repaint = null;

export async function renderFitWindow(box, b, opts = {}) {
  const nav = PAGE.nav;
  const v = await api(`businesses/${b.id}/data/fit-window`);
  if (stale(nav)) return;
  draw(box, b, v, nav, opts.outcomes, opts.saleRef);
  if (opts.focus) focusWhenShown(box, nav);
}

function focusWhenShown(box, nav) {
  let n = 0;
  const tick = () => {
    if (stale(nav)) return;
    const card = box.querySelector(".wf-fitwin");
    if (card && card.isConnected) {
      card.scrollIntoView({ block: "center" });
      const sel = card.querySelector("select");
      if (sel) sel.focus({ preventScroll: true });
      return;
    }
    if (++n < 120) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

async function runPreview(b, raw) {
  if (ctrl) ctrl.abort();
  const c = ctrl = new AbortController();
  const my = ++seq;
  let ans;
  try {
    ans = await api(`businesses/${b.id}/data/fit-window/preview?share=${encodeURIComponent(raw)}`, { signal: c.signal });
  } catch (e) {
    if (e && e.name === "AbortError") return;
    ans = { ok: false, failed: String((e && e.message) || e) };
  }
  if (my !== seq) return;
  const p = pending.get(b.id);
  if (p && p.kind === "share" && p.raw === raw) { p.preview = ans; if (repaint) repaint(); }
}
const previewSoon = debounce(runPreview, 300);

function draw(box, b, v, nav, outcomes = null, saleRef = null) {
  const opts = v.options || [], share = v.share || null;
  const chips = (share && share.available && share.chips) || [];
  const saved = opts.find(o => o.selected) || opts[0];
  const setting = v.setting || {};
  const settingShare = setting.share !== undefined && setting.menus === undefined ? setting.share : null;
  const isAll = !Object.keys(setting).length;
  let p = pending.get(b.id);
  if (p && p.kind === "option" && (!opts.some(o => o.id === p.id) || (saved && p.id === saved.id))) { pending.delete(b.id); p = null; }
  if (p && p.kind === "share" && !(share && share.available)) { pending.delete(b.id); p = null; }

  const sub = h("div", { class: "tiny muted wf-fitwin-sub", "aria-live": "polite", style: { marginTop: ".3rem" } });
  const label = h("b", { class: "wf-fitwin-label", tabindex: "-1" }, v.label);
  const go = h("button", { class: "btn sm primary", tip: v.action.tip, onclick: busy(async () => {
    const q = pending.get(b.id);
    let body = null;
    if (q && q.kind === "share" && DIGITS.test(q.raw)) body = { share: parseInt(q.raw, 10) };
    else if (q && q.kind === "option") { const o = opts.find(x => x.id === q.id); if (o) body = o.body; }
    if (!body) return;
    const r = await api(`businesses/${b.id}/data/fit-window`, { method: "PUT", body });
    pending.delete(b.id);
    toast(r.said, "success");
    if (stale(nav) || !box.isConnected) return;
    draw(box, b, r, nav, outcomes, saleRef);
    const l = box.querySelector(".wf-fitwin-label");
    if (l) l.focus({ preventScroll: true });
  }) }, v.action.label);
  let input = null;
  const want = p && p.kind === "option" ? p.id : saved && saved.id;
  const sel = h("select", { "aria-label": v.title, tip: v.select_tip, onchange: () => {
    const o = opts.find(x => x.id === sel.value);
    if (o && !o.selected) pending.set(b.id, { kind: "option", id: o.id }); else pending.delete(b.id);
    if (ctrl) ctrl.abort();
    if (input) input.value = o && o.selected && settingShare !== null ? String(settingShare) : "";
    update();
  } }, opts.map(o => h("option", { value: o.id, selected: o.id === want || null }, o.label)));

  const chipEls = [];
  let shareRow = null;
  if (share) {
    const id = `wf-fitwin-pct-${b.id}`;
    input = h("input", { type: "number", id, class: "wf-fitwin-pct", min: share.min, max: share.max, step: share.step,
      placeholder: share.placeholder, "aria-label": share.aria, tip: share.tip, disabled: !share.available || null,
      value: p && p.kind === "share" ? p.raw : (settingShare !== null ? String(settingShare) : ""),
      oninput: () => {
        const raw = String(input.value).trim();
        if (ctrl) ctrl.abort();
        if (saved) sel.value = saved.id;
        if (!raw) pending.delete(b.id);
        else { pending.set(b.id, { kind: "share", raw, preview: undefined, chip: false }); previewSoon(b, raw); }
        update();
      } });
    for (const c of chips) {
      const el = h("button", { type: "button", class: "chip", "aria-pressed": "false", tip: c.sub || c.line, onclick: () => {
        input.value = String(c.value);
        if (ctrl) ctrl.abort();
        if (saved) sel.value = saved.id;
        pending.set(b.id, { kind: "share", raw: String(c.value), preview: undefined, chip: true });
        update();
      } }, c.label);
      el._chip = c;
      chipEls.push(el);
    }
    shareRow = h("div", { class: "wf-fitwin-share" }, h("label", { for: id }, share.label), input,
      h("span", { class: "small dim" }, share.unit), chipEls,
      share.available ? null : h("p", { class: "tiny muted wf-fitwin-whynot" }, share.why_not));
  }

  const lines = (...xs) => xs.filter(x => x && x[0]).map(([text, cls]) => h("div", { class: cls || null }, text));
  const paint = kids => sub.replaceChildren(...kids);
  const press = on => { for (const el of chipEls) { const x = on(el._chip); el.classList.toggle("on", x); el.setAttribute("aria-pressed", x ? "true" : "false"); } };
  function update() {
    const q = pending.get(b.id);
    let can = false;
    if (q && q.kind === "share") {
      const chip = chips.find(c => String(c.value) === q.raw);
      const val = DIGITS.test(q.raw) ? parseInt(q.raw, 10) : null;
      const same = val !== null && (val === settingShare || (val === 100 && isAll));
      if (q.chip && chip) paint(lines([chip.line], [chip.sub], [chip.floor]));
      else if (q.preview === undefined) paint([]);
      else {
        const a = q.preview;
        if (a.ok) paint(lines([a.label], [a.sub], [a.floor], [a.warning, "neg"]));
        else if (a.errors) paint(lines([a.errors.join("; "), "neg"]));
        else if (a.failed) paint(lines([a.failed, "neg"]));
        else paint(lines([a.wait]));
      }
      can = val !== null && !same && !(q.preview && q.preview.errors);
      press(c => String(c.value) === q.raw);
    } else {
      const o = opts.find(x => x.id === sel.value);
      paint(o ? lines([o.sub], [o.floor]) : []);
      can = !!(q && o && !o.selected);
      press(c => !q && !!c.selected);
    }
    go.disabled = !can;
  }
  repaint = () => { if (sub.isConnected) update(); };
  update();
  if (p && p.kind === "share" && p.preview === undefined && !(p.chip && chips.some(c => String(c.value) === p.raw))) previewSoon(b, p.raw);

  const sb = v.set_by, lr = v.last_request;
  box.replaceChildren(h("div", { class: "card wf-fitwin", style: { marginTop: "14px" } },
    h("h3", { style: { margin: 0 } }, v.title),
    h("div", { class: "small", style: { marginTop: ".2rem" } }, label, biz.lateChip?.(v.split, v.unsettled)),
    h("p", { class: "small dim", style: { margin: ".4rem 0" } }, v.text),
    v.warning ? h("div", { class: "banner warn wf-fitwin-warn", style: { margin: ".4rem 0" } }, v.warning) : null,
    h("div", { class: "row" }, sel, go), shareRow, sub,
    v.whole ? h("p", { class: "tiny muted wf-fitwin-whole" }, v.whole) : null,
    sb ? h("p", { class: "tiny muted wf-fitwin-setby" }, sb.label, sb.at ? [" · ", liveAgo(sb.at, { fine: false })] : null) : null,
    lr ? h("p", { class: "tiny muted wf-fitwin-last" }, lr.label, biz.lateChip?.(lr.unsettled, v.unsettled), lr.at ? [" · ", liveAgo(lr.at, { fine: false })] : null) : null,
    v.explore ? h("p", { class: "small wf-fitwin-explore" }, h("a", { href: v.explore.href, tip: v.explore.tip }, v.explore.label, " →")) : null,
    outcomes, saleRef));
}

export async function fitDataLink(slot, b, opts = {}) {
  const nav = PAGE.nav;
  let v;
  try { v = await api(`businesses/${b.id}/data/fit-window`); } catch { return; }
  if (stale(nav) || !v || !v.link) return;
  const l = v.link, x = opts.explore ? l.explore : null;
  slot.replaceChildren(h("p", { class: "small dim wf-fitdata-link" }, l.text, biz.lateChip?.(l.unsettled, v.unsettled), " — ",
    h("a", { href: `#/b/${b.id}/data?card=fit-data`, tip: l.tip }, l.action),
    x ? [" · ", h("a", { class: "wf-fitdata-explore", href: x.href || `#/b/${b.id}/history_menus`, tip: x.tip }, x.label)] : null));
}
