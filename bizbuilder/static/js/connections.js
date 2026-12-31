import { api, debounce, h, onBus, onLeave, stale } from "./core.js";
import { actBtn } from "./taskact.js";
import { plain } from "./register.js";

const TONES = ["run", "wait", "you", "ok", "bad"];

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/connections.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/connections.css" }));
}

export function connectionsCard(slot, view, params, nav, redraw) {
  if (stale(nav)) return;
  stylesheet();
  const asked = params.get("connection") || "";
  let drawn = "";
  const read = async () => { const r = await api("connections"); if (!stale(nav)) draw(r.connections); };
  const soon = debounce(() => {
    if (stale(nav) || !slot.isConnected) return;
    if (slot.querySelector(".pending")) soon(); else read().catch(() => {  });
  }, 500);
  onLeave(onBus("state", ev => { if (ev.text === "connections" || ev.text === "tasks") soon(); }));

  const fact = (label, text) => text ? h("p", { class: "small cn-fact" }, h("span", { class: "muted" }, `${label}: `), plain(text)) : null;
  const row = (r, W) => h("li", { class: "cn-row" + (r.id === asked ? " cn-found" : ""), "data-connection": r.id },
    h("span", { class: `rg-dot rg-${TONES.includes(r.tone) ? r.tone : "wait"}`, "aria-hidden": "true" }),
    h("div", { class: "cn-what" },
      h("div", { class: "cn-head" }, h("b", null, plain(r.name)), h("span", { class: "dim" }, plain(r.site)),
        r.account ? h("span", { class: "small muted" }, `${W.account}: ${plain(r.account)}`) : null),
      h("p", { class: "cn-line" }, plain(r.line)),
      fact(W.may, (r.rights || []).join(", ")), fact(W.used, r.used_by),
      (r.notes || []).map(n => h("p", { class: "small dim cn-fact" }, plain(n)))),
    h("div", { class: "row cn-acts" }, (r.actions || []).map(a => actBtn(a, a.redraws ? redraw : read))));

  function draw(v) {
    const now = JSON.stringify(v);
    if (now === drawn) return;
    drawn = now;
    const at = b => `${b.closest("[data-connection]").dataset.connection} ${b.dataset.op}`;
    const a = document.activeElement, had = slot.contains(a) && a.dataset.op ? at(a) : "";
    const rows = v.rows || [];
    slot.replaceChildren(...rows.length ? [h("div", { class: "card cn-card" },
      h("h3", null, v.title), h("p", { class: "small dim" }, v.sub),
      h("ul", { class: "cn-rows" }, rows.map(r => row(r, v.words || {}))))] : []);
    const to = had && [...slot.querySelectorAll("[data-op]")].find(b => at(b) === had);
    if (to) to.focus({ preventScroll: true });
  }
  draw(view);
  const found = slot.querySelector(".cn-found");
  if (found) requestAnimationFrame(() => found.scrollIntoView({ block: "center" }));
}
