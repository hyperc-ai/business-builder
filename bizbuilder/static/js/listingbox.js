import { api, h, busy, failed, copyButton } from "./core.js";
import { sheet } from "./sheet.js";

const OPEN = new Set();

export function listingBox(l) {
  sheet("listingbox", "1");
  const box = h("div", { class: "lb-box", hidden: true });
  const show = async () => {
    const v = await api(l.path);
    box.replaceChildren(...one(v, v.words), ...(v.items || []).flatMap(i => [h("h4", { class: "lb-item" }, i.head), ...one(i, v.words)]));
    box.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    if (OPEN.size >= 50) OPEN.clear();
    OPEN.add(l.path);
  };
  const btn = h("button", { class: "btn sm lb-open", type: "button", "aria-expanded": "false", onclick: busy(async () => {
    if (box.hidden) { try { await show(); } catch (e) { failed(e); } return; }
    box.hidden = true;
    btn.setAttribute("aria-expanded", "false");
    OPEN.delete(l.path);
  }) }, l.label);
  if (OPEN.has(l.path)) show().catch(() => OPEN.delete(l.path));
  return h("div", { class: "lb" }, btn, box);
}

function one(v, W) {
  const part = (label, text, cls) => text ? h("div", { class: "lb-part" },
    h("div", { class: "lb-head" }, h("b", { class: "small" }, label),
      copyButton(W.copy, null, () => text, { cls: "btn sm ghost", done: W.copied })),
    h("div", { class: cls }, text)) : null;
  const pics = v.pictures || [];
  return [part(W.title, v.title, "lb-title"), part(W.text, v.text, "lb-text"),
    (v.more || []).length ? h("dl", { class: "lb-more small" }, v.more.flatMap(m => [h("dt", null, m.label), h("dd", null, m.value)])) : null,
    h("div", { class: "lb-part" }, h("div", { class: "lb-head" }, h("b", { class: "small" }, W.pictures)),
      pics.length ? h("ol", { class: "lb-pics" }, pics.map(p => h("li", null,
        h("a", { href: p.url, target: "_blank", rel: "noopener" }, h("img", { src: p.thumb, alt: p.alt || "", loading: "lazy" })),
        h("a", { class: "small", href: p.url, download: p.name }, W.download),
        p.ai ? h("span", { class: "tiny dim" }, W.ai) : null)))
        : h("p", { class: "small dim" }, W.none))].filter(Boolean);
}
