import { api, h, toast, busy, applyTip } from "./core.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/browserbackend.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/browserbackend.css" }));
}

function put(el, ...kids) {
  el.replaceChildren(...kids.filter(k => k !== null && k !== undefined && k !== false && k !== ""));
}

export async function businessCard(b) {
  stylesheet();
  const card = h("div", { class: "card bb-card" });
  const draw = async () => {
    const v = await api(`businesses/${b.id}/browser-backend`);
    const sel = h("select", { class: "bb-select", "aria-label": v.label || null },
      (v.options || []).map(o => h("option", { value: o.value, selected: o.value === (v.value || "") || null }, o.label)));
    if (v.tip) applyTip(sel, v.tip);
    const save = h("button", { class: "btn primary", tip: v.tip || null, onclick: busy(async () => {
      if (sel.value === (v.value || "")) { toast(v.line); return; }
      const r = await api(`businesses/${b.id}`, { method: "PATCH", body: { browser_backend: sel.value } });
      toast(r.said || v.line, "success");
      await draw();
    }) }, v.save_label);
    put(card, h("h3", null, v.title),
      h("p", { class: "small bb-line", role: "status" }, v.line, v.why ? h("span", { class: "muted" }, ` · ${v.why}`) : null),
      h("div", { class: "bb-pick" },
        h("div", { class: "field bb-field" }, h("label", { tip: v.tip || null }, v.label), sel),
        h("div", { class: "bb-save" }, save)),
      v.profile === false && v.no_profile ? h("p", { class: "small muted bb-noprofile", role: "note" }, v.no_profile) : null,
      v.note ? h("p", { class: "tiny muted bb-note" }, v.note) : null);
  };
  try { await draw(); } catch (e) { put(card, h("p", { class: "small muted" }, e.message)); }
  return card;
}

export function statusLine(el, bk) {
  stylesheet();
  if (!bk || !bk.line) { put(el); el.hidden = true; return; }
  const why = bk.why_line || "";
  el.hidden = false;
  put(el, bk.line, why ? h("span", { class: "muted bb-why" }, ` · ${why}`) : null);
}
