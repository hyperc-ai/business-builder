import { api, h, toast, failed } from "./core.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/bizvault.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/bizvault.css" }));
}

function put(el, ...kids) {
  el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
}

export async function businessCard(b) {
  stylesheet();
  const card = h("div", { class: "card bv-card" });
  const draw = async given => {
    const v = given || await api(`vault-business/${b.id}`);
    const row = e => {
      const box = h("input", { type: "checkbox", checked: e.may_use || null, "data-entry": e.name, "aria-label": e.tip || e.name });
      box.addEventListener("change", async () => {
        const on = box.checked;
        box.disabled = true;
        try {
          const r = await api(`vault-business/${b.id}`, { body: { entry: e.name, on } });
          toast(r.said || "Saved", "success", 9000);
          await draw(r.view);
        } catch (err) {
          box.checked = !on;
          box.disabled = false;
          failed(err);
        }
      });
      return h("tr", { class: e.may_use && !e.used ? "bv-hidden" : null, "data-name": e.name },
        h("td", { class: "bv-switch", tip: e.tip || null }, box),
        h("td", null, h("b", null, e.name), e.badge ? h("span", { class: "tiny muted bv-badge" }, ` · ${e.badge}`) : null,
          ...(e.reads || []).map(x => h("div", { class: "tiny bv-reads" }, x)),
          e.note ? h("div", { class: "tiny muted" }, e.note) : null),
        h("td", { class: "small" }, e.kind_label || e.kind),
        h("td", { class: "small" }, e.username || ""),
        h("td", { class: "small" }, e.site || ""));
    };
    const entries = v.entries || [];
    put(card, h("h3", null, v.title),
      h("p", { class: "small dim bv-sub" }, v.sub),
      (v.warnings || []).map(w => h("div", { class: "banner warn bv-warn", role: "status" }, h("div", { class: "grow small" }, w))),
      entries.length
        ? h("div", { class: "tablewrap bv-tbl" }, h("table", { class: "t" },
          h("tr", null, (v.cols || []).map(c => h("th", null, c))), entries.map(row)))
        : h("p", { class: "muted small" }, v.empty),
      v.link ? h("p", { class: "small bv-link" }, h("a", { href: v.link.url }, v.link.label, " →")) : null);
  };
  try { await draw(); } catch (e) { put(card, h("p", { class: "small muted" }, e.message)); }
  return card;
}
