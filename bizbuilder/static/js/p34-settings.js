import { api, h, toast } from "./core.js";

const V3_MODES = [["auto", "Auto — V3 while P34 offers it, else V2"], ["v3", "V3 — progressive results with P34's context cache"]];
const V3_HINT = " Auto and V3 keep P34's context cache: while nothing changed, a menu's fit sends only the menu (faster, cheaper). They run V2's models: switching among V2, V3 and Auto keeps the model.";

const ownMode = v => ((v.p34_v3 === "auto" || v.p34_v3 === "v3") && (!v.p34_api_mode || v.p34_api_mode === "v2") ? v.p34_v3 : v.p34_api_mode);
const registry = m => (m === "v1" ? "v1" : "v2");

export function p34Settings(values, global, save, { inherit = false } = {}) {
  if (values.p34_v3 !== undefined) { values.p34_api_mode = ownMode(values) || null; delete values.p34_v3; }
  const box = h("div", { class: "grid g2" });
  const mode = h("select", { "aria-label": "P34 API mode", tip: "Choose the P34 API version used for new fits" });
  const model = h("select", { "aria-label": "P34 model", tip: "Choose which P34 model scores new fits" });
  const hint = h("div", { class: "hint", "aria-live": "polite" });
  const effectiveModel = () => values.p34_model || global.p34_model || "default";
  const effectiveMode = () => values.p34_api_mode || global.p34_api_mode || "auto";
  let names = ["default"], available = false, v3 = false;
  const shown = m => ((m === "auto" || m === "v3") && !v3 ? "v2" : m);
  const modeHint = h("div", { class: "hint" });
  let loading = false, saving = false, sequence = 0;

  function draw() {
    const selected = inherit ? values.p34_model || "" : effectiveModel();
    const selectedMode = inherit ? values.p34_api_mode || "" : effectiveMode();
    mode.replaceChildren(
      ...(inherit ? [h("option", { value: "", selected: !selectedMode || null }, `Use global setting (${shown(global.p34_api_mode || "auto")})`)] : []),
      ...[["v1", "V1 — one result"], ["v2", "V2 — progressive results"], ...(v3 ? V3_MODES : [])].map(([v, label]) =>
        h("option", { value: v, selected: (selectedMode && shown(selectedMode) === v) || null }, label)));
    modeHint.textContent = "V2 adds trades as analysis continues. Free-key and V1-only fits use V1. Changing versions resets the model to Default. Running fits keep their original API mode." + (v3 ? V3_HINT : "");
    model.replaceChildren(
      ...(inherit ? [h("option", { value: "", selected: !selected || null }, `Use global setting (${global.p34_model || "default"})`)] : []),
      ...names.map(name => h("option", { value: name, selected: selected === name || null }, name === "default" ? "★ Default — HyperC’s current public model" : name)),
      ...(selected && !names.includes(selected) ? [h("option", { value: selected, selected: true, disabled: true }, `${selected} — currently unavailable`)] : []));
    hint.replaceChildren(h("strong", null, "★ Default"), " follows HyperC’s current public model.",
      loading ? " Loading available models…" : available ? ` Available models for ${shown(effectiveMode()).toUpperCase()} API.` : ` Model list unavailable for ${shown(effectiveMode()).toUpperCase()} API; saved selections are kept. Try again later.`);
    model.disabled = loading || saving;
    mode.disabled = saving;
  }

  async function load() {
    const request = ++sequence;
    loading = true;
    names = ["default"];
    available = false;
    draw();
    try {
      const data = await api(`p34/settings-models?api_mode=${effectiveMode()}`);
      if (request !== sequence) return;
      names = data.models;
      available = data.available;
      v3 = !!data.v3_available;
    } catch (_) {  }
    finally {
      if (request === sequence) { loading = false; draw(); }
    }
  }

  async function update(patch, reload = false) {
    saving = true;
    draw();
    try {
      await save(patch);
      Object.assign(values, patch);
      toast("Saved", "success");
      if (reload) await load();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      saving = false;
      draw();
    }
  }
  model.addEventListener("change", () => update({ p34_model: model.value || null }));
  mode.addEventListener("change", () => {
    const value = mode.value || null;
    const changed = registry(value || global.p34_api_mode || "auto") !== registry(effectiveMode());
    return update({ p34_api_mode: value, ...(changed ? { p34_model: "default" } : {}) }, true);
  });

  box.append(h("div", { class: "field" }, h("label", null, "P34 API mode"), mode, modeHint));
  box.append(h("div", { class: "field" }, h("label", null, "P34 model"), model, hint));
  load();
  return box;
}
