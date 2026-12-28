import { api, h, md, toast, modal, busy, copyButton, safeUrl, setTip, stale } from "./core.js";

export async function openSetupDialog({ tab = "prompt", onCreated = null, opener = null, nav = null } = {}) {
  const d = await api("setup/prompt");
  if (nav !== null && stale(nav)) return null;
  const w = d.words || {};
  const P = w.paste || {};
  let cur = (d.variants || [])[0] || { text: d.prompt, how: "" };

  const promptEl = h("pre", { class: "cx-prompt su-prompt", role: "tabpanel", id: "su-variant", "aria-label": w.prompt_label || null });
  const howEl = h("p", { class: "small dim cx-how" });
  const chips = h("div", { class: "cx-tabs", role: "tablist", "aria-label": w.variants_label || null });
  const fill = () => {
    promptEl.textContent = cur.text;
    howEl.textContent = cur.how || "";
    for (const c of chips.children) {
      const on = c.dataset.k === cur.key;
      c.classList.toggle("on", on);
      c.setAttribute("aria-selected", on ? "true" : "false");
    }
  };
  for (const v of d.variants || []) {
    chips.appendChild(h("button", { type: "button", class: "chip", role: "tab", "data-k": v.key, "aria-controls": "su-variant",
      tip: v.tip || null, onclick: () => { cur = v; fill(); } }, v.label));
  }
  const links = (d.links || []).filter(l => l.path || safeUrl(l.url));
  const promptPane = h("section", { class: "su-pane", "data-pane": "prompt" },
    h("p", { class: "small dim" }, w.prompt_text || ""),
    chips, howEl, promptEl,
    h("div", { class: "row" }, copyButton(w.copy, w.copy_tip, () => cur.text, { cls: "btn primary cx-big", done: w.copied, select: promptEl, failed: w.copy_failed })),
    (d.does || []).length ? h("div", { class: "su-does" }, h("h4", null, w.does_title), h("ul", { class: "small" }, d.does.map(x => h("li", null, x)))) : null,
    d.security ? h("p", { class: "tiny muted cx-warn" }, d.security) : null,
    links.length ? h("div", { class: "su-links" }, h("h4", null, w.links_title),
      h("p", { class: "linklist small" }, links.map(l => h("a", { href: l.path || safeUrl(l.url), target: "_blank", rel: "noopener noreferrer", title: l.tip || null }, l.title, " ↗")))) : null);

  const ta = h("textarea", { class: "code su-def", rows: 10, spellcheck: "false", placeholder: P.placeholder || null, "aria-label": P.label || null, "data-draft": "setup-definition" });
  const result = h("div", { class: "su-result", "aria-live": "polite" });
  let checked = null;
  let tip = P.create_tip;
  const create = h("button", { type: "button", class: "btn primary", disabled: true, tip: P.create_first, onclick: busy(async () => {
    if (checked === null || ta.value !== checked) return;
    const res = await api("setup/markets", { body: { definition: ta.value } });
    create._done = true;
    close();
    toast(res.said || "", "success", 8000);
    if (onCreated) onCreated(res);
  }) }, P.create);
  const sync = () => {
    const ready = checked !== null && ta.value === checked;
    create.disabled = !ready;
    setTip(create, ready ? tip : P.create_first);
  };
  const check = h("button", { type: "button", class: "btn", tip: P.check_tip, onclick: busy(async () => {
    const text = ta.value;
    const r = await api("setup/validate", { body: { definition: text } });
    if (ta.value !== text) return;
    const p = r.preview;
    const can = !p || !p.can_create || p.can_create.ok;
    showResult(result, r, P, can);
    checked = r.ok && can ? text : null;
    tip = (p && p.create_tip) || P.create_tip;
    sync();
  }) }, P.check);
  ta.addEventListener("input", () => {
    if (checked !== null && ta.value !== checked) { checked = null; sync(); }
    const ready = result.querySelector(".su-ready");
    if (ready) ready.remove();
  });

  let format = null;
  const formatBox = h("textarea", { class: "code su-format", readonly: true, rows: 8, hidden: true, "aria-label": P.format_label || null });
  const formatText = () => format || (format = fetch("setup.md?as=skill").then(r => (r.ok ? r.text() : "")).catch(() => ""));
  const copyFormat = P.copy_format ? copyButton(P.copy_format, P.copy_format_tip, formatText,
    { done: P.format_copied, select: text => { formatBox.value = text; return formatBox; }, failed: w.copy_failed }) : null;
  if (copyFormat) formatText();
  const pastePane = h("section", { class: "su-pane", "data-pane": "paste", hidden: true },
    h("h3", null, P.title), h("p", { class: "small dim" }, P.text),
    copyFormat ? h("div", { class: "row" }, copyFormat) : null, formatBox,
    h("div", { class: "field" }, h("label", null, P.label), ta),
    h("div", { class: "row" }, check, create), result);

  const panes = { prompt: promptPane, paste: pastePane };
  const tabs = h("div", { class: "cx-tabs su-tabs", role: "tablist" });
  const show = k => {
    for (const [key, pane] of Object.entries(panes)) pane.hidden = key !== k;
    for (const t of tabs.children) {
      const on = t.dataset.k === k;
      t.classList.toggle("on", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    }
    if (k === "paste") ta.focus();
  };
  for (const t of w.tabs || []) tabs.appendChild(h("button", { type: "button", class: "chip", role: "tab", "data-k": t.key, tip: t.tip || null, onclick: () => show(t.key) }, t.label));

  const back = () => { if (opener && !create._done && opener.isConnected) opener.focus({ preventScroll: true }); };
  const close = modal(h("div", { class: "su" },
    h("div", { class: "row su-head" }, h("h2", null, d.title), w.badge ? h("span", { class: "badge AGENT" }, w.badge) : null),
    h("p", { class: "dim small" }, d.intro),
    tabs, promptPane, pastePane,
    h("div", { class: "mfoot" }, h("button", { type: "button", class: "btn ghost", tip: w.close_tip, onclick: () => close() }, w.close))),
    { wide: true, onClose: back });
  fill();
  show(panes[tab] ? tab : "prompt");
  return close;
}

function showResult(box, r, P, can) {
  const list = (title, rows, cls) => rows && rows.length
    ? h("div", { class: `banner ${cls}` }, h("div", { class: "grow" }, h("b", null, title), h("ul", { class: "small" }, rows.map(x => h("li", null, x)))))
    : null;
  const p = r.preview;
  box.replaceChildren(...[
    list(P.errors, r.errors, "error"),
    list(P.warnings, r.warnings, "warn"),
    p ? h("div", { class: "card su-preview" },
      h("h4", null, P.preview),
      h("p", { class: "su-summary" }, p.summary),
      h("dl", { class: "kv" }, (p.lines || []).flatMap(l => [h("dt", null, l.label), h("dd", null, l.text)])),
      p.description_excerpt ? h("details", { class: "su-excerpt" }, h("summary", null, P.excerpt), h("div", { class: "md", html: md(p.description_excerpt) })) : null) : null,
    r.ok && can ? h("p", { class: "small pos su-ready" }, p && p.already ? P.ready_already : P.ready) : null,
    r.ok && !can ? h("div", { class: "banner warn su-notnow" }, h("div", { class: "grow" }, h("b", null, P.not_now), h("p", { class: "small" }, p.can_create.why || ""))) : null].filter(Boolean));
}
