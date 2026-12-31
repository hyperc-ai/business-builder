import { api, h, toast, busy, failed, modal, isNum, safeUrl, copyText, confirmAction } from "./core.js";

export const errText = e => {
  const d = e && e.detail;
  if (d && typeof d === "object" && Array.isArray(d.errors)) return d.errors.join("\n");
  if (d && typeof d === "object" && typeof d.said === "string") return d.said;
  return typeof d === "string" ? d : String((e && e.message) || e || "");
};

let told = null;
const hush = () => { if (told) told.remove(); told = null; };

export function said(r, fallback = "") {
  const text = (r && r.said) || fallback, link = r && r.link && safeUrl(r.link.href, { hash: true });
  hush();
  if (text) told = toast(link ? h("span", null, text, " ", h("a", { href: link, onclick: hush }, r.link.label)) : text, "success", link ? 12000 : 5000) || null;
}

export async function backToTask(task, kind, here = () => true) {
  if (!/^\d{1,12}$/.test(task || "")) return "";
  const r = await api(`tasks/${task}/register/saved`, { body: { kind } }).catch(() => null);
  const to = r && r.go && safeUrl(r.go, { hash: true });
  if (!to) return (r && r.bad && r.said) || "";
  if (here()) { said(r); location.hash = to; }
  return true;
}

export const field = (label, input, hint) => h("label", { class: "exc-field" }, h("span", null, label), input,
  hint ? h("span", { class: "tiny dim" }, hint) : null);

export function dialog({ title, intro, hint, fields, ok, bad, cancel, url, read, after, fallback, bound = false }) {
  hush();
  return new Promise(resolve => {
    let done = false;
    const err = h("p", { class: "exc-err small", role: "alert", hidden: true });
    const say = t => { err.textContent = t || ""; err.hidden = !t; };
    const finish = r => { if (!done) { done = true; close(); resolve(r); } };
    const submit = async () => {
      say("");
      const body = read();
      if (!body || typeof body === "string") { say(body || bad); return; }
      try {
        const r = await api(url, { body });
        said(r, fallback);
        finish(true);
        await after();
      } catch (e) {
        if (bound && e && e.status === 409) {
          finish(false);
          toast(errText(e), "error", 8000);
          await after();
          return;
        }
        say(errText(e));
        if (e && e.status === 409) await after();
      }
    };
    const close = modal(h("div", { class: "exc-dlg" }, h("h2", null, title), intro ? h("p", { class: "dim" }, intro) : null,
      ...fields, hint ? h("p", { class: "tiny dim exc-hint" }, hint) : null, err, h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", type: "button", onclick: () => finish(false) }, cancel),
        h("button", { class: "btn primary", type: "button", onclick: busy(submit) }, ok))),
    { onClose: () => { if (!done) { done = true; resolve(false); } } });
  });
}

function control(f) {
  const v = f.value ?? "";
  if (f.type === "choice") {
    const el = h("select", null, f.options.map(([k, t]) => h("option", { value: k }, t)));
    el.value = v;
    return { el, get: () => el.value || undefined };
  }
  if (f.type === "number") {
    const el = h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", value: isNum(f.value) ? String(f.value) : "" });
    return { el, get: () => {
      if (el.validity.badInput) return undefined;
      if (!el.value.trim()) return f.need ? undefined : null;
      const n = Number(el.value);
      return isFinite(n) && (f.need ? n > 0 : n >= 0) ? n : undefined;
    } };
  }
  if (f.type === "currency") {
    const el = h("input", { type: "text", maxlength: "8", class: "exc-cur", value: v });
    return { el, get: () => { const c = el.value.trim().toUpperCase(); return /^[A-Z][A-Z0-9]{2,7}$/.test(c) ? c : undefined; } };
  }
  if (f.type === "line") {
    const el = h("input", { type: "text", maxlength: "320", inputmode: f.inputmode, autocomplete: f.autocomplete || "off", autocapitalize: "off", spellcheck: "false", value: v });
    return { el, get: () => el.value.trim() || (f.need ? undefined : "") };
  }
  const el = h("textarea", { rows: 4, maxlength: "8000" });
  return { el, get: () => el.value.trim() || (f.need ? undefined : "") };
}

function blankTab() {
  let tab = null;
  try { tab = window.open("about:blank", "_blank"); if (tab) tab.opener = null; } catch { tab = null; }
  return tab;
}
function lead(tab, r, label) {
  const url = r && safeUrl(r.open);
  if (tab && url) tab.location.replace(url);
  else if (tab) tab.close();
  else if (url) toast(h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, label, " ↗"), "info", 30000);
}

async function run(a, after, fallback) {
  if (a.copy) { if (await copyText(a.copy)) toast(a.said, "success"); return; }
  if (a.dialog) {
    const bid = (/^businesses\/([^/]+)$/.exec(a.about || "") || [])[1];
    const on = a.dialog === "buy" ? (await import("./autopilot.js")).autopilotDialog : (await import("./exit.js")).exitDialog;
    if (await on(bid)) await after();
    return;
  }
  if (a.ask) {
    const Q = a.ask, fields = Q.fields.map(f => ({ f, ...control(f) }));
    const most = fields.filter(x => x.f.most).map(x => ({ x, M: x.f.most, by: fields.find(y => y.f.name === x.f.most.by) }));
    for (const { x, M, by } of most) by.el.addEventListener("change", () => { x.el.value = String(M.max[by.get()] ?? ""); });
    const pairs = fields.filter(x => x.f.type === "number").length === 2;
    const drawn = fields.map(x => field(x.f.label, x.el, x.f.hint));
    const hint = pairs && Q.hint ? h("p", { class: "tiny dim exc-hint" }, Q.hint) : null;
    await dialog({ title: Q.title, intro: Q.intro, hint: hint ? "" : Q.hint, ok: Q.ok, bad: Q.missing, cancel: Q.cancel, url: a.path, after, fallback,
      bound: !!(a.body && a.body.sha),
      fields: pairs ? [h("div", { class: "exc-two" }, drawn.slice(0, 2)), hint, ...drawn.slice(2)] : drawn,
      read: () => {
        const got = Object.fromEntries(fields.map(x => [x.f.name, x.get()]));
        if (Object.values(got).some(v => v === undefined)) return null;
        for (const { x, M, by } of most) if (got[x.f.name] > M.max[by.get()] + 1e-9) return M.over[by.get()];
        return a.wrap ? { ...a.body, [a.wrap]: got } : { ...a.body, ...got };
      } });
    return;
  }
  if (a.confirm) {
    const c = typeof a.confirm === "string" ? { text: a.confirm } : a.confirm;
    if (!await confirmAction({ title: c.title || a.label, extra: c.text ? h("p", { class: "dim" }, c.text) : null, okText: c.ok || a.label, danger: !!c.danger, steer: false })) return;
  }
  let tab = a.opens ? blankTab() : null;
  try {
    const r = await api(a.path, { body: a.body || {} });
    if (a.opens) { lead(tab, r, a.label); tab = null; }
    said(r, a.opens ? "" : fallback);
    await after();
  } catch (e) {
    if (tab) tab.close();
    if (e && e.detail && typeof e.detail.said === "string") toast(e.detail.said, "error", 8000); else failed(e);
    if (e && e.status === 409) await after();
  }
}

export function actBtn(a, after, { cls, fallback = "" } = {}) {
  const look = "btn sm" + (cls !== undefined ? (cls ? ` ${cls}` : "") : a.main ? " primary" : a.quiet ? " ghost" : "");
  if (a.href) return h("a", { class: look, href: safeUrl(a.href, { hash: true }) || "#", tip: a.tip, "data-op": a.op }, a.label);
  return h("button", { class: look, type: "button", tip: a.tip, "data-op": a.op, onclick: busy(() => run(a, after, fallback)) }, a.label);
}
