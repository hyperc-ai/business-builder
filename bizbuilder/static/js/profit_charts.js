import { h, isNum } from "./core.js";
import { plot, fmtNum, fmtCount, csvText } from "./plot.js";
import { active, xBands, untilText } from "./unsettled.js";

const finite = v => isNum(v) && Number.isFinite(v);
const NOTE = "Finite labelled option-row outcomes across all historical menus. Zero outcomes count in the percentage; missing and infinite outcomes are excluded. Outcomes include their recorded observed, calculated and speculated labels.";
const money = unit => v => finite(v) ? `${unit?.prefix || ""}${fmtNum(v, true)}${unit?.suffix || ""}` : "—";

export function profitabilityConfigs(data, tUnit = "") {
  const d = data || {}, unit = d.unit || {};
  const points = (d.points || []).filter(p => finite(p.T)).sort((a, b) => a.T - b.T);
  const cash = money(unit), percent = v => finite(v) ? `${fmtNum(v, true)}%` : "—";
  const numeric = v => finite(v) ? fmtNum(v, true) : "—";
  const unitLabel = [unit.prefix, unit.suffix?.trim()].filter(Boolean).join(" ");
  const positive = points.map(p => p.pct_profitable).filter(v => finite(v) && v > 0);
  const logFloor = positive.length ? Math.max(Number.MIN_VALUE,
    Math.min(.1, 10 ** Math.floor(Math.log10(Math.min(...positive))))) : .1;
  const scaleNote = "Positive percentages use a logarithmic scale; 0% is shown on a separate baseline.";
  const empty = d.empty || "Historical profitability will appear with the next history profile.";
  const tLabel = tUnit ? `T (${tUnit})` : "T";
  const words = (d.unsettled && d.unsettled.words) || {};
  const bands = xBands(d.unsettled);
  const late = active(d.unsettled);
  const common = {
    height: 235, x: { type: "num", label: tLabel }, empty,
    summary: d.note || NOTE,
    refs: [{ y: 0, label: "0", color: "--ink2" }],
    xBands: bands,
    csv: () => csvText([["T", "labelled", "profitable", "negative", "zero", "mean_profit", "median_profit", "pct_profitable", ...(late ? ["unsettled"] : [])],
      ...points.map(p => [p.T, p.labelled, p.profitable, p.negative, p.zero, p.mean, p.median, p.pct_profitable, ...(late ? [p.unsettled ? 1 : 0] : [])])]),
  };
  const tip = kind => c => {
    const p = points.find(p => p.T === c.x);
    if (!p) return null;
    const lines = kind === "profit" ? [["Average", cash(p.mean)], ["Median", cash(p.median)]]
      : [["Profitable", percent(p.pct_profitable)], ["Positive outcomes", fmtCount(p.profitable)]];
    lines.push(["Labelled outcomes", fmtCount(p.labelled)]);
    if (p.unsettled) lines.push([words.chip || "Unsettled", untilText(p, d.unsettled)]);
    return h("div", null, h("div", { class: "xc-th" }, h("b", null, `T ${fmtNum(p.T, true)}`)),
      h("div", { class: "xc-kv" }, lines.map(([k, v]) => [h("span", null, k), h("b", null, v)])));
  };
  return [
    { id: "profit-outcome", title: "Average and median profit per T", cfg: {
      ...common, label: "Average and median historical profit outcome per T",
      y: { label: `Profit outcome${unitLabel ? ` (${unitLabel})` : ""}`, fmt: numeric, fitLabels: true, zero: true },
      tip: tip("profit"), series: [
        { id: "mean", label: "Average profit", kind: "line", color: "--gold", data: points.map(p => [p.T, p.mean]), connect: false },
        { id: "median", label: "Median profit", kind: "line", color: "--blue", dash: [5, 3], data: points.map(p => [p.T, p.median]), connect: false },
      ],
    } },
    { id: "profitable-share", title: "% profitable per T", cfg: {
      ...common, label: "Logarithmic percentage of historical outcomes profitable per T, with a separate zero baseline",
      summary: `${d.note || NOTE} ${scaleNote}`, refs: [],
      y: { label: "Profitable outcomes (%)", fmt: percent, min: logFloor, max: 100,
        log: true, zeroBand: true, fitLabels: true },
      tip: tip("share"), series: [
        { id: "pct_profitable", label: "% profitable", kind: "line", color: "--green", data: points.map(p => [p.T, p.pct_profitable]), connect: false },
      ],
    } },
  ];
}

export function profitabilityCharts(data, { tUnit = "", addPlot = plot, link = "" } = {}) {
  if (!document.querySelector('link[href$="css/profit-charts.css"]'))
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/profit-charts.css" }));
  const handles = [], slots = [], el = h("div", { class: "profit-charts", "data-profitability": "history" });
  let drawn = false;
  for (const { id, title, cfg } of profitabilityConfigs(data, tUnit)) {
    const root = h("div", { class: "profit-chart-plot" });
    el.appendChild(h("section", { class: "card profit-chart", "data-chart": id, "aria-label": title },
      h("h4", null, title), root));
    slots.push({ root, cfg: { ...cfg, ...(link ? { link } : {}) } });
  }
  el.appendChild(h("p", { class: "tiny muted profit-chart-note" }, data?.note || NOTE,
    " Positive percentages use a logarithmic scale; 0% is shown on a separate baseline."));
  return {
    el,
    draw() { if (drawn) return; drawn = true; for (const { root, cfg } of slots) handles.push(addPlot(root, cfg)); },
    destroy() { for (const p of handles) p.destroy(); handles.length = 0; },
  };
}
