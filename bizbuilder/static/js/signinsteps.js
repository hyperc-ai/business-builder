import { h, api, modal, busy, toast, safeUrl, setText } from "./core.js";
import { phoneForm } from "./phonebox.js";

const fmt = (s, kw = {}) => String(s || "").replace(/\{(\w+)\}/g, (m, k) => (k in kw ? String(kw[k]) : m));
export function hostOf(u) {
  try { return new URL(String(u || "").trim()).hostname.toLowerCase(); } catch { return ""; }
}
const onSite = (host, e) => {
  const s = (e.site || hostOf(e.url) || "").toLowerCase();
  return !!host && !!s && (host === s || host.endsWith("." + s) || s.endsWith("." + host));
};
const STEP_KEYS = ["type", "entry", "provider", "site", "from", "to", "why"];
const FIELD_KEYS = ["identifier", "password", "code", "submit", "start"];
const CHECK_KEYS = ["host", "path", "selector", "text"];

function model(st) {
  const s = st || {};
  const out = { type: s.type || "credentials", fields: {}, check: { key: "", value: "" } };
  for (const k of STEP_KEYS.slice(1)) out[k] = typeof s[k] === "string" ? s[k] : "";
  for (const k of FIELD_KEYS) if (s.fields && typeof s.fields[k] === "string") out.fields[k] = s.fields[k];
  const ck = s.check && typeof s.check === "object" ? Object.keys(s.check).find(k => CHECK_KEYS.includes(k)) : "";
  if (ck) out.check = { key: ck, value: String(s.check[ck] || "") };
  out.stateWords = s.state_words || "";
  out.proposed = "";
  return out;
}

export function stepsEditor({ K, entries, recipe, newEntry, onChange }) {
  const W = K.form || {};
  const types = K.steps || [];
  const typeOf = key => types.find(t => t.key === key) || types[0] || { key, accepts: [] };
  const providers = K.providers || [];
  let steps = [];
  const list = h("div", { class: "vault-steps-list" });
  const note = h("div", { class: "hint vault-steps-note", role: "status", hidden: true });
  const empty = h("div", { class: "hint vault-steps-empty" }, W.empty || "");
  const add = h("button", { class: "btn sm", type: "button", "data-s": "add", onclick: () => { steps.push(model({ type: "credentials" })); draw(); focusRow(steps.length - 1); } }, W.add || "+");
  const el = h("fieldset", { class: "field vault-steps", hidden: true },
    h("legend", null, W.legend || ""), W.hint ? h("div", { class: "hint" }, W.hint) : null, note, list, empty, add);

  const botOnly = e => { const s = String(e.scope || "").split(",").map(x => x.trim()).filter(Boolean); return s.length === 1 && s[0] === "bot"; };
  const usableOf = kind => {
    const me = (recipe().name || "").trim();
    return entries.filter(e => e.kind === kind && !String(e.name).startsWith("__") && !["code", "signin"].includes(e.kind)
      && e.name !== me && !(String(e.origin || "").startsWith("group:") && !e.has_secret) && !botOnly(e));
  };
  const label = e => [e.name, e.username, hostOf(e.url)].filter(Boolean).join(" · ");
  const known = name => entries.some(e => e.name === name || (e.answers_to || []).includes(name));

  function picker(st) {
    const t = typeOf(st.type), want = (t.accepts || [])[0] || "";
    const sel = h("select", { "data-s": "entry", "aria-label": W.entry || "" });
    const opts = [];
    let pool = usableOf(want);
    if (st.type === "sso") {
      const p = providers.find(x => x.key === st.provider) || providers[0] || {};
      const hosts = (K.sso_hosts || {})[p.key] || [];
      opts.push(h("option", { value: "" }, p.session || ""));
      pool = pool.filter(e => hosts.includes(hostOf(e.url)));
      for (const e of pool) opts.push(h("option", { value: e.name }, label(e)));
    } else {
      opts.push(h("option", { value: "" }, W.choose || ""));
      if (st.type === "credentials" || st.type === "totp") {
        const host = hostOf(recipe().url);
        const mine = pool.filter(e => onSite(host, e)), rest = pool.filter(e => !onSite(host, e));
        for (const e of mine) opts.push(h("option", { value: e.name }, label(e)));
        if (mine.length && rest.length) opts.push(h("option", { value: "", disabled: true, "data-divider": "1" }, W.other_sites || "──"));
        for (const e of rest) opts.push(h("option", { value: e.name }, label(e)));
      } else for (const e of pool) opts.push(h("option", { value: e.name }, label(e)));
    }
    if (st.entry && !pool.some(e => e.name === st.entry) && known(st.entry)) opts.splice(1, 0, h("option", { value: st.entry }, st.entry));
    sel.append(...opts);
    sel.value = st.entry && [...sel.options].some(o => o.value === st.entry && !o.disabled) ? st.entry : "";
    return sel;
  }

  const input = (key, val, ph, onInput) => h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-s": key, value: val || "", placeholder: ph || "", oninput: onInput });
  const field = (lab, ctl, cls) => h("div", { class: "field" + (cls ? " " + cls : "") }, h("label", null, lab || ""), ctl);

  function row(st, i) {
    const t = typeOf(st.type), want = (t.accepts || [])[0] || "";
    const typeSel = h("select", { "data-s": "type", "aria-label": W.type || "" }, types.map(x => h("option", { value: x.key, title: x.tip || "" }, x.label)));
    typeSel.value = st.type;
    typeSel.addEventListener("change", () => {
      const next = model({ type: typeSel.value });
      next.fields = st.fields; next.check = st.check;
      if (typeSel.value === "sso") next.provider = (providers[0] || {}).key || "";
      steps[i] = next; draw(); focusIn(i, "type");
    });
    const body = [];
    if (st.type === "sso") {
      const prov = h("select", { "data-s": "provider", "aria-label": W.provider || "" }, providers.map(p => h("option", { value: p.key }, p.label)));
      prov.value = st.provider || (providers[0] || {}).key || "";
      if (!st.provider) st.provider = prov.value;
      prov.addEventListener("change", () => { st.provider = prov.value; st.entry = ""; st.proposed = ""; draw(); focusIn(i, "provider"); });
      body.push(field(W.provider, prov, "vault-step-provider"));
    }
    let missing = false;
    if (want) {
      const sel = picker(st);
      missing = !st.entry && (st.type !== "sso" || !!st.proposed);
      sel.addEventListener("change", () => { st.entry = sel.value; st.proposed = ""; st.stateWords = ""; draw(); focusIn(i, "entry"); });
      const p = providers.find(x => x.key === st.provider) || {};
      const nb = h("button", { class: "btn sm ghost vault-step-new" + (missing ? " vault-step-new-hl" : ""), type: "button", "data-s": "new",
        tip: fmt(W.new_tip, { kind: t.accepts_label || "" }), onclick: async () => {
          const e = await newEntry(want, { n: i + 1, name: st.proposed || "", url: st.type === "sso" ? (p.url || "") : recipe().url });
          if (!e) return;
          st.entry = e.name; st.proposed = ""; st.stateWords = "";
          draw(); focusRow(i);
        } }, W.new || "+");
      body.push(field(W.entry, h("div", { class: "vault-step-pick" }, sel, nb), "vault-step-entry"));
    }
    if (st.type === "email_code" || st.type === "email_link") {
      body.push(field(W.from, input("from", st.from, W.from_ph, e => { st.from = e.target.value; })));
      body.push(field(W.to, input("to", st.to, W.to_ph, e => { st.to = e.target.value; })));
    }
    if (st.type === "member_step") body.push(field(W.why, input("why", st.why, W.why_ph, e => { st.why = e.target.value; }), "vault-step-why"));
    const adv = [];
    if (st.type !== "sso" && st.type !== "member_step") adv.push(field(W.site, input("site", st.site, W.site_ph, e => { st.site = e.target.value; })));
    for (const k of FIELD_KEYS) adv.push(field((W.fields || {})[k], input(`field-${k}`, st.fields[k], W.sel_ph, e => { st.fields[k] = e.target.value; })));
    const ckSel = h("select", { "data-s": "check-key", "aria-label": W.check || "" }, ["", ...CHECK_KEYS].map(k => h("option", { value: k }, (W.checks || {})[k] || k)));
    ckSel.value = st.check.key || "";
    const ckVal = input("check-value", st.check.value, "", e => { st.check.value = e.target.value; });
    ckVal.hidden = !ckSel.value;
    ckSel.addEventListener("change", () => { st.check.key = ckSel.value; ckVal.hidden = !ckSel.value; if (ckSel.value) ckVal.focus(); });
    adv.push(field(W.check, h("div", { class: "vault-step-check" }, ckSel, ckVal)));
    const hasAdv = !!(st.site || Object.values(st.fields).some(Boolean) || st.check.key);
    const fold = h("details", { class: "vault-step-adv", open: hasAdv || null }, h("summary", { class: "small" }, W.advanced || ""), h("div", { class: "vault-step-grid" }, adv));
    const why = st.stateWords || (missing ? W.new_missing : "");
    const move = (d, sym, tip) => h("button", { class: "btn sm ghost", type: "button", "data-s": d, tip, "aria-label": tip,
      disabled: (d === "up" && i === 0) || (d === "down" && i === steps.length - 1) || null,
      onclick: () => { const j = d === "up" ? i - 1 : i + 1; [steps[i], steps[j]] = [steps[j], steps[i]]; draw(); focusRow(j); } }, sym);
    return h("div", { class: "vault-step" + (missing ? " vault-step-missing" : ""), "data-step": String(i + 1) },
      h("div", { class: "vault-step-head" },
        h("b", { class: "vault-step-n" }, fmt(W.step_n, { n: i + 1 })), typeSel,
        h("span", { class: "vault-step-acts" }, move("up", "↑", W.up), move("down", "↓", W.down),
          h("button", { class: "btn sm ghost", type: "button", "data-s": "remove", tip: W.remove, "aria-label": W.remove || "",
            onclick: () => { steps.splice(i, 1); draw(); focusRow(Math.min(i, steps.length - 1)); } }, "×"))),
      t.tip ? h("div", { class: "hint vault-step-tip" }, t.tip) : null,
      body.length ? h("div", { class: "vault-step-grid" }, body) : null,
      why ? h("div", { class: "hint vault-step-state", role: "status" }, why) : null,
      fold);
  }

  function draw() {
    list.replaceChildren(...steps.map(row));
    empty.hidden = steps.length > 0;
    if (onChange) onChange();
  }
  function focusRow(i) {
    const r = list.children[i];
    if (!r) { add.focus(); return; }
    (r.querySelector(".vault-step-new-hl") || r.querySelector("[data-s=entry]") || r.querySelector("[data-s=type]")).focus({ preventScroll: false });
  }
  function focusIn(i, s) {
    const r = list.children[i], el = r && r.querySelector(`[data-s=${s}]`);
    if (el) el.focus({ preventScroll: true }); else focusRow(i);
  }
  draw();
  return {
    el,
    set(list_, { text = "" } = {}) {
      steps = (Array.isArray(list_) ? list_ : []).map(model);
      for (const st of steps) if (st.entry && !known(st.entry)) { st.proposed = st.entry; st.entry = ""; }
      setText(note, text || ""); note.hidden = !text;
      draw();
    },
    value() {
      return steps.map(st => {
        const t = typeOf(st.type), o = { type: st.type };
        if ((t.accepts || []).length) o.entry = (st.entry || "").trim();
        if (st.type === "sso") o.provider = st.provider || "";
        if (st.type === "email_code" || st.type === "email_link") {
          if (st.from.trim()) o.from = st.from.trim();
          if (st.to.trim()) o.to = st.to.trim();
        }
        if (st.type === "member_step") o.why = st.why.trim();
        if (st.site.trim() && st.type !== "sso" && st.type !== "member_step") o.site = st.site.trim();
        const fields = Object.fromEntries(FIELD_KEYS.filter(k => (st.fields[k] || "").trim()).map(k => [k, st.fields[k].trim()]));
        if (Object.keys(fields).length) o.fields = fields;
        if (st.check.key && st.check.value.trim()) o.check = { [st.check.key]: st.check.value.trim() };
        return o;
      });
    },
    count: () => steps.length,
    focus() {
      const i = Math.max(0, [...list.children].findIndex(r => r.classList.contains("vault-step-missing")));
      focusRow(i);
    },
    refresh() {
      [...list.children].forEach((r, i) => {
        const old = r.querySelector("[data-s=entry]"), st = steps[i];
        if (!old || !st) return;
        const fresh = picker(st);
        const v = fresh.value;
        old.replaceChildren(...fresh.childNodes);
        old.value = v;
      });
    },
  };
}

export function newEntryDialog({ kind, n, name = "", url = "", scope = "*", forBid = "", K, kinds, mailbox: MB, phone: P, usable: U, entries, mount = null }) {
  return new Promise(resolve => {
    const W = K.form || {};
    const KL = (kinds || []).find(k => k.key === kind) || { label: kind, labels: {} };
    const L = KL.labels || {};
    const mbox = kind === "mailbox", tel = kind === "phone";
    const ph = tel ? phoneForm({ P: { ...(P || {}), names: [] }, test: false }) : null;
    if (ph) { ph.set(null); ph.el.hidden = false; }
    const ML = (MB && MB.labels) || {}, presets = (MB && MB.presets) || [];
    const f = {
      name: h("input", { type: "text", autocomplete: "off", "data-n": "name", value: name }),
      url: h("input", { type: "text", autocomplete: "off", placeholder: "https://…", "data-n": "url", value: safeUrl(url) || "" }),
      username: h("input", { type: "text", autocomplete: "off", "data-n": "username" }),
      secret: h("input", { type: "password", autocomplete: "new-password", "data-n": "secret" }),
    };
    const fld = (lab, ctl, extra) => h("div", { class: "field" }, h("label", null, lab || ""), ctl, extra || null);
    const mb = mbox ? {
      preset: h("select", { "data-n": "preset" }, presets.map(p => h("option", { value: p.key }, p.label))),
      host: h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-n": "host" }),
      port: h("input", { type: "number", min: "1", max: "65535", "data-n": "port", value: "993" }),
      security: h("select", { "data-n": "security" }, h("option", { value: "tls" }, ML.security_tls || ""), h("option", { value: "starttls" }, ML.security_starttls || "")),
      authserv: h("input", { type: "text", autocomplete: "off", spellcheck: "false", "data-n": "authserv_id" }),
      how: h("div", { class: "hint vault-mb-how" }),
    } : null;
    let authBox = null;
    const usePreset = () => {
      const p = presets.find(x => x.key === mb.preset.value);
      if (!p) return;
      mb.host.value = p.host || ""; mb.port.value = String(p.port || 993); mb.security.value = p.security || "tls"; mb.authserv.value = p.authserv_id || "";
      mb.how.replaceChildren(...(p.how ? [p.how, ...(p.link && safeUrl(p.link) ? [" ", h("a", { href: safeUrl(p.link), target: "_blank", rel: "noopener noreferrer" }, "↗")] : [])] : []));
      if (authBox) authBox.hidden = p.key !== "other";
    };
    const ids = Array.isArray(scope) ? scope.map(String) : [];
    const start = mbox || tel ? (forBid ? [forBid] : ids) : ids;
    const all = h("input", { type: "checkbox", "data-n": "scope-all", checked: !mbox && !tel && !ids.length });
    const boxes = ((U && U.options) || []).map(o => ({ id: o.id, box: h("input", { type: "checkbox", "data-n": "scope", value: o.id, checked: start.includes(o.id) }), o }));
    const bizList = h("div", { class: "vault-scope-list" }, boxes.map(x => h("label", { class: "vault-check" }, x.box, h("span", null, x.o.label))));
    const allWarn = mbox ? h("div", { class: "hint vault-all-warn", "data-n": "all-warn" }, h("span", { class: "gold" }, (MB && MB.scope_all_warn) || "")) : null;
    const syncAll = () => { bizList.hidden = all.checked; if (allWarn) allWarn.hidden = !all.checked; };
    all.addEventListener("change", syncAll); syncAll();
    const scopeBox = h("fieldset", { class: "field vault-scope" }, h("legend", null, W.usable || (U && U.label) || ""),
      h("label", { class: "vault-check" }, all, h("span", null, (U && U.all) || "")), allWarn, bizList);
    let done = false;
    const finish = v => { if (!done) { done = true; resolve(v); } };
    const save = h("button", { class: "btn primary", type: "button", "data-n": "save", onclick: busy(async () => {
      const sc = all.checked ? "*" : boxes.filter(x => x.box.checked).map(x => x.id);
      if (Array.isArray(sc) && !sc.length) { toast((U && U.none) || (MB && MB.scope_none) || "", "info"); return; }
      const body = { name: f.name.value.trim(), kind, username: f.username.value, secret: f.secret.value, url: mbox || tel ? "" : f.url.value.trim(),
        notes: "", scope: sc };
      if (tel) body.spec = ph.spec();
      if (mbox) body.spec = { source: "imap", host: mb.host.value.trim(), port: mb.port.value.trim() || 993, security: mb.security.value, folder: "INBOX", authserv_id: mb.authserv.value.trim() };
      const r = await api("vault", { body });
      const e = { name: r.name, kind: r.kind, username: r.username || "", url: r.url || "", scope: r.scope, has_secret: !!r.has_secret,
        answers_to: r.answers_to || [], origin: r.origin || "", spec: r.spec || {}, site: hostOf(r.url) };
      const at = entries.findIndex(x => x.name === e.name);
      if (at >= 0) entries[at] = { ...entries[at], ...e }; else entries.push(e);
      if (r.said) toast(r.said, "success");
      finish(e); close();
    }) }, W.save || "");
    const cancel = h("button", { class: "btn ghost", type: "button", "data-n": "cancel", onclick: () => close() }, W.cancel || "");
    const content = h("div", { class: "vault-newentry", "data-kind": kind },
      h("h3", null, fmt(W.modal_title, { kind: KL.label || kind, n })),
      W.modal_hint && !mount ? h("p", { class: "hint" }, W.modal_hint) : null,
      fld(W.name, f.name),
      mbox || tel ? null : fld(L.url || "URL", f.url),
      mbox ? fld(ML.preset, mb.preset, mb.how) : null,
      mbox ? fld(ML.server, mb.host) : null,
      mbox ? h("div", { class: "grid g2" }, fld(ML.port, mb.port), fld(ML.security, mb.security)) : null,
      mbox ? (authBox = fld(ML.authserv_id, mb.authserv)) : null,
      kind === "totp" ? null : fld(L.username, f.username, tel ? h("div", { class: "hint" }, ((P && P.labels) || {}).number_tip || "") : null),
      tel ? ph.el : fld(L.secret, f.secret),
      scopeBox,
      h("div", { class: "mfoot" }, cancel, save));
    if (mbox) { mb.preset.addEventListener("change", usePreset); usePreset(); }
    let close;
    if (mount) {
      if (typeof mount._cancel === "function") mount._cancel();
      close = () => { if (mount._cancel === close) { mount._cancel = null; mount.replaceChildren(); mount.hidden = true; } finish(null); };
      mount._cancel = close;
      mount.replaceChildren(content);
      mount.hidden = false;
      try { mount.scrollIntoView({ block: "nearest" }); } catch {  }
      f.name.focus({ preventScroll: true });
    } else close = modal(content, { onClose: () => finish(null) });
  });
}

const POLL_MS = 1200;
const TONE = { ok: "pos", failed: "gold", new_step: "gold", lost: "gold", member: "muted", untested: "muted", blocked: "muted" };
export function testPanel({ W, onDone = null }) {
  W = W || {};
  let entry = null, run = null, timer = 0, told = null;
  const sel = h("select", { "data-v": "business", "aria-label": W.verify_for || "" });
  const btn = h("button", { class: "btn sm", type: "button", "data-v": "test", tip: W.verify_test_tip || "" }, W.verify_button || "");
  const pick = h("div", { class: "field vault-verify-pick" }, h("label", null, W.verify_for || ""), h("div", { class: "vault-verify-row" }, sel, btn));
  const none = h("div", { class: "hint gold", "data-v": "none" }, W.verify_none_ready || "");
  const saved = h("div", { class: "hint", "data-v": "saved-only", hidden: true }, W.verify_saved_only || "");
  const note = h("div", { class: "hint", "data-v": "note" }, W.verify_fresh_note || "");
  const head = h("div", { class: "vault-verify-head", role: "status", "aria-live": "polite", "data-v": "head" });
  const list = h("ol", { class: "vault-verify-steps", "data-v": "steps" });
  const out = h("div", { class: "vault-verify-out", "data-v": "out", hidden: true }, head, list);
  const el = h("div", { class: "vault-verify", "data-v": "panel", hidden: true }, pick, saved, note, out);
  const ready = () => ((entry && entry.verify && entry.verify.ready) || []);
  const label = () => {
    const o = ready().find(x => x.id === sel.value);
    setText(btn, (o && o.cloud ? W.verify_button_cloud : W.verify_button) || "");
  };
  sel.addEventListener("change", label);

  function draw(r) {
    const st = r.status || "";
    head.className = "vault-verify-head " + (r.running ? "muted" : (TONE[st] || ""));
    setText(head, r.running ? (W.verify_running || "") : (r.words || r.label || ""));
    const steps = Array.isArray(r.steps) ? r.steps : [];
    const rows = steps.map(s => {
      const what = s.state === "ok" ? (W.progress_ok || "ok") : (s.words || s.error || s.state || "");
      const edit = s.edit && safeUrl(s.edit, { hash: true });
      return h("li", { class: "small " + (TONE[s.state] || ""), "data-state": s.state || "" },
        fmt(W.progress_step, { n: s.n, entry: s.entry || "", what }),
        edit ? [" ", h("a", { href: edit }, "→")] : null);
    });
    if (r.running) rows.push(h("li", { class: "small muted", "data-state": "running" }, fmt(W.progress_running, { n: steps.length + 1 })));
    list.replaceChildren(...rows);
    out.hidden = false;
    btn.disabled = !!r.running || !ready().length;
  }

  async function follow(id) {
    run = id;
    clearTimeout(timer);
    let r;
    try { r = await api(`signin-runs/${encodeURIComponent(id)}`); }
    catch (e) { if (run === id) { setText(head, String((e && e.message) || "")); out.hidden = false; btn.disabled = false; } return null; }
    if (run !== id) return null;
    draw(r);
    if (r.running && el.isConnected) timer = setTimeout(() => follow(id), POLL_MS);
    else if (!r.running && onDone && told !== id) { told = id; try { onDone(r); } catch {  } }
    return r;
  }

  async function start(bid) {
    if (!entry) return null;
    const b = bid || sel.value;
    if (!b) return null;
    if ([...sel.options].some(o => o.value === b)) { sel.value = b; label(); }
    btn.disabled = true;
    list.replaceChildren();
    head.className = "vault-verify-head muted"; setText(head, W.verify_running || ""); out.hidden = false;
    try {
      const r = await api(`vault/${encodeURIComponent(entry.name)}/verify`, { body: { business: b } });
      return await follow(r.run);
    } catch (e) {
      head.className = "vault-verify-head gold"; setText(head, String((e && e.message) || ""));
      btn.disabled = !ready().length;
      return null;
    }
  }
  btn.addEventListener("click", () => start());

  return {
    el,
    show(e, { forBid = "", dirty = false } = {}) {
      clearTimeout(timer); run = null;
      entry = e && e.kind === "signin" ? e : null;
      el.hidden = !entry;
      saved.hidden = !(entry && dirty);
      out.hidden = true; list.replaceChildren(); setText(head, "");
      if (!entry) { none.remove(); return; }
      const rs = ready();
      sel.replaceChildren(...rs.map(o => h("option", { value: o.id }, o.label)));
      sel.value = rs.some(o => o.id === forBid) ? forBid : (rs[0] || {}).id || "";
      pick.hidden = !rs.length;
      if (rs.length) none.remove(); else if (!none.isConnected) pick.after(none);
      btn.disabled = !rs.length;
      label();
      const v = entry.verify || {};
      if (v.run) follow(v.run);
    },
    start, follow,
    entry: () => entry,
    focus() { el.scrollIntoView({ block: "center" }); if (!pick.hidden) sel.focus({ preventScroll: true }); },
    dirty(on) { saved.hidden = !(entry && on); },
  };
}
