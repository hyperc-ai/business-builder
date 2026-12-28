import { h } from "./core.js";

const NS = "http://www.w3.org/2000/svg";
const HATCH = "rgba(130, 139, 156, .55)";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/unsettled.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/unsettled.css" }));
}

export function fill(template, vars = {}) {
  return String(template || "").replace(/\{(\w+)\}/g, (m, k) => (vars[k] === undefined || vars[k] === null ? m : String(vars[k])));
}

export function active(block) {
  return !!(block && block.horizon);
}

export function learnedOf(m, block) {
  return !!((block && block.learned) || (m && m.unsettled && (m.counted === true || m.learned === true)));
}

export function untilText(m, block) {
  return (m && m.until) || ((block && block.words) || {}).until_one || "";
}

function word(w, key, m) {
  return (m && m.past && w[`${key}_past`]) || w[key];
}

export function chip(m, block, { small = false } = {}) {
  if (!m || !m.unsettled) return null;
  stylesheet();
  const w = (block && block.words) || {};
  const learned = learnedOf(m, block);
  const own = typeof m.tip === "string" && m.tip ? m.tip : "";
  const until = untilText(m, block);
  const tip = own ? fill(own, { until })
    : learned
      ? fill(word(w, "chip_tip_learned", m) || w.learned || "Unsettled {until}: P34 learns it as an open outcome.", { until })
      : fill(word(w, "chip_tip", m) || "Unsettled: P34 leaves this menu out {until}.", { until });
  return h("span", { class: `unsettled-chip${small ? " small" : ""}`, "data-unsettled": "1", "data-learned": learned ? "1" : null,
    title: tip }, w.chip || "Unsettled");
}

export function banner(m, block) {
  if (!m || !m.unsettled) return null;
  stylesheet();
  const w = (block && block.words) || {};
  const learned = learnedOf(m, block);
  const until = untilText(m, block);
  const text = learned
    ? fill(word(w, "banner_learned", m) || "Unsettled {until}: P34 learns this menu as an open outcome.", { until })
    : fill(word(w, "banner", m) || "Unsettled: this menu was sent, and P34 leaves it out {until}.", { until });
  return h("div", { class: "unsettled-banner", role: "note", "data-unsettled": "1", "data-learned": learned ? "1" : null }, text);
}

export function xBands(block) {
  if (!active(block)) return [];
  stylesheet();
  const w = block.words || {};
  const band = { x0: -Number(block.horizon), x1: 0, hatch: true, color: "--ink3" };
  if (block.learned) {
    return [{ ...band, label: w.chip || "Unsettled",
      tip: w.band_learned || w.learned || "Unsettled: P34 learns these menus as open outcomes", mute: false }];
  }
  return [{ ...band, label: w.legend || "Unsettled", tip: w.band || "", mute: true }];
}

export function binBand(block, marks) {
  const M = (Array.isArray(marks) ? marks : []).filter(m => m && Number.isFinite(m.i));
  const B = xBands(block);
  if (!M.length || !B.length) return [];
  const first = M.reduce((a, m) => (m.i < a.i ? m : a), M[0]);
  return [{ ...B[0], x0: first.partial ? first.i : first.i - 0.5, x1: Math.max(...M.map(m => m.i)) + 0.5 }];
}

export function hatchClass(m) {
  if (!m || !m.unsettled) return "";
  stylesheet();
  return "unsettled-hatch";
}

export function hatchKey(cls = "") {
  stylesheet();
  return h("i", { class: `unsettled-hatch unsettled-key${cls ? ` ${cls}` : ""}`, "aria-hidden": "true" });
}

export function svgHatch(svgEl) {
  if (!svgEl) return;
  stylesheet();
  if (svgEl.querySelector("#unsettled-hatch")) return;
  const defs = document.createElementNS(NS, "defs");
  const pat = document.createElementNS(NS, "pattern");
  pat.setAttribute("id", "unsettled-hatch");
  pat.setAttribute("patternUnits", "userSpaceOnUse");
  pat.setAttribute("width", "6");
  pat.setAttribute("height", "6");
  pat.setAttribute("patternTransform", "rotate(45)");
  const line = document.createElementNS(NS, "rect");
  line.setAttribute("width", "2");
  line.setAttribute("height", "6");
  line.setAttribute("class", "unsettled-hatch-line");
  line.setAttribute("fill", HATCH);
  pat.appendChild(line);
  defs.appendChild(pat);
  svgEl.insertBefore(defs, svgEl.firstChild);
}

export function hatchFill() {
  if (typeof document === "undefined") return "none";
  stylesheet();
  let s = document.querySelector("svg.unsettled-hatch-defs");
  if (!s) {
    s = document.createElementNS(NS, "svg");
    for (const [k, v] of [["width", "0"], ["height", "0"], ["aria-hidden", "true"], ["focusable", "false"], ["class", "unsettled-hatch-defs"]]) {
      s.setAttribute(k, v);
    }
    s.style.position = "absolute";
    document.body.appendChild(s);
  }
  svgHatch(s);
  return "url(#unsettled-hatch)";
}
