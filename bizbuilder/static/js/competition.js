import { api, h, toast, failed, busyButton } from "./core.js";
import { sheet } from "./sheet.js";

const CSS_V = "2";
const fill = (t, o) => String(t ?? "").replace(/\{(\w+)\}/g, (m, k) => (k in o ? String(o[k]) : m));

const PICKED = new Map();
const pct = x => (typeof x === "number" && isFinite(x) ? `${Math.round(x * 100)}%` : "—");
const frac = (a, b) => (typeof a === "number" && typeof b === "number" && b > 0 ? `${a.toLocaleString()} of ${b.toLocaleString()} (${pct(a / b)})` : "—");

export async function renderWhatIf(slot, b) {
  sheet("competition", CSS_V);
  let v;
  try { v = await api(`businesses/${b.id}/competition/whatif`); }
  catch (e) { slot.replaceChildren(); return; }
  slot.replaceChildren(whatIf(slot, b, v));
}

function whatIf(slot, b, v) {
  const W = v.words || {}, R = W.rows || {};
  const w = v.whatif;
  const head = [h("h3", null, v.title), h("p", { class: "small dim" }, v.lead)];
  if (v.wins && (v.wins.sentence || v.wins.app_sentence))
    head.push(h("p", { class: "small comp-wins" }, v.wins.sentence || v.wins.app_sentence));
  for (const d of (v.wins && v.wins.differs) || []) head.push(h("p", { class: "small warn comp-warn" }, d));
  if (!w) return h("section", { class: "card comp-whatif", "data-empty": "yes" }, ...head, h("p", { class: "small dim" }, W.none));
  const cols = w.modes || [];
  const th = h("tr", null, h("th", null, ""), ...cols.map(c => h("th", { "data-mode": c.id, class: c.current ? "current" : null },
    c.label, c.current ? h("span", { class: "tiny dim" }, ` · ${W.current}`) : null)));
  const row = (label, cell) => h("tr", null, h("th", { scope: "row", class: "small" }, label), ...cols.map(c => h("td", { class: "small" + (c.current ? " current" : "") }, cell(c))));
  const table = h("table", { class: "comp-whatif-table" }, h("thead", null, th), h("tbody", null,
    row(R.share, c => pct(c.share)),
    row(R.items, c => frac(c.items_min_lot_sold, c.items)),
    row(R.rows_sold, c => frac(c.rows_sold, c.rows)),
    row(R.rows_profitable, c => (c.rows_with_profit ? frac(c.rows_profitable, c.rows_with_profit) : "—"))));
  const marks = [];
  if (typeof w.labelled_share === "number") marks.push(h("p", { class: "small dim" }, fill(W.labelled, { share: pct(w.labelled_share) })));
  if (w.measured && typeof w.measured.share === "number")
    marks.push(h("p", { class: "small comp-measured" }, fill(W.measured, { share: pct(w.measured.share), lots: w.measured.lots ?? "—" })));
  let end = PICKED.get(b.id);
  if (end === undefined || end === v.detection_end || !(v.detection_ends || []).some(e => e.id === end)) {
    PICKED.delete(b.id);
    end = v.detection_end;
  }
  const use = h("button", { class: "btn small", type: "button", disabled: end === v.detection_end }, W.save || "Use it");
  const ends = (v.detection_ends || []).map(e => {
    const input = h("input", { type: "radio", name: `det-end-${b.id}`, value: e.id, checked: e.id === end });
    input.addEventListener("change", () => {
      end = e.id; use.disabled = end === v.detection_end;
      if (use.disabled) PICKED.delete(b.id); else PICKED.set(b.id, end);
    });
    return h("label", { class: "comp-detend" }, input, h("span", { class: "small" }, e.label));
  });
  use.addEventListener("click", () => busyButton(use, async () => {
    try {
      const r = await api(`businesses/${b.id}/competition`, { method: "PUT", body: { detection_end: end } });
      PICKED.delete(b.id);
      toast(r.said || "Saved.", "success", 6000);
      renderWhatIf(slot, b);
    } catch (e) { failed(e); }
  }));
  return h("section", { class: "card comp-whatif", "data-mode": v.mode }, ...head, ...marks, table,
    h("fieldset", { class: "comp-detends" }, h("legend", { class: "small" }, W.detection),
      h("p", { class: "tiny dim" }, W.detection_lead), ...ends, use));
}
