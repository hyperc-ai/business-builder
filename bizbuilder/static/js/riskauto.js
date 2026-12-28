import { h, api, toast, failed, modal, busy } from "./core.js";

const CSS_V = "5";
export function stylesheet() {
  if (typeof document === "undefined") return;
  const want = `css/risk.css?v=${CSS_V}`, mark = new RegExp(`--risk-css:\\s*${CSS_V}(?![\\w.])`);
  for (const s of document.styleSheets) {
    if (!(s.href || "").includes("css/risk.css")) continue;
    let rules = [];
    try { rules = s.cssRules; } catch { continue; }
    for (const r of rules) if (mark.test(r.cssText || "")) return;
  }
  if (!document.querySelector(`link[href$="${want}"]`)) document.head.appendChild(h("link", { rel: "stylesheet", href: `static/${want}` }));
}

function errLines(e) {
  const d = e && e.body && e.body.detail;
  if (d && Array.isArray(d.errors)) return d.errors.map(String);
  return String((e && e.message) || e || "").split("\n").filter(Boolean);
}

let SEQ = 0;

function field(it, id, required) {
  const kind = it.kind;
  if (kind === "bool") {
    const el = h("input", { type: "checkbox", id, checked: it.value === true, "data-item": it.id });
    return { el, read: () => !!el.checked, bad: () => false };
  }
  if (kind === "choice") {
    const el = h("select", { id, "data-item": it.id, "aria-required": required ? "true" : null },
      (it.options || []).filter(o => o && o.id !== undefined).map(o =>
        h("option", { value: String(o.id), selected: o.id === it.value ? true : null }, o.label || String(o.id))));
    if (it.value !== null && it.value !== undefined) el.value = String(it.value);
    return { el, read: () => (el.value === "" ? null : el.value), bad: () => false };
  }
  const attr = k => (typeof it[k] === "number" && isFinite(it[k]) ? String(it[k]) : null);
  const el = h("input", { type: "number", id, inputmode: "decimal", autocomplete: "off", "data-item": it.id,
    min: attr("min"), max: attr("max"), step: attr("step") || "any", "aria-required": required ? "true" : null,
    value: typeof it.value === "number" && isFinite(it.value) ? String(it.value) : "" });
  const bad = () => {
    const raw = el.value.trim();
    return !!(el.validity && el.validity.badInput) || (raw !== "" && !Number.isFinite(Number(raw)));
  };
  return { el, bad, read: () => {
    const raw = el.value.trim();
    return raw !== "" && Number.isFinite(Number(raw)) ? Number(raw) : null;
  } };
}

function budgetLine(bv) {
  if (!bv || typeof bv !== "object" || !bv.label) return null;
  const value = typeof bv.value === "number" && isFinite(bv.value) ? String(bv.value) : (bv.placeholder || "");
  if (!value) return null;
  return h("p", { class: "tiny risk-auto-now", "data-budget": typeof bv.value === "number" ? String(bv.value) : "" },
    [`${bv.label}: ${value}`, bv.set_label].filter(Boolean).join(" · "));
}

export async function riskAutoDialog(bid) {
  stylesheet();
  const budget = api(`businesses/${bid}/portfolio-budget`).then(r => (r && r.budget) || null, () => null);
  let doc;
  try { doc = await api(`businesses/${bid}/risk/autopilot`); } catch (e) { failed(e); return false; }
  if (!doc || !Array.isArray(doc.items) || !doc.put || !doc.put.path) return false;
  const now = budgetLine(await budget);
  const W = doc.words || {}, needs = new Set(doc.needs || []), my = ++SEQ;
  return new Promise(resolve => {
    let done = false, sending = false, put = doc.put;
    const err = h("div", { class: "small risk-auto-err", role: "alert", hidden: true });
    const say = lines => { err.textContent = (lines || []).join("\n"); err.hidden = !err.textContent; };
    const fields = doc.items.filter(it => it && it.id).map(it => {
      const id = `risk-auto-${my}-${it.id}`, required = needs.has(it.id);
      const f = field(it, id, required);
      const name = h("label", { class: "risk-auto-label", for: id }, it.kind === "bool" ? f.el : null, h("b", null, it.label));
      return { it, f, row: h("div", { class: "risk-auto-item", "data-item": it.id, "data-kind": it.kind || "number",
        "data-required": required ? "yes" : "no" },
        name, it.kind === "bool" ? null : f.el,
        it.help ? h("p", { class: "tiny dim risk-auto-help" }, it.help) : null,
        it.id === "budget" && now ? now : null) };
    });
    const limits = () => Object.fromEntries(fields.map(x => [x.it.id, x.f.read()])
      .filter(e => e[1] !== null || !needs.has(e[0])));
    const named = new Set();
    const wrong = () => fields.filter(x => {
      const b = x.f.bad();
      if (b || named.has(String(x.it.id))) x.f.el.setAttribute("aria-invalid", "true"); else x.f.el.removeAttribute("aria-invalid");
      return b;
    });
    const agree = h("input", { type: "checkbox", id: `risk-auto-${my}-agree`, class: "risk-auto-agreebox" });
    const body = () => {
      const b = put.body || {};
      return { ...b, levers: { ...(b.levers || {}), limits: limits() } };
    };
    const refused = (lines, e) => {
      named.clear();
      for (const k of (e && e.body && e.body.detail && Array.isArray(e.body.detail.fields)) ? e.body.detail.fields : []) named.add(String(k));
      wrong();
      if (!gone) { say(lines); return; }
      if (e) failed(e); else if (lines.length) toast(lines.join("\n"), "error", 8000);
    };
    const send = async () => {
      let r;
      try { r = await api(put.path, { method: "PUT", body: body() }); }
      catch (e) {
        if (!(e && e.status === 409)) { refused(errLines(e), e); return false; }
        try {
          const again = await api(`businesses/${bid}/risk/autopilot`);
          if (again && again.put && again.put.path) put = again.put;
          r = await api(put.path, { method: "PUT", body: body() });
        } catch (e2) { refused(errLines(e2), e2); return false; }
      }
      const st = r && r.status;
      if (st && st !== "ok" && st !== "unchanged") { refused([r.warning || r.said || ""].filter(Boolean)); return false; }
      if (r && r.said) toast(r.said, st === "unchanged" ? "info" : "success");
      return true;
    };
    const ok = async () => {
      if (!agree.checked || sending) return;
      const w = wrong();
      if (w.length) { w[0].f.el.focus(); return; }
      say([]);
      named.clear();
      sending = true;
      cancel.disabled = true;
      let stored = false;
      try { stored = await send(); }
      finally {
        sending = false;
        cancel.disabled = false;
        if (stored) finish(true);
        else if (gone) settle(false);
      }
    };
    const okBtn = h("button", { class: "btn primary risk-auto-ok", type: "button", disabled: true,
      onclick: e => busy(ok)(e).then(rest) }, W.ok);
    const cancel = h("button", { class: "btn ghost risk-auto-cancel", type: "button",
      onclick: () => { if (!sending) finish(false); } }, W.cancel);
    const rest = () => { if (!sending) okBtn.disabled = !agree.checked || wrong().length > 0; };
    agree.addEventListener("change", rest);
    for (const x of fields) {
      const moved = () => { named.delete(String(x.it.id)); rest(); };
      x.f.el.addEventListener("input", moved); x.f.el.addEventListener("change", moved);
    }
    let gone = false;
    const settle = r => { if (!done) { done = true; resolve(r); } };
    const finish = r => { settle(r); close(); };
    const close = modal(h("div", { class: "risk-auto", "data-mode": doc.mode || "", "data-version": String(doc.version ?? "") },
      h("h2", null, W.title),
      W.intro ? h("p", { class: "dim risk-auto-intro" }, W.intro) : null,
      h("div", { class: "risk-auto-items" }, fields.map(x => x.row)),
      h("label", { class: "risk-auto-agree", for: agree.id }, agree, h("span", null, W.agree)),
      err,
      h("div", { class: "mfoot" },
        cancel,
        okBtn)),
      { onClose: () => { gone = true; if (!sending) settle(false); } });
  });
}
