import { api, h, toast, failed, busy, PAGE, stale, confirmAction, onBus, lifecycle, debounce, editing } from "./core.js";

const FOLLOW = ["changes", "business"];

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/changes.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/changes.css" }));
}

export async function renderChanges(box, b) {
  const nav = PAGE.nav;
  stylesheet();
  const v = await api(`businesses/${b.id}/changes`);
  if (stale(nav)) return;
  draw(box, b, v, nav);
  follow(box, b, nav);
}

async function redraw(box, b, nav) {
  if (stale(nav) || !box.isConnected) return;
  let v;
  try { v = await api(`businesses/${b.id}/changes`); }
  catch { return; }
  if (stale(nav) || !box.isConnected) return;
  draw(box, b, v, nav);
}

function follow(box, b, nav) {
  const life = lifecycle(box);
  const run = () => {
    if (!life.alive() || !box.isConnected) return;
    if (editing(box)) { soon(); return; }
    redraw(box, b, nav);
  };
  const soon = debounce(run, 800);
  life.on(onBus("state", ev => { if (ev.business_id === b.id && FOLLOW.includes(ev.text)) soon(); }));
}

function draw(box, b, v, nav) {
  const a = v.active, recent = v.recent || [];
  if (!a && !recent.length) { box.replaceChildren(); return; }
  const w = v.words || {};
  box.replaceChildren(h("section", { class: "card bc-card", "aria-label": a ? a.title : w.earlier,
      "data-status": a ? a.status : "none" },
    a ? one(box, b, a, w, nav, true) : null,
    recent.length ? h("details", { class: "bc-earlier", open: a ? null : true },
      h("summary", { class: "small muted" }, `${w.earlier} (${recent.length})`),
      recent.map(c => one(box, b, c, w, nav, false))) : null,
    a ? h("p", { class: "tiny muted bc-how" }, w.how) : null));
}

function one(box, b, c, w, nav, main) {
  return h("div", { class: `bc-one${main ? " bc-main" : ""}`, "data-change": c.id, "data-status": c.status },
    h("div", { class: "bc-head" }, h(main ? "h3" : "b", null, c.title),
      h("span", { class: `bc-chip t-${c.tone}` }, c.status_label),
      h("span", { class: "tiny muted" }, c.by_line)),
    h("p", { class: "bc-summary" }, c.summary),
    h("p", { class: "small muted bc-kind" }, `${w.kind.replace("{what}", c.kind_label)} — ${c.how}.`),
    c.description_line ? h("p", { class: `small bc-desc${c.applied_ok === false ? " gold" : " muted"}` }, c.description_line) : null,
    (c.venues || []).length ? h("div", { class: "bc-venues" }, h("div", { class: "tiny muted" }, w.venues),
      h("ul", null, c.venues.map(x => h("li", { "data-side": x.side || "" }, x.line + (x.note ? ` — ${x.note}` : ""))))) : null,
    (c.stages || []).length ? h("ol", { class: "bc-stages", "aria-label": w.stages },
      c.stages.map(s => h("li", { class: `bc-st bc-${s.state}`, "data-stage": s.stage },
        h("span", { class: "bc-stt" }, s.title), s.report ? h("div", { class: "tiny bc-rep" }, s.report) : null))) : null,
    c.line ? h("p", { class: `small bc-line${c.status === "waiting" || c.missing ? " gold" : " muted"}` }, c.line) : null,
    main && c.can_cancel ? h("div", { class: "row bc-acts" }, h("button", { class: "btn sm ghost bc-cancel", onclick: busy(async () => {
      const ok = await confirmAction({ title: w.cancel, text: c.cancel_confirm, okText: w.cancel,
        danger: true, steer: false });
      if (!ok) return;
      try {
        const r = await api(`businesses/${b.id}/changes/${c.id}/cancel`, { body: {} });
        toast((r && r.said) || w.cancelled, "success");
      } catch (e) { failed(e); }
      await redraw(box, b, nav);
    }) }, w.cancel)) : null);
}
