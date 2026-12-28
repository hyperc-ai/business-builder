import { api, h, toast, busy, statSpark, when, ago, int, svg, PAGE, stale } from "./core.js";
import { openRun } from "./console.js";
import { svgHatch } from "./unsettled.js";

const DAYS = new Map();
const daysQuery = bid => DAYS.has(bid) ? `?days=${DAYS.get(bid)}` : "";

export async function renderDatastream(box, b) {
  const nav = PAGE.nav;
  const d = await api(`businesses/${b.id}/datastream${daysQuery(b.id)}`);
  if (stale(nav)) return;
  const head = h("div", { class: "row spread" },
    h("div", { class: "grow" }, h("h3", { style: { margin: 0 } }, h("i", { class: `wf-dot ${d.state || "off"}`, "aria-hidden": "true" }), "Data workstream ",
      h("span", { class: "wf-dslabel", title: "The current data version and what the collection does now" }, d.label)),
      d.text ? h("div", { class: "small dim", style: { marginTop: ".2rem" } }, d.text) : null));
  const card = h("div", { class: "card wf-ds" }, head);
  if (d.empty) card.appendChild(h("div", { class: "empty", style: { marginTop: ".6rem" } }, h("b", null, d.empty.label), h("div", { class: "small dim" }, d.empty.text)));
  if ((d.tiles || []).length) card.appendChild(h("div", { class: "grid wf-tiles" }, d.tiles.map(statSpark)));
  if (!d.empty || (d.growth_charts || []).length) {
    const growth = h("div", { class: "wf-growth" });
    growthView(growth, b, d);
    card.appendChild(h("div", { class: "wf-dsrow" }, growth,
      h("div", { class: "wf-dsside" },
        h("div", { class: "tiny muted wf-k" }, "Collection"), h("div", { class: "small" }, (d.cadence || {}).label || ""),
        (d.cadence || {}).next_at ? h("div", { class: "tiny muted" }, `next run ${ago(d.cadence.next_at)}`) : null,
        (d.overdue || []).length ? h("ul", { class: "tiny ds-overdue" }, d.overdue.map(o => h("li", null, h("b", null, o.name), " ", o.label))) : null,
        h("div", { class: "tiny muted wf-k", style: { marginTop: ".6rem" } }, "Fields"), h("div", { class: "small" }, (d.fields || {}).label || ""),
        (d.fields?.names || []).length ? h("div", { class: "tiny muted mono wf-fields", title: d.fields.names.join(", ") }, d.fields.names.slice(0, 12).join(", "), d.fields.names.length > 12 ? ` … +${d.fields.names.length - 12}` : "") : null)));
    if ((d.versions || []).length) card.appendChild(versionsTable(d.versions));
  }
  const acts = actions(b, d.actions || []);
  if (acts) card.appendChild(acts);
  box.appendChild(card);
}

function versionsTable(versions) {
  return h("details", { class: "wf-versions", open: versions.length <= 6 || null },
    h("summary", { tip: "Show or hide every data version: each change of the tables' columns, and the versions you or the robot marked" },
      `Data versions (${versions.length})`),
    h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, ["Version", "When", "By", "What changed", "Rows", "Fields", "Against the one before"].map(x => h("th", { class: ["Rows", "Fields"].includes(x) ? "num" : "" }, x)))),
      h("tbody", null, versions.map(v => h("tr", { class: v.current ? "wf-cur" : "" },
        h("td", null, h("b", null, v.label || `v${v.version}`), v.current ? h("span", { class: "badge s-green", style: { marginLeft: ".35rem" }, title: "The tables as they are now" }, "current") : null),
        h("td", { class: "small", title: when(v.created_at) }, ago(v.created_at)),
        h("td", { class: "small" }, v.by_label || v.created_by),
        h("td", { class: "small" }, v.reason, v.note ? h("div", { class: "dim" }, v.note) : null, v.parent_label ? h("div", { class: "tiny muted" }, v.parent_label) : null),
        h("td", { class: "num" }, int(v.rows_total)), h("td", { class: "num" }, int(v.fields)),
        h("td", { class: "small" }, v.diff_label || "")))))));
}

function actions(b, list) {
  const out = [];
  for (const a of list) {
    if (a.op === "request") {
      const ta = h("textarea", { rows: 2, "data-draft": "data-request", placeholder: "e.g. “add a 7-day demand feature from the sales tape”, “collect two more years of history”", "aria-label": a.label });
      const go = h("button", { class: "btn sm primary", disabled: a.refusal ? true : null, tip: a.refusal || a.tip, onclick: busy(async () => {
        if (!ta.value.trim()) { toast("Write what the robot should add first.", "error"); return; }
        const r = await api(`businesses/${b.id}/data/request`, { body: { text: ta.value } });
        ta.value = ""; ta._typed = false;
        toast("Robot instructed — watch it in the thinking console.", "success");
        if (r && r.run_id) openRun(r.run_id);
      }) }, a.label);
      out.push(h("div", { class: "wf-act" }, h("div", { class: "tiny muted wf-k" }, a.label), ta, h("div", { class: "row", style: { marginTop: ".4rem" } }, go,
        a.refusal ? h("span", { class: "tiny muted" }, a.refusal) : null)));
    } else if (a.op === "mark") {
      const note = h("input", { type: "text", "data-draft": "data-version-note", placeholder: "Why this version matters — e.g. “before the price-feature experiment”", "aria-label": "Note for the new version", maxlength: 2000 });
      const go = h("button", { class: "btn sm", disabled: a.refusal ? true : null, tip: a.refusal || a.tip, onclick: busy(async () => {
        if (!note.value.trim()) { toast("Write a note for the version first.", "error"); return; }
        const r = await api(`businesses/${b.id}/data/versions`, { body: { note: note.value } });
        note.value = ""; note._typed = false;
        const v = (r.data_version && r.data_version.label) || `v${r.version}`;
        toast({ created: `Data version ${v} recorded.`, updated: `Your note is on data version ${v}.` }[r.stored] || `Data version ${v} already has this note.`, "success");
      }) }, a.label);
      out.push(h("div", { class: "wf-act" }, h("div", { class: "tiny muted wf-k" }, a.label), h("div", { class: "row" }, h("div", { class: "grow" }, note), go),
        a.refusal ? h("div", { class: "tiny muted", style: { marginTop: ".3rem" } }, a.refusal) : null));
    }
  }
  return out.length ? h("div", { class: "grid g2 wf-acts" }, out) : null;
}

function growthView(el, b, d) {
  const gd = d.growth_days || {};
  const pick = days => busy(async () => {
    DAYS.set(b.id, days);
    const nd = await api(`businesses/${b.id}/datastream${daysQuery(b.id)}`);
    if (el.isConnected) growthView(el, b, nd);
  });
  const choices = (gd.choices || []).map(c => h("button", { class: "chip" + (c.days === gd.value ? " on" : ""), "aria-pressed": c.days === gd.value ? "true" : "false",
    tip: gd.tip, onclick: pick(c.days) }, c.label));
  const charts = d.growth_charts || [];
  el.replaceChildren(
    h("div", { class: "row spread" }, h("div", { class: "tiny muted wf-k" }, "Growth"), choices.length ? h("div", { class: "row ds-days", role: "group", "aria-label": gd.label || null }, choices) : null),
    ...(charts.length ? charts.map(chartView) : [h("p", { class: "small dim" }, d.growth_empty || "")]));
}

function chartView(c) {
  const head = h("div", { class: "row spread ds-chead" }, h("span", { class: "small", tip: c.tip || null }, h("b", null, c.title)),
    c.last_label ? h("span", { class: "tiny muted" }, c.last_label) : null);
  const pts = (c.points || []).filter(p => isFinite(p[0]) && p[1] !== null && isFinite(+p[1]));
  if (c.empty || pts.length < 2) return h("div", { class: "ds-chart", "data-chart": c.id }, head, h("p", { class: "small dim" }, c.empty || ""));
  const W = 600, H = 84, pad = 6;
  const t0 = pts[0][0], t1 = pts[pts.length - 1][0], lo = +c.lo, hi = +c.hi;
  const x = t => pad + (W - 2 * pad) * (t - t0) / Math.max(1, t1 - t0);
  const y = v => hi === lo ? H / 2 : H - pad - (H - 2 * pad) * (v - lo) / (hi - lo);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(+p[1]).toFixed(1)}`).join(" ");
  const s = svg("svg", { class: "wf-spark ds-line", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": c.aria || c.title });
  svg("path", { class: "area", d: `${d} L${x(t1).toFixed(1)},${H} L${x(t0).toFixed(1)},${H} Z` }, s);
  for (const m of c.marks || []) {
    if (m.ts < t0 || m.ts > t1) continue;
    const mk = svg("line", { class: "mk", x1: x(m.ts), x2: x(m.ts), y1: 0, y2: H, "vector-effect": "non-scaling-stroke" }, s);
    svg("title", {}, mk).textContent = m.label;
  }
  const band = (c.band && c.band.points || []).filter(p => p[0] >= t0 && p[0] <= t1 && isFinite(+p[1]) && isFinite(+p[2]));
  if (band.length > 1) {
    svgHatch(s);
    const lower = band.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(+p[1]).toFixed(1)}`).join(" ");
    const upper = band.slice().reverse().map(p => `L${x(p[0]).toFixed(1)},${y(+p[2]).toFixed(1)}`).join(" ");
    const area = svg("path", { class: "unsettled-band", "data-unsettled": "1", d: `${lower} ${upper} Z`, fill: "url(#unsettled-hatch)", stroke: "none" }, s);
    svg("title", {}, area).textContent = c.band.tip || c.band.legend || "";
    svg("path", { class: "ln", d: lower, fill: "none", stroke: "currentColor", "stroke-dasharray": "4 3", opacity: ".55", "vector-effect": "non-scaling-stroke" }, s);
  }
  svg("path", { class: "ln h", d, "vector-effect": "non-scaling-stroke" }, s);
  return h("div", { class: "ds-chart", "data-chart": c.id }, head,
    h("div", { class: "ds-plot" }, h("div", { class: "ds-y tiny muted", "aria-hidden": "true" }, h("span", null, c.hi_label), h("span", null, c.lo === c.hi ? "" : c.lo_label)), s),
    h("div", { class: "row spread tiny muted ds-x" }, h("span", null, when(t0).slice(0, 16)), h("span", null, "now")),
    band.length > 1 ? h("div", { class: "tiny muted ds-band", "data-unsettled": "1", title: c.band.tip || null },
      h("span", { class: "unsettled-hatch", style: { display: "inline-block", width: "1.6em", height: ".8em", verticalAlign: "middle", marginRight: ".35em" } }),
      c.band.legend || "", " · ", h("span", { style: { borderBottom: "1px dashed currentColor" } }, c.band.label || "")) : null,
    (c.marks || []).length ? h("ul", { class: "tiny ds-marks" }, c.marks.map(m => h("li", null, h("span", { class: "muted" }, when(m.ts).slice(5, 16) + " "), m.label))) : null);
}
