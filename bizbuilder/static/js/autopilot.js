import { h, api, toast, failed, modal, busy } from "./core.js";

export function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/autopilot.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/autopilot.css" }));
}

const errText = e => {
  const d = e && e.detail;
  if (d && typeof d === "object" && Array.isArray(d.errors)) return d.errors.join("\n");
  if (typeof d === "string") return d;
  return String((e && e.message) || e || "");
};

export async function autopilotDialog(bid) {
  stylesheet();
  let v;
  try { v = (await api(`businesses/${bid}/autopay`)).switch; } catch (e) { failed(e); return false; }
  if (!v) return false;
  return new Promise(resolve => {
    let done = false;
    const lim = v.limit || {};
    const limitIn = h("input", { type: "number", inputmode: "decimal", min: "0.01", step: "any", max: lim.max ? String(lim.max) : null,
      class: "apo-limit-in", id: "apo-limit", "aria-label": `${lim.before || ""} … ${lim.after || ""}`.trim(), autocomplete: "off",
      value: lim.value !== null && lim.value !== undefined ? String(lim.value) : "", required: lim.required ? true : null });
    const err = h("div", { class: "apo-err small", role: "alert" });
    const needsBox = h("div", { class: "apo-needs" });
    const forms = [];
    const say = (el, text) => { el.textContent = text || ""; el.hidden = !text; };
    say(err, "");

    function drawNeeds(n) {
      forms.length = 0;
      if (!n) { needsBox.replaceChildren(); needsBox.hidden = true; return; }
      needsBox.hidden = false;
      needsBox.replaceChildren(...[h("h4", null, n.title),
        ...(n.items || []).map(it => {
          const head = h("div", { class: "apo-need-head" },
            h("span", { class: "apo-mark " + (it.ok ? "ok" : "miss"), "aria-hidden": "true" }, it.ok ? "✓" : "!"),
            h("div", null, h("span", { class: "apo-need-label" }, it.label), " ", h("span", { class: "apo-need-state small dim" }, it.state)));
          if (!it.form) return h("div", { class: "apo-need" + (it.ok ? " ok" : "") , "data-k": it.key }, head);
          const f = it.form, msg = h("div", { class: "apo-err small", role: "alert" });
          say(msg, "");
          const inputs = (f.fields || []).map(x => ({ x, el: h("input", { type: x.type || "text", autocomplete: x.autocomplete || "off",
            "aria-label": x.label, placeholder: x.label, value: x.value || "", "data-k": `${it.key}:${x.key}`, spellcheck: "false" }) }));
          const entry = { it, f, inputs, msg };
          forms.push(entry);
          const save = h("button", { class: "btn sm", type: "button", tip: f.tip, onclick: busy(async () => { if (await saveForm(entry, true)) await refresh(); }) }, f.save);
          const use = (it.use || []).length ? h("div", { class: "apo-use" }, it.use.map(u => h("button", { class: "btn sm primary", type: "button", tip: u.tip,
            "data-use": u.name, onclick: busy(async () => {
              try {
                const r = await api(`businesses/${bid}/autopay/use_login`, { body: { name: u.name } });
                say(msg, "");
                toast((r && r.said) || u.label, "success");
                if (r && r.switch && r.switch.needs) drawNeeds(r.switch.needs); else await refresh();
              } catch (e) { say(msg, errText(e)); }
            }) }, u.label)), it.use_or ? h("div", { class: "tiny dim apo-use-or" }, it.use_or) : null) : null;
          return h("div", { class: "apo-need", "data-k": it.key }, head, use,
            h("div", { class: "apo-form" }, inputs.map(i => h("label", { class: "apo-field" }, h("span", { class: "tiny dim" }, i.x.label), i.el)), save), msg);
        }),
        n.cannot ? h("p", { class: "small gold apo-note" }, n.cannot) : null,
        h("p", { class: "small apo-note " + (n.ok ? "pos" : "gold") }, n.note)].filter(Boolean));
    }

    async function saveForm(entry, alone) {
      const { f, inputs, msg } = entry;
      const typed = inputs.some(i => i.el.value.trim() !== (i.x.key === "username" ? (i.x.value || "") : ""));
      if (!alone && !typed) return true;
      const missing = inputs.filter(i => i.x.required && !i.el.value.trim());
      if (missing.length) { say(msg, `${missing.map(i => i.x.label).join(", ")}: required`); missing[0].el.focus(); return false; }
      const body = { name: f.name, kind: f.kind, url: f.url, scope: f.scope, notes: f.notes || "" };
      inputs.forEach(i => { const val = i.el.value.trim(); if (i.x.key === "secret") { if (val) body.secret = val; } else body[i.x.key] = val; });
      try {
        const r = await api("vault", { body });
        inputs.forEach(i => { if (i.x.key === "secret") i.el.value = ""; });
        say(msg, "");
        if (alone) toast((r && r.said) || f.save, "success");
        return true;
      } catch (e) { say(msg, errText(e)); return false; }
    }

    async function refresh() {
      try {
        const nv = (await api(`businesses/${bid}/autopay`)).switch;
        if (nv && nv.needs) drawNeeds(nv.needs);
      } catch (e) { failed(e); }
    }

    async function ok() {
      say(err, "");
      const raw = limitIn.value.trim();
      if (limitIn.validity && limitIn.validity.badInput) { say(err, lim.invalid); limitIn.focus(); return; }
      let limit = null;
      if (raw) {
        const n = Number(raw.replace(/[$,\s]/g, ""));
        if (!isFinite(n) || n <= 0 || (lim.max && n > lim.max)) { say(err, lim.invalid); limitIn.focus(); return; }
        limit = n;
      } else if (lim.required) { say(err, lim.missing); limitIn.focus(); return; }
      for (const entry of forms.slice()) if (!(await saveForm(entry, false))) return;
      try {
        const r = await api(v.patch || `businesses/${bid}`, { method: "PATCH", body: { autopilot: true, autopilot_consent: v.version,
          autopilot_limit: limit, autopilot_scope: v.scope } });
        toast((r && r.said) || v.ok, "success");
        finish(true);
      } catch (e) { say(err, errText(e)); }
    }

    drawNeeds(v.needs);
    const finish = r => { if (!done) { done = true; close(); resolve(r); } };
    const close = modal(h("div", { class: "apo", "data-mode": v.mode },
      h("h2", null, v.title),
      h("p", { class: "dim apo-intro" }, v.intro),
      h("ul", { class: "apo-list" }, (v.items || []).map(it => h("li", { "data-k": it.key }, it.text))),
      h("p", { class: "small dim apo-within" }, v.within),
      h("div", { class: "apo-limit" }, h("h4", null, lim.title),
        h("label", { class: "apo-limit-row", for: "apo-limit" }, h("span", null, lim.before), limitIn, h("span", null, lim.after)),
        h("div", { class: "hint" }, lim.hint)),
      needsBox,
      h("p", { class: "tiny dim apo-never" }, v.never),
      err,
      h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", type: "button", tip: v.cancel_tip, onclick: () => finish(false) }, "Cancel"),
        h("button", { class: "btn primary apo-ok", type: "button", tip: v.ok_tip, onclick: busy(ok) }, v.ok))),
      { onClose: () => { if (!done) { done = true; resolve(false); } } });
  });
}
