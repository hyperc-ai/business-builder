import { h } from "./core.js";

const HELD = new Set();

export function sheet(name, v) {
  if (typeof document === "undefined") return;
  const want = `css/${name}.css?v=${v}`;
  if (HELD.has(want)) return;
  const mark = new RegExp(`--${name}-css:\\s*${v}(?![\\w.])`);
  for (const s of document.styleSheets) {
    if (!(s.href || "").includes(`css/${name}.css`)) continue;
    let rules = [];
    try { rules = s.cssRules; } catch (e) { continue; }
    for (const r of rules) if (mark.test(r.cssText || "")) { HELD.add(want); return; }
  }
  if (!document.querySelector(`link[href$="${want}"]`)) {
    document.head.appendChild(h("link", { rel: "stylesheet", href: `static/${want}` }));
  }
  HELD.add(want);
}
