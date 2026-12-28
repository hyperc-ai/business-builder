import { api, h, syncPhase } from "./core.js";
import { G } from "./app.js";

export const BLINK_MS = 1600;
const EVERY_MS = 600000;
const FOCUS_MS = 60000;
let askedAt = 0, asking = false, redraw = () => {};

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/ideas.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/ideas.css" }));
}

const BULB = '<svg viewBox="0 0 24 24" width="14" height="14"><path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.6 10.8c.6.5 1 1.2 1.1 2V16h5v-.2c.1-.8.5-1.5 1.1-2A6 6 0 0 0 12 3z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';

export function initIdeas({ redrawSidebar } = {}) {
  stylesheet();
  if (redrawSidebar) redraw = redrawSidebar;
  G.ideas = { view: null, box: ideasBox };
  loadIdeas();
  setInterval(() => { if (!document.hidden) loadIdeas(); }, EVERY_MS);
  const again = () => { if (!document.hidden && Date.now() - askedAt > FOCUS_MS) loadIdeas(); };
  window.addEventListener("focus", again);
  document.addEventListener("visibilitychange", again);
}

export async function loadIdeas() {
  if (asking) return;
  asking = true;
  askedAt = Date.now();
  try { G.ideas.view = await api("ideas"); }
  catch {  }
  finally { asking = false; }
  redraw();
}

export function ideasShown() {
  const v = G.ideas && G.ideas.view;
  return !!(v && v.on && ((v.ideas || []).length || v.searching));
}

function opened(i) {
  if (!i.fresh) return;
  i.fresh = false;
  api(`ideas/${encodeURIComponent(i.id)}/opened`, { body: {} }).catch(() => {});
  setTimeout(redraw, 0);
}

function ideaItem(i, w) {
  const a = h("a", { class: "sbidea" + (i.fresh ? " fresh" : ""), href: i.url, target: "_blank", rel: "noopener noreferrer",
    tip: i.tip || null, "data-idea": i.id, "data-fresh": i.fresh ? "1" : "0", onclick: () => opened(i) },
  h("span", { class: "sbidot", "aria-hidden": "true" }),
  h("span", { class: "nm" }, i.title),
  i.fresh ? h("span", { class: "sbnew", tip: w.new_tip || null }, w.new || "New")
    : i.when ? h("span", { class: "sbwhen" }, i.when) : null);
  return i.fresh ? syncPhase(a, BLINK_MS) : a;
}

export function ideasBox() {
  const v = G.ideas.view, w = v.words || {};
  const list = v.ideas || [];
  return h("div", { class: "sbideas", role: "group", "aria-label": w.title || "" },
    h("div", { class: "sbideash", tip: w.tip || null },
      h("span", { class: "sbbulb", "aria-hidden": "true", html: BULB }), h("span", { class: "grow" }, w.title || ""),
      v.searching && list.length ? h("span", { class: "sbseek", tip: w.searching_tip || null, "aria-label": w.searching || "" }) : null),
    list.length ? list.map(i => ideaItem(i, w))
      : h("div", { class: "sbidea wait", tip: w.searching_tip || null }, h("span", { class: "sbseek", "aria-hidden": "true" }),
        h("span", { class: "nm" }, w.searching || "")));
}
