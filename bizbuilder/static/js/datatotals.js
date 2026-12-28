import { $, api, h, miniSpark, onBus, popover, closePopover, setTip } from "./core.js";
import { clickable } from "./app.js";

const S = { host: null, refit: () => {}, last: 0, timer: 0, seq: 0, sig: "", d: null, stale: false, pop: null };

export function initDataTotals({ refit } = {}) {
  S.host = $("#datatot");
  if (!S.host) return;
  if (refit) S.refit = refit;
  clickable(S.host, toggle);
  S.host.setAttribute("aria-haspopup", "dialog");
  S.host.setAttribute("aria-expanded", "false");
  onBus("state", ev => { if (["data", "datastream", "businesses", "business"].includes(ev.text)) soon(); });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && (S.stale || Date.now() - S.last > 60000)) { S.stale = false; load(); }
  });
  setInterval(() => { if (!document.hidden) load(); }, 300000);
  load();
}

function soon() {
  if (document.hidden) { S.stale = true; return; }
  if (S.timer) return;
  S.timer = setTimeout(() => { S.timer = 0; if (document.hidden) S.stale = true; else load(); },
    Math.max(0, S.last + 30000 - Date.now()));
}

async function load() {
  const seq = ++S.seq;
  S.last = Date.now();
  let d;
  try { d = await api("data/totals"); } catch { return; }
  if (seq === S.seq) draw(d);
}

function draw(d) {
  const sig = JSON.stringify({ ...d, computed_at: 0 });
  if (sig === S.sig) return;
  S.sig = sig; S.d = d;
  const was = S.host.hidden, w0 = was ? -1 : S.host.offsetWidth;
  S.host.hidden = !d.show;
  S.host.replaceChildren(
    miniSpark(d.series, { w: 56, h: 22, label: d.spark_label, cls: "dt-spark" }),
    h("div", { class: "dt-txt" },
      h("div", { class: "dt-l1" }, h("span", { class: "dt-v" }, d.value), d.plus.value ? h("span", { class: "dt-plus" }, d.plus.value) : null),
      d.rows.value ? h("div", { class: "dt-rows" }, d.rows.value) : null));
  S.host.setAttribute("aria-label", d.aria);
  setTip(S.host, d.tip);
  if (S.pop && S.pop.isConnected) {
    const top = (S.pop.querySelector(".dt-list") || {}).scrollTop || 0;
    S.pop.replaceChildren(...popBody(d));
    const list = S.pop.querySelector(".dt-list");
    if (list && top) list.scrollTop = top;
  }
  if (was !== S.host.hidden || (!S.host.hidden && S.host.offsetWidth !== w0)) S.refit();
}

function popBody(d) {
  return [
    h("h4", null, d.pop_title),
    h("div", { class: "small" }, h("b", null, d.value), " ", d.plus.label, d.rows.label ? " · " + d.rows.label : ""),
    miniSpark(d.series, { w: 240, h: 48, label: d.spark_label, cls: "dt-spark" }),
    h("p", { class: "small muted" }, d.pop_note),
    h("div", { class: "dt-list" }, (d.businesses || []).map(x =>
      h("a", { class: "dt-row", href: `#/b/${x.id}/data`, onclick: () => closePopover() },
        h("b", null, x.name), h("span", { class: "small muted" }, x.line)))),
  ];
}

function toggle() {
  if (S.pop && S.pop.isConnected) { closePopover(); return; }
  if (!S.d) return;
  S.pop = h("div", { class: "dt-pop" }, ...popBody(S.d));
  popover(S.host, S.pop, { cls: "dtpop", onClose: why => {
    S.pop = null;
    S.host.setAttribute("aria-expanded", "false");
    if (why === "escape") S.host.focus();
  } });
  S.host.setAttribute("aria-expanded", "true");
}
