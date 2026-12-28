import { h, isNum, int, num, safeUrl } from "./core.js";

const qty = v => isNum(v) ? (Number.isInteger(v) ? int(v) : num(v)) : "";

export function lineChip(line, W, onclick) {
  if (!line) return null;
  if (!line.items_label) return line.note ? h("span", { class: "tiny muted li-note", title: line.note }, "—") : null;
  const attrs = { class: "badge li-chip", title: (W && W.items_tip) || null };
  if (onclick) return h("button", { ...attrs, type: "button", onclick }, line.items_label);
  return h("span", attrs, line.items_label);
}

export function lineItemsTable(line, W, money, unit) {
  if (!line) return null;
  if (!line.items || !line.items.length) return h("p", { class: "small muted" }, line.note || W.items_none);
  const C = W.item_cols, T = W.item_tips || {};
  const hasPrice = line.items.some(i => isNum(i.unit_price)), hasDist = line.items.some(i => isNum(i.distance));
  const cols = ["rank", "venue", "item", "title", "units", "cost", ...(hasPrice ? ["price"] : []), ...(hasDist ? ["distance"] : [])];
  const num_ = new Set(["rank", "units", "cost", "price", "distance"]);
  return h("div", null,
    h("div", { class: "tablewrap li-wrap" }, h("table", { class: "t li-items" },
      h("thead", null, h("tr", null, cols.map(k => h("th", { class: num_.has(k) ? "num" : null, title: T[k] || null }, C[k])))),
      h("tbody", null, line.items.map(i => {
        const url = safeUrl(i.url);
        return h("tr", null,
          h("td", { class: "num" }, qty(i.rank)), h("td", { class: "small" }, i.venue || ""),
          h("td", { class: "small mono" }, i.venue_item_id || ""),
          h("td", { class: "small" }, i.title || "", url ? [" ", h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, W.link)] : null),
          h("td", { class: "num" }, qty(i.units)), h("td", { class: "num" }, money(i.unit_cost, unit) || ""),
          hasPrice ? h("td", { class: "num" }, money(i.unit_price, unit) || "") : null,
          hasDist ? h("td", { class: "num" }, isNum(i.distance) ? num(i.distance) : "") : null);
      })))),
    line.more ? h("p", { class: "small muted" }, line.more) : null);
}

export function lineSalesTable(sales, W, money, unit) {
  if (!sales) return null;
  if (!sales.rows || !sales.rows.length) return h("p", { class: "small muted" }, W.sales_none);
  const C = W.sale_cols;
  const has = k => sales.rows.some(r => r[k] !== null && r[k] !== undefined && r[k] !== "");
  const cols = ["sale", "menu", "T", "units", "price", "venue", "item", "source"].filter(k =>
    ({ sale: has("sale_id"), menu: has("menu"), T: has("T"), units: true, price: has("price"), venue: has("venue"), item: has("item"), source: has("source") })[k]);
  const cell = (k, r) => ({ sale: r.sale_id, menu: r.menu, T: qty(r.T), units: qty(r.qty), price: money(r.price, unit) || "",
    venue: r.venue, item: r.item, source: r.source })[k];
  const num_ = new Set(["T", "units", "price"]);
  return h("div", null,
    h("div", { class: "tablewrap li-wrap" }, h("table", { class: "t li-sales" },
      h("thead", null, h("tr", null, cols.map(k => h("th", { class: num_.has(k) ? "num" : null }, C[k])))),
      h("tbody", null, sales.rows.map(r => h("tr", null, cols.map(k =>
        h("td", { class: num_.has(k) ? "num" : (k === "sale" || k === "item" ? "small mono" : "small") }, cell(k, r)))))))),
    sales.note ? h("p", { class: "small muted" }, sales.note) : null);
}
