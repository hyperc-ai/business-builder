import { api, h, toast, busy, applyTip } from "./core.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/robotmodels.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/robotmodels.css" }));
}

function put(el, ...kids) {
  el.replaceChildren(...kids.filter(k => k !== null && k !== undefined && k !== false));
}

function selectOf(spec, onchange, aria) {
  const s = h("select", { class: "rm-select", "aria-label": aria || spec.label || null, onchange });
  for (const o of spec.options || []) {
    s.appendChild(h("option", { value: o.value, selected: o.value === spec.value || null, disabled: o.disabled || null,
      title: o.why || null }, o.label));
  }
  return s;
}

function fieldOf(spec, sel) {
  if (spec.tip) applyTip(sel, spec.tip);
  const extra = h("div", { class: "hint rm-long" });
  const sync = () => {
    const o = (spec.options || []).find(x => x.value === sel.value);
    extra.textContent = o ? [o.detail, o.long_call].filter(Boolean).join("\n") : "";
    extra.hidden = !extra.textContent;
  };
  sel.addEventListener("change", sync);
  sync();
  return h("div", { class: "field rm-field" }, h("label", { tip: spec.tip || null }, spec.label), sel,
    spec.hint ? h("div", { class: "hint" }, spec.hint) : null, extra);
}

export async function settingsFields(box, save) {
  stylesheet();
  const v = await api("robot-models");
  const main = selectOf(v.main, e => save({ exec_model: e.target.value }).then(() => redraw()));
  const effort = selectOf(v.effort, e => save({ exec_effort: e.target.value }).then(() => redraw()));
  const small = selectOf(v.small, e => save({ flash_model: e.target.value }));
  const rt = v.routine, extra = rt ? [
    fieldOf(rt.model, selectOf(rt.model, e => save({ routine_model: e.target.value }).then(() => redraw()))),
    rt.model.value ? fieldOf(rt.runs, selectOf(rt.runs, e => save({ routine_model_runs: e.target.value }))) : null] : [];
  const redraw = async () => { try { await settingsFields(box, save); } catch (e) {  } };
  put(box,
    h("div", { class: "grid g2 rm-grid" }, fieldOf(v.main, main), fieldOf(v.effort, effort), fieldOf(v.small, small), ...extra),
    h("p", { class: "tiny muted rm-source" }, v.source || ""),
    spendBlock(v.spend));
  return v;
}

function spendBlock(sp) {
  if (!sp) return null;
  const rows = sp.rows || [];
  return h("div", { class: "rm-spend" }, h("h4", null, sp.title),
    rows.length ? h("div", { class: "rm-rows" }, rows.map(r => [h("div", { class: "rm-row" },
      h("span", { class: "rm-name" }, r.label), h("span", { class: "rm-amt" }, r.amount),
      r.tokens ? h("span", { class: "rm-tok muted" }, r.tokens) : null),
      r.note ? h("p", { class: "tiny muted rm-row-note" }, r.note) : null]))
      : h("p", { class: "small muted" }, sp.empty),
    sp.note ? h("p", { class: "tiny muted" }, sp.note) : null);
}

export async function businessCard(b) {
  stylesheet();
  const card = h("div", { class: "card rm-card" });
  const draw = async () => {
    const v = await api(`businesses/${b.id}/robot-model`);
    const sel = selectOf(v, null, v.label);
    const save = h("button", { class: "btn primary", tip: v.save_tip, onclick: busy(async () => {
      if (sel.value === (v.value || "")) { toast(v.line); return; }
      const r = await api(`businesses/${b.id}`, { method: "PATCH", body: { robot_model: sel.value } });
      toast(r.said || v.line, "success");
      await draw();
    }) }, v.save_label);
    put(card, h("h3", null, v.title),
      h("p", { class: "small" }, v.line),
      v.warn ? h("div", { class: "banner warn rm-warn" }, h("div", null, v.warn)) : null,
      v.note ? h("p", { class: "small dim" }, v.note) : null,
      h("div", { class: "rm-pick" }, fieldOf(v, sel), h("div", { class: "rm-save" }, save)));
  };
  try { await draw(); } catch (e) { put(card, h("p", { class: "small muted" }, e.message)); }
  return card;
}

export async function claimField(m) {
  stylesheet();
  const v = await api(`robot-models/choices?kind=main&market=${encodeURIComponent(m.id || "")}`);
  const sel = selectOf(v, null, v.label);
  return { el: fieldOf(v, sel), value: () => sel.value };
}

export function versionChip(m) {
  const r = m && m.robot;
  return r && r.version ? h("span", { class: "badge plain rm-ver", tip: r.model || null }, r.version) : null;
}
