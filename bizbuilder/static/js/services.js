import { api, h, toast, busy, failed, modal, confirmAction, PAGE, stale, when, ago, safeUrl } from "./core.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/services.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/services.css" }));
}

const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));

let W0 = {};

function blankTab() {
  let tab = null;
  try { tab = window.open("about:blank", "_blank"); if (tab) tab.opener = null; } catch { tab = null; }
  return tab;
}

function after(r, tab = null) {
  const url = r && r.confirm && safeUrl(r.confirm.url);
  let opened = false;
  if (tab && url) { try { tab.location.replace(url); opened = true; } catch { opened = false; } }
  else if (tab) { try { tab.close(); } catch {  } }
  if (!r) return r;
  if (url) {
    toast([opened ? (W0.confirm_link || r.said) : (W0.confirm_blocked || r.said), " ",
      h("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: "ugs-confirm-link" }, W0.confirm_open || "Confirm on HyperC", " ↗")],
      "info", 30000);
    if (r.waits) toast(r.waits, "info", 12000);
  } else if (r.said) toast(r.said, r.status === "confirm" ? "info" : r.kept ? "warn" : "success", r.status === "confirm" || r.kept ? 12000 : 5000);
  return r;
}

async function confirming(path, body) {
  const tab = blankTab();
  let r;
  try { r = await api(path, { body }); } catch (e) { if (tab) { try { tab.close(); } catch {  } } throw e; }
  return after(r, tab);
}

function profileRefused(e) {
  const det = e && e.body && e.body.detail;
  if (!det || det.code !== "profile_required") return false;
  const url = safeUrl(det.profile_url);
  toast([det.message, url ? [" ", h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, W0.profile_edit || "Edit on HyperC", " ↗")] : null], "warn", 30000);
  return true;
}

const field = (label, input, hint) => h("div", { class: "field" }, h("label", null, label), input, hint ? h("div", { class: "hint" }, hint) : null);

export async function renderServices(main) {
  const nav = PAGE.nav;
  stylesheet();
  const box = h("div", { class: "ugs-page" });
  main.appendChild(box);
  const v = await api("ugs");
  if (stale(nav)) return;
  draw(box, v, nav);
}

async function reload(box, nav) {
  try {
    const v = await api("ugs");
    if (!stale(nav) && box.isConnected) draw(box, v, nav);
  } catch (e) { failed(e); }
}

function draw(box, v, nav) {
  const W = v.words || {};
  W0 = W;
  const redraw = () => reload(box, nav);
  const used = h("div", { class: "ugs-used" });
  put(box,
    h("div", { class: "pagehead" }, h("div", { class: "grow" }, h("h1", null, W.title), h("p", { class: "sub" }, W.sub))),
    v.hub && v.hub.line ? h("div", { class: "banner info" }, h("div", null, v.hub.line)) : null,
    v.hub && v.hub.ok && v.hub.trust_line && v.services.some(s => s.published) ? h("div", { class: "banner info ugs-trustline" }, h("div", null, v.hub.trust_line)) : null,
    v.sandbox && v.sandbox.mode !== "jail" ? h("div", { class: "banner " + (v.sandbox.mode === "refused" ? "error" : "warn") }, h("div", null, v.sandbox.line)) : null,
    profileBox(v),
    h("section", { class: "ugs-sec", "aria-label": W.mine }, h("h2", null, W.mine),
      v.services.length ? v.services.map(s => serviceCard(s, v, redraw)) : h("p", { class: "muted" }, W.none)),
    createSection(v, redraw),
    availableSection(v),
    v.member ? groupsSection(v) : null,
    used);
  try {
    if (typeof window !== "undefined" && typeof window.ugsUsed === "function") Promise.resolve(window.ugsUsed(used)).catch(e => console.warn("ugsUsed", e));
  } catch (e) { console.warn("ugsUsed", e); }
}

function profileBox(v) {
  const p = v.profile;
  if (!p) return null;
  return h("div", { class: "card ugs-profile " + p.state, "data-state": p.state },
    h("div", { class: "row" }, h("h3", { class: "grow" }, p.title),
      safeUrl(p.url) ? h("a", { class: "btn sm ghost", href: safeUrl(p.url), target: "_blank", rel: "noopener noreferrer" }, p.view, " ↗") : null,
      safeUrl(p.edit_url) ? h("a", { class: "btn sm" + (p.state === "missing" ? " primary" : ""), href: safeUrl(p.edit_url), target: "_blank", rel: "noopener noreferrer" }, p.edit, " ↗") : null),
    h("p", { class: "small " + (p.state === "missing" ? "" : "dim") }, p.line));
}


function pricingLine(p) {
  if (!p) return h("span", { class: "muted" }, "prices not valid in service.json");
  if (p.free) return h("span", null, "free");
  return h("span", null, `${p.per_call} credits per call`, p.meters.length ? ` + ${p.meters.map(m => `${m.price} per ${m.unit || m.name}${m.async ? " (later)" : ""}`).join(", ")}` : "",
    h("span", { class: "muted" }, ` — ${p.max_charge_words}`));
}

function listingRows(s) {
  const rows = [];
  for (const [id, hub] of Object.entries(s.hub || {})) {
    rows.push(h("div", { class: "ugs-id" }, h("code", null, id), " ", h("span", { class: "chip" }, hub.status || "—"),
      hub.successor_id ? h("span", { class: "muted" }, ` → ${hub.successor_id}`) : null,
      (hub.listings || []).map(l => h("span", { class: "chip ugs-listing " + (l.status || ""), tip: l.note || null },
        `${l.scope === "public" ? "public" : (l.group || l.scope)}: ${l.status}`, l.changed ? " · changed since approval" : ""))));
  }
  return rows;
}

function serviceCard(s, v, redraw) {
  const W = v.words || {};
  const local = s.local;
  const act = (op, extra) => busy(async () => { after(await api(`ugs/${local}/${op}`, { body: extra || {} })); redraw(); });
  const member = v.member;
  const b = s.builder || {};
  return h("div", { class: "card ugs-card", "data-local": local },
    h("div", { class: "row" }, h("h3", { class: "grow" }, s.name, " ", h("span", { class: "muted small" }, local)),
      h("span", { class: "chip ugs-state " + s.state, tip: s.state_tip }, s.state_words)),
    s.summary ? h("p", { class: "dim" }, s.summary) : null,
    h("div", { class: "small" }, "ids: ", s.ids.map(i => h("code", { style: { marginRight: ".4rem" } }, i)), s.version ? ` · v${s.version}` : ""),
    h("div", { class: "small" }, "Price: ", pricingLine(s.price_proposal ? s.price_proposal.now : s.pricing)),
    h("div", { class: "small muted" }, "Each call tells it: ", s.receives.join(", ")),
    s.published ? listingRows(s) : h("div", { class: "small muted" }, W.not_published),
    s.published ? trustLine(s, W) : null,
    healthBlock(s, W, member, redraw),
    (s.pending || []).map(p => h("div", { class: "banner info ugs-pending" }, h("div", null, (W.pending_line || "{id} waits for your confirmation on HyperC.").replace("{id}", p.id),
      safeUrl(p.url) ? [" ", h("a", { href: safeUrl(p.url), target: "_blank", rel: "noopener noreferrer" }, W.confirm_open, " ↗")] : null))),
    priceProposalBlock(s, W, member, redraw),
    checksBlock(s, W, member, redraw),
    vaultBlock(s, W, member, redraw),
    settingsBlock(s, W, member, redraw),
    s.last_error ? h("div", { class: "banner warn" }, h("div", null, s.last_error)) : null,
    (s.problems || []).length ? h("div", { class: "banner error" }, h("div", null, "service.json: ", s.problems.join("; "))) : null,
    (s.warnings || []).map(w => h("div", { class: "banner info" }, h("div", null, w))),
    h("div", { class: "row ugs-actions" },
      s.state === "running" || s.state === "starting"
        ? [h("button", { class: "btn sm", onclick: act("restart") }, "Restart"), h("button", { class: "btn sm", onclick: act("stop") }, "Stop")]
        : h("button", { class: "btn sm primary", onclick: act("start") }, "Start"),
      h("button", { class: "btn sm", onclick: () => openLogs(local) }, "Logs"),
      h("button", { class: "btn sm", onclick: () => openTest(local) }, "Test"),
      member ? (s.panels || []).map(p => h("button", { class: "btn sm", onclick: () => openPanel(local, p) }, p.title)) : null),
    member ? h("div", { class: "row ugs-actions" },
      h("button", { class: "btn sm", onclick: () => openPublish(s, v, redraw) }, s.published ? "Publish again" : "Publish"),
      s.published ? [
        h("button", { class: "btn sm", onclick: () => openListing(s, v, redraw) }, "List in a group / public"),
        h("button", { class: "btn sm", onclick: () => openPrice(s, redraw) }, "Change price"),
        h("button", { class: "btn sm", onclick: () => openUsage(local) }, "Callers & earnings"),
        h("button", { class: "btn sm", onclick: () => openBlock(s, redraw) }, "Block"),
        h("button", { class: "btn sm", onclick: () => openRefund("") }, "Refund"),
        h("button", { class: "btn sm danger", onclick: busy(async () => {
          if (await confirmAction({ title: `Retire ${s.ids[0]}?`, text: "It accepts no new calls; later charges of earlier calls still arrive for a while.", okText: "Retire", danger: true, steer: false }))
            { after(await api(`ugs/${local}/retire`, { body: {} })); redraw(); } }) }, "Retire")] : null) : null,
    member ? builderBlock(s, redraw) : null);
}

function trustLine(s, W) {
  const page = safeUrl(s.page_url), reviews = safeUrl(s.reviews_url) || page;
  if (!page && !s.rating_words) return null;
  return h("div", { class: "small ugs-trust" },
    s.rating_words ? (reviews ? h("a", { class: "ugs-rating", href: reviews, target: "_blank", rel: "noopener noreferrer" }, s.rating_words) : h("span", { class: "ugs-rating" }, s.rating_words)) : null,
    page ? [s.rating_words ? " · " : null, h("a", { class: "ugs-pubpage", href: page, target: "_blank", rel: "noopener noreferrer" }, W.public_page || "Public page", " ↗")] : null);
}

function healthBlock(s, W, member, redraw) {
  const hh = s.health || {}, hub = hh.hub, here = hh.here || {}, cf = hh.confirm;
  if (!hub && !here.words && !hh.calm && !cf) return null;
  const failing = here.fail_since && s.enabled;
  return h("div", { class: "small ugs-health" + (failing ? " failing" : "") },
    h("b", null, (W.health_title || "Health"), ": "),
    hub ? h("span", { class: "chip ugs-hstate " + hub.state, "data-state": hub.state, tip: hub.tip || null }, hub.words) : null,
    hub && hub.uptime ? h("span", { class: "muted ugs-uptime" }, " ", hub.uptime) : null,
    here.words ? h("span", { class: "ugs-here" + (failing ? " neg" : " muted") }, hub ? " · " : "", here.words, failing ? ` · ${ago(here.fail_since)}` : "") : null,
    cf ? h("div", { class: "banner info ugs-hconfirm" }, h("div", null, cf.words,
      safeUrl(cf.url) ? [" ", h("a", { href: safeUrl(cf.url), target: "_blank", rel: "noopener noreferrer", class: "ugs-confirm-link" }, W.confirm_open || "Confirm on HyperC", " ↗")] : null,
      member && cf.expired ? [" ", h("button", { class: "btn sm ugs-hrenew", tip: W.health_confirm_renew_tip || null,
        onclick: busy(async () => { await confirming(`ugs/${s.local}/health-confirm`, {}); redraw(); }) }, W.health_confirm_renew || "Get a new link")] : null)) : null,
    hh.calm ? h("div", { class: "muted ugs-calm" }, hh.calm) : null);
}

function checksBlock(s, W, member, redraw) {
  const checks = s.publish_checks || [];
  const missing = checks.filter(c => !c.ok);
  if (!missing.length && !s.text_differs) return null;
  const b = s.builder || {};
  return h("div", { class: "ugs-checks small" + (missing.length ? " todo" : "") },
    missing.length ? [
      h("b", null, s.published ? W.checks_after : W.checks_before), h("div", { class: "muted" }, W.checks_help),
      h("ul", { class: "ugs-checklist" }, checks.map(c => h("li", { class: c.ok ? "ok" : "no", "data-check": c.key }, h("span", { class: "ugs-mark", "aria-hidden": "true" }, c.ok ? "✓" : "✗"), " ", c.text)))] : null,
    s.text_differs ? h("div", { class: "muted ugs-differs" }, W.sync_text_tip, s.sync_warn ? h("div", { class: "ugs-syncwarn" }, s.sync_warn) : null) : null,
    member ? h("div", { class: "row" },
      missing.length && !b.live ? h("button", { class: "btn sm" + (s.published ? "" : " primary"), disabled: b.checking || null,
        onclick: busy(async () => { after(await api(`ugs/${s.local}/describe`, { body: {} })); redraw(); }) }, W.describe) : null,
      s.published && s.text_differs ? h("button", { class: "btn sm primary", tip: s.sync_warn ? `${W.sync_text_tip}. ${s.sync_warn}` : W.sync_text_tip,
        onclick: busy(async () => {
          if (s.sync_warn && !(await confirmAction({ title: W.sync_confirm_title || W.sync_text, text: s.sync_warn, okText: W.sync_text, steer: false }))) return;
          try { await confirming(`ugs/${s.local}/sync-text`, {}); } catch (e) { if (!profileRefused(e)) throw e; }
          redraw(); }) }, W.sync_text) : null) : null);
}

function vaultBlock(s, W, member, redraw) {
  const v = s.vault || [];
  const approved = Object.keys(s.vault_approved || {});
  if (!v.length && !approved.length) return null;
  const never = b => b.problem === "vault_code" || b.problem === "vault_mailbox" || b.problem === "vault_signin" || b.problem === "vault_phone" || b.problem === "vault_connection" || b.problem === "vault_sso" || b.problem === "vault_shared";
  const open = v.some(b => !b.approved && !never(b));
  const pairs = want => Object.fromEntries(v.filter(b => !!b.waiting === want && !never(b)).map(b => [b.env, b.name]));
  const post = (bindings, waiting, add) => busy(async () => { after(await api(`ugs/${s.local}/vault-bindings`, { body: { bindings, waiting, add } })); redraw(); });
  return h("div", { class: "ugs-vault small" }, h("b", null, W.vault_title, ": "),
    v.map(b => h("span", { class: "chip " + (b.approved && !b.problem ? "ok" : "warn") },
      `${b.env} ← ${b.name} · ${b.problem ? ((W.vault_chip || {})[b.problem] || b.problem) : b.approved ? W.vault_ok : W.vault_waiting}`,
      b.waiting ? ` · ${W.vault_for_change || "for the builder's change"}` : "")),
    h("div", { class: "muted" }, W.vault_help),
    member ? h("div", { class: "row" },
      open ? h("button", { class: "btn sm primary", onclick: post(pairs(false), pairs(true), true) }, W.vault_approve) : null,
      approved.length || v.some(b => b.waiting && b.approved) ? h("button", { class: "btn sm ghost", onclick: post({}, {}, false) }, W.vault_revoke) : null) : null);
}

function settingsBlock(s, W, member, redraw) {
  const fields = s.settings || [];
  if (!fields.length) return null;
  const inputs = {};
  const shown = (f, v) => f.type === "boolean" ? (v ? "on" : "off") : `${v === "" ? "(empty)" : v}${f.unit && f.type !== "text" ? " " + f.unit : ""}`;
  const input = f => {
    let el;
    if (f.type === "boolean") el = h("input", { type: "checkbox", checked: !!f.value });
    else if (f.type === "choice") { el = h("select", null, (f.options || []).map(o => h("option", { value: o }, o))); el.value = f.value; }
    else if (f.type === "text") el = (f.max_length || 0) > 120 ? h("textarea", { rows: 2, maxlength: f.max_length }) : h("input", { type: "text", maxlength: f.max_length });
    else el = h("input", { type: "number", inputmode: f.type === "integer" ? "numeric" : "decimal", step: f.type === "integer" ? "1" : "any", min: f.min ?? null, max: f.max ?? null });
    if (f.type !== "boolean" && f.type !== "choice") el.value = String(f.value ?? "");
    el.setAttribute("data-setting", f.key);
    el.setAttribute("aria-label", f.title);
    if (!member) el.disabled = true;
    inputs[f.key] = el;
    return el;
  };
  const read = f => {
    const el = inputs[f.key];
    if (f.type === "boolean") return el.checked;
    if (f.type === "integer" || f.type === "number") return el.value.trim() === "" ? "" : Number(el.value);
    return el.value;
  };
  const hint = f => h("div", { class: "hint" }, f.help ? f.help + " " : "", (W.settings_default || "default: {value}").replace("{value}", shown(f, f.default)),
    f.type === "integer" || f.type === "number" ? [f.min !== null && f.min !== undefined ? ` · min ${f.min}` : "", f.max !== null && f.max !== undefined ? ` · max ${f.max}` : ""] : null);
  const row = f => f.type === "boolean"
    ? h("div", { class: "field ugs-setting bool" }, h("label", null, input(f), " ", f.title), hint(f))
    : h("div", { class: "field ugs-setting" }, h("label", null, f.title, f.unit ? h("span", { class: "muted" }, ` (${f.unit})`) : null), input(f), hint(f));
  const groups = [];
  for (const f of fields) {
    let g = groups.find(x => x.name === (f.group || ""));
    if (!g) groups.push(g = { name: f.group || "", fields: [] });
    g.fields.push(f);
  }
  const save = values => busy(async () => { after(await api(`ugs/${s.local}/settings`, { body: { values: values() } })); redraw(); });
  const changed = fields.some(f => f.set);
  return h("details", { class: "ugs-settings", open: changed || null },
    h("summary", null, W.settings_title || "Settings", h("span", { class: "muted small" }, " — ", fields.slice(0, 3).map(f => `${f.title}: ${shown(f, f.value)}`).join(" · "), fields.length > 3 ? " …" : "")),
    h("div", { class: "small muted" }, W.settings_help),
    groups.map(g => [g.name ? h("div", { class: "ugs-setting-group" }, g.name) : null, g.fields.map(row)]),
    member ? h("div", { class: "row" },
      h("button", { class: "btn sm primary", onclick: save(() => Object.fromEntries(fields.map(f => [f.key, read(f)]))) }, W.settings_save || "Save settings"),
      changed ? h("button", { class: "btn sm ghost", onclick: save(() => Object.fromEntries(fields.map(f => [f.key, null]))) }, W.settings_reset || "Back to the defaults") : null) : null);
}

function builderBlock(s, redraw) {
  const b = s.builder || {};
  const local = s.local;
  const ta = h("textarea", { rows: 2, placeholder: "What should change? e.g. add a /stock endpoint that…", "data-draft": `ugs:${local}:modify` });
  const last = b.last || {};
  return h("details", { class: "ugs-builder", open: b.live || last.needs_you || null },
    h("summary", null, "Modify with your agent", b.live ? " — working…" : last.needs_you ? " — waits for you" : ""),
    b.live ? h("div", { class: "row" }, h("span", { class: "grow small" }, "The builder works on this service."),
      h("button", { class: "btn sm", onclick: () => openBuilderLog(local) }, "Follow it"),
      h("button", { class: "btn sm danger", onclick: busy(async () => { after(await api(`ugs/builder/${local}`, { method: "DELETE" })); redraw(); }) }, "Stop"))
      : h("div", null, ta, b.checking ? h("div", { class: "small muted" }, W0.checking) : null, h("div", { class: "row" },
        h("button", { class: "btn sm primary", disabled: b.checking || null, onclick: busy(async () => { after(await api("ugs/builder", { body: { local, prompt: ta.value } })); ta.value = ""; redraw(); }) }, "Ask the builder"))),
    last.request ? h("div", { class: "small" }, h("b", null, "Last change: "), last.request,
      last.result ? h("span", { class: "chip " + (last.needs_you ? "warn" : ""), "data-result": last.result }, last.result_words || last.result) : null,
      last.ended ? h("span", { class: "muted" }, ` · ${ago(last.ended)}`) : null,
      last.result === "needs_you" && last.todo ? h("div", { class: "banner warn ugs-needs" }, h("div", null, "Its change is set aside and waits for you: ", last.todo, ". The service stays on the code before; the app applies and checks the change once that is done.")) : null,
      last.summary ? h("div", { class: last.asks ? "banner warn ugs-asks" : "ugs-says" }, h("div", null, h("b", null, last.asks ? (last.asked || "The builder asks you") : "The builder", ": "), last.summary)) : null,
      last.why && !(last.result === "needs_you" && last.todo) ? h("div", { class: "muted" }, last.why) : null,
      last.diff ? h("pre", { class: "ugs-diff" }, last.diff) : null,
      b.run ? h("button", { class: "btn sm ghost", onclick: () => openBuilderLog(local) }, "Its console") : null) : null,
    b.undo ? h("div", { class: "row small" }, h("span", { class: "grow" }, b.undo.waiting ? "Undo would drop: " : "Undo would revert: ", h("code", null, b.undo.message)),
      h("button", { class: "btn sm", onclick: busy(async () => {
        if (await confirmAction(b.undo.waiting
          ? { title: "Drop the change that waits?", text: "The builder's change is not applied. The service stays as it is.", okText: "Drop it", steer: false }
          : { title: "Undo last change?", text: "The service goes back to the code before it and restarts. Its data stays.", okText: "Undo", steer: false }))
          { after(await api(`ugs/${local}/undo`, { body: { sha: b.undo.sha } })); redraw(); } }) }, b.undo.waiting ? "Drop this change" : "Undo last change")) : null,
    b.git_line ? h("div", { class: "small muted" }, b.git_line) : null);
}


async function openLogs(local) {
  try {
    const r = await api(`ugs/${local}/logs?n=400`);
    modal(h("div", null, h("h2", null, `Logs — ${local}`), h("pre", { class: "ugs-log" }, r.text || "(empty)")), { wide: true });
  } catch (e) { failed(e); }
}

function result(r) {
  const body = r.json !== undefined ? JSON.stringify(r.json, null, 2) : (r.text || "");
  return h("div", null, h("div", { class: "small" }, `HTTP ${r.status}`, r.usage ? ` · usage ${r.usage}` : ""), h("pre", { class: "ugs-log" }, body));
}

function openTest(local) {
  const method = h("select", null, ["GET", "POST", "PUT", "PATCH", "DELETE"].map(m => h("option", { value: m }, m)));
  const path = h("input", { type: "text", value: "/health" });
  const json = h("textarea", { rows: 4, placeholder: '{"optional": "JSON body"}' });
  const out = h("div");
  const asOwner = h("input", { type: "checkbox", checked: true });
  modal(h("div", null, h("h2", null, `Test ${local}`),
    h("p", { class: "dim small" }, "A call signed like the group proxy's, straight to the service here — nothing is charged."),
    h("div", { class: "row" }, method, h("div", { class: "grow" }, path)), field("Body (JSON, optional)", json),
    h("label", { class: "small" }, asOwner, " as you (the owner) — off: as a test caller"),
    h("div", { class: "mfoot" }, h("button", { class: "btn primary", onclick: busy(async () => {
      let body;
      try { body = json.value.trim() ? JSON.parse(json.value) : undefined; } catch { toast("The body is not JSON", "error"); return; }
      const r = await api(`ugs/${local}/test`, { body: { method: method.value, path: path.value, json: body, as_owner: asOwner.checked } });
      put(out, result(r));
    }) }, "Send")), out), { wide: true });
}

async function openPanel(local, p) {
  try {
    const r = await api(`ugs/${local}/panel/${p.i}`);
    const rows = r.json && Array.isArray(r.json.rows) ? r.json.rows : Array.isArray(r.json) ? r.json : null;
    let content;
    if (p.kind === "form" && r.json && typeof r.json === "object") {
      const ta = h("textarea", { rows: 12 }, JSON.stringify(r.json, null, 2));
      content = h("div", null, ta, h("div", { class: "mfoot" }, h("button", { class: "btn primary", onclick: busy(async () => {
        let doc;
        try { doc = JSON.parse(ta.value); } catch { toast("Not JSON", "error"); return; }
        const s = await api(`ugs/${local}/panel/${p.i}`, { body: { json: doc } });
        toast(s.status < 300 ? "Saved" : `The service answered ${s.status}`, s.status < 300 ? "success" : "error");
      }) }, "Save")));
    } else if (rows && rows.length && typeof rows[0] === "object") {
      const cols = Object.keys(rows[0]);
      content = h("table", { class: "tbl" }, h("thead", null, h("tr", null, cols.map(c => h("th", null, c)))),
        h("tbody", null, rows.map(x => h("tr", null, cols.map(c => h("td", null, typeof x[c] === "object" ? JSON.stringify(x[c]) : String(x[c] ?? "")))))));
    } else content = result(r);
    modal(h("div", null, h("h2", null, `${p.title} — ${local}`), content), { wide: true });
  } catch (e) { failed(e); }
}

function openPublish(s, v, redraw) {
  const id = h("input", { type: "text", value: s.ids[0] && !s.ids[0].includes("<") ? s.ids[0] : s.proposed_id });
  const wsBox = h("div"), why = h("div");
  let ws = null;
  const prof = v.profile;
  const missing = (s.publish_checks || []).filter(c => !c.ok);
  const close = modal(h("div", null, h("h2", null, `Publish ${s.name}`),
    h("p", { class: "dim" }, "HyperC lists it for nobody yet: list it in a group (or ask for the public catalog) afterwards. Its prices are fixed under this id — a new price is a new id."),
    s.published ? h("p", { class: "small" }, W0.publish_again) : null,
    field("Service id", id, "Unique across HyperC: lower-case letters, digits and dashes."), wsBox,
    h("div", { class: "small" }, "Price: ", pricingLine(s.pricing)),
    missing.length && !s.published ? h("div", { class: "banner warn ugs-publish-checks" }, h("div", null, h("b", null, W0.checks_before), h("ul", { class: "ugs-checklist" }, missing.map(c => h("li", { class: "no" }, c.text))))) : null,
    v.consent ? h("div", { class: "banner info ugs-consent" }, h("div", null, v.consent,
      prof && safeUrl(prof.edit_url) ? [" ", h("a", { href: safeUrl(prof.edit_url), target: "_blank", rel: "noopener noreferrer" }, prof.edit || "Edit on HyperC", " ↗")] : null)) : null,
    prof && prof.state === "missing" ? h("div", { class: "banner warn ugs-profile-missing" }, h("div", null, prof.line)) : null,
    why,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, "Cancel"),
      h("button", { class: "btn primary", onclick: busy(async () => {
        try {
          await confirming(`ugs/${s.local}/publish`, { id: id.value.trim(), ...(ws ? { workspace_id: Number(ws.value) } : {}) });
        } catch (e) {
          const det = e && e.body && e.body.detail;
          if (det && det.code === "ambiguous_workspace" && Array.isArray(det.workspaces) && det.workspaces.length) {
            ws = h("select", null, det.workspaces.map(w => h("option", { value: String(w) }, `Workspace ${w}`)));
            put(wsBox, field(W0.pick_workspace || "Your workspace", ws));
            return;
          }
          if (det && det.code === "profile_required") {
            const url = safeUrl(det.profile_url) || (prof && safeUrl(prof.edit_url));
            put(why, h("div", { class: "banner warn ugs-profile-required" }, h("div", null, det.message,
              url ? [" ", h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, (prof && prof.edit) || "Edit on HyperC", " ↗")] : null)));
            return;
          }
          throw e;
        }
        close(); redraw();
      }) }, "Publish"))));
}

function openListing(s, v, redraw) {
  const groups = v.groups || [];
  const L = v.listing || {};
  const sel = groups.length ? h("select", null, h("option", { value: "public" }, L.public_option || "The public catalog"),
    groups.map(g => h("option", { value: g.value }, g.label))) : h("input", { type: "text", placeholder: "public or grp_…" });
  const close = modal(h("div", null, h("h2", null, `List ${s.ids[0]}`),
    h("p", { class: "dim" }, L.help || ""),
    v.consent ? h("p", { class: "small muted ugs-consent" }, v.consent) : null,
    field("Where", sel),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, "Cancel"),
      h("button", { class: "btn primary", onclick: busy(async () => {
        try { await confirming(`ugs/${s.local}/listings`, { scope: sel.value.trim() }); } catch (e) { if (profileRefused(e)) return; throw e; }
        close(); redraw();
      }) }, "List it"))));
}

function priceProposalBlock(s, W, member, redraw) {
  const pp = s.price_proposal;
  if (!pp) return null;
  return h("div", { class: "banner warn ugs-price-proposal" }, h("div", null,
    h("b", null, W.price_proposal_title), h("div", { class: "small" }, pp.text),
    h("div", { class: "small" }, `${W.price_proposal_new}: `, pricingLine(pp.pricing)),
    h("div", { class: "small muted" }, `${W.price_proposal_now}: `, pricingLine(pp.now)),
    (pp.words || []).map(w => h("div", { class: "small" }, w)),
    pp.problems_words ? h("div", { class: "small ugs-price-problems" }, pp.problems_words) : null,
    pp.waiting ? h("div", { class: "small" }, pp.waiting_words)
      : member ? h("div", { class: "row" },
        pp.problems_words ? null : h("button", { class: "btn sm primary", onclick: () => openPrice(s, redraw, { pricing: pp.raw, new_id: pp.new_id }) }, W.price_proposal_publish),
        h("button", { class: "btn sm ghost", onclick: busy(async () => {
          if (await confirmAction({ title: W.price_proposal_keep_title, text: W.price_proposal_keep_text, okText: W.price_proposal_keep, steer: false }))
            { after(await api(`ugs/${s.local}/keep-price`, { body: {} })); redraw(); } }) }, W.price_proposal_keep)) : null));
}

function pricingDoc(p) {
  const meters = {};
  for (const m of (p && p.meters) || []) {
    const o = { price: m.price, unit: m.unit || "" };
    if (m.async) Object.assign(o, { async: true, max_per_request: m.max_per_request, max_per_day_per_caller: m.max_per_day_per_caller });
    else o.max_per_call = m.max_per_call;
    if (m.description) o.description = m.description;
    meters[m.name] = o;
  }
  return { currency: "credits", per_call: (p && p.per_call) || "0", meters };
}

function openPrice(s, redraw, pre) {
  const want = pre || (s.price_proposal && !s.price_proposal.waiting
    ? { pricing: s.price_proposal.raw, new_id: s.price_proposal.new_id } : null);
  const id = h("input", { type: "text", value: (want && want.new_id) || s.next_id || `${s.ids[0]}-2` });
  const now = (s.hub && s.hub[s.ids[0]] && s.hub[s.ids[0]].pricing) || s.pricing;
  const pricing = h("textarea", { rows: 12 }, JSON.stringify(want && want.pricing ? want.pricing : pricingDoc(now), null, 2));
  const close = modal(h("div", null, h("h2", null, "Change price"),
    h("p", { class: "dim" }, `Prices never change under the same id: the new price is published as a new id, the listings follow (approved again when a price rose), and ${s.ids[0]} retires once they are decided.`),
    h("div", { class: "small" }, "Now: ", pricingLine(now)),
    field("New id", id), field("New pricing (credits)", pricing),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, "Cancel"),
      h("button", { class: "btn primary", onclick: busy(async () => {
        let p;
        try { p = JSON.parse(pricing.value); } catch { toast("The pricing is not JSON", "error"); return; }
        try { await confirming(`ugs/${s.local}/change-price`, { new_id: id.value.trim(), pricing: p }); }
        catch (e) { if (profileRefused(e)) return; throw e; }
        close(); redraw();
      }) }, "Publish the new price"))), { wide: true });
}

function openBlock(s, redraw) {
  const u = h("input", { type: "text", placeholder: "@username" });
  const close = modal(h("div", null, h("h2", null, `Block a caller of ${s.name}`),
    h("p", { class: "dim small" }, `On every id of it: ${s.ids.join(", ")}.`), field("Who", u),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, "Cancel"),
      h("button", { class: "btn danger", onclick: busy(async () => { after(await api(`ugs/${s.local}/blocks`, { body: { username: u.value } })); close(); redraw(); }) }, "Block"))));
}

function openRefund(prefill) {
  const rid = h("input", { type: "text", placeholder: "ugr_…", value: prefill || "" }), cr = h("input", { type: "text", placeholder: "all" }), note = h("input", { type: "text" });
  const close = modal(h("div", null, h("h2", null, "Refund a call"),
    field("The call's request id", rid, "From Callers & earnings → Recent calls, or the caller's X-HyperC-Request-Id"), field("Credits (empty: all of it)", cr), field("Note (optional)", note),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, "Cancel"),
      h("button", { class: "btn primary", onclick: busy(async () => { after(await api(`ugs/charges/${encodeURIComponent(rid.value.trim())}/refund`, { body: { credits: cr.value.trim() || null, note: note.value } })); close(); }) }, "Refund"))));
}

async function openUsage(local) {
  try {
    const u = await api(`ugs/${local}/usage`);
    modal(h("div", null, h("h2", null, `Callers & earnings — ${local}`),
      Object.entries(u).map(([id, x]) => h("div", null, h("h3", null, id),
        x.error ? h("p", { class: "muted" }, x.error) : [
          x.totals ? h("div", { class: "small" }, `calls ${x.totals.calls ?? 0} · charged ${x.totals.gross_credits ?? "0"} credits · yours after HyperC's fee ${x.totals.net_credits ?? "0"} credits`) : null,
          h("table", { class: "tbl" }, h("thead", null, h("tr", null, ["Caller", "E-mail", "Calls", "Charged", "Last seen"].map(c => h("th", null, c)))),
            h("tbody", null, (x.callers || []).map(c => h("tr", null, h("td", null, `@${c.username || c.account_id}`), h("td", null, c.email || "—"),
              h("td", null, String(c.calls ?? 0)), h("td", null, `${c.charged_credits ?? c.credits ?? "0"} credits`), h("td", null, c.last_at ? when(c.last_at) : "—"))))),
          (x.recent || []).length ? [h("h4", null, "Recent calls"),
            h("table", { class: "tbl ugs-recent" }, h("thead", null, h("tr", null, ["Request id", "Caller", "Call", "Status", "Charged", "When", ""].map(c => h("th", null, c)))),
              h("tbody", null, x.recent.map(c => h("tr", null, h("td", null, h("code", null, c.request_id || "—")), h("td", null, `@${c.username || c.account_id || "?"}`),
                h("td", null, `${c.method || ""} ${c.path || ""}`), h("td", null, String(c.status ?? "—")),
                h("td", null, `${c.credits ?? "0"} credits${c.charge_state ? ` · ${c.charge_state}` : ""}`), h("td", null, c.at ? when(c.at) : "—"),
                h("td", null, c.request_id && Number(c.units) > 0 && !["free", "void", "refunded"].includes(c.charge_state)
                  ? h("button", { class: "btn sm", onclick: () => openRefund(c.request_id) }, "Refund") : null)))))] : null]))), { wide: true });
  } catch (e) { failed(e); }
}

async function openBuilderLog(local) {
  const pre = h("pre", { class: "ugs-log" });
  const close = modal(h("div", null, h("h2", null, `The builder — ${local}`), pre), { wide: true });
  let last = 0, alive = true;
  const poll = async () => {
    if (!alive || !pre.isConnected) return;
    try {
      const r = await api(`ugs/builder/${local}?after=${last}`);
      for (const e of r.events || []) { pre.append(`[${e.kind}] ${e.text}\n`); last = Math.max(last, e.id); }
      if (r.live) setTimeout(poll, 3000);
    } catch {  }
  };
  poll();
  return close;
}


function createSection(v, redraw) {
  const W = v.words || {};
  const local = h("input", { type: "text", placeholder: "my-api", "data-draft": "ugs:new:local" });
  const ta = h("textarea", { rows: 3, placeholder: "What should the service do? e.g. a shared seller account my colleagues list items through", "data-draft": "ugs:new:prompt" });
  const tsel = h("select", null, (v.templates || []).map(t => h("option", { value: t.name }, t.title)));
  return h("section", { class: "ugs-sec", "aria-label": W.create }, h("h2", null, W.create),
    v.member ? h("div", { class: "card" }, h("h3", null, "Describe it — the builder writes it"),
      h("div", { class: "row" }, field("Name", local, "lower-case letters, digits, dashes"), field("Start from", tsel)), ta,
      h("div", { class: "row" }, h("button", { class: "btn primary", onclick: busy(async () => {
        after(await api("ugs/builder", { body: { local: local.value.trim(), prompt: ta.value, template: tsel.value } })); ta.value = ""; redraw();
      }) }, "Create with the builder"))) : null,
    h("div", { class: "grid g2" }, (v.templates || []).map(t => templateCard(t, v, redraw))));
}

function templateCard(t, v, redraw) {
  const name = h("input", { type: "text", value: t.local_name_default });
  return h("div", { class: "card ugs-template" }, h("h3", null, t.title), h("p", { class: "dim" }, t.summary),
    t.needs_vault.length ? h("div", { class: "small muted" }, "Needs in Passwords & Keys: ", t.needs_vault.join(", ")) : null,
    h("div", { class: "row" }, h("div", { class: "grow" }, name),
      h("button", { class: "btn sm", onclick: busy(async () => { after(await api(`ugs/templates/${t.name}/install`, { body: { local_name: name.value.trim() } })); redraw(); }) }, "Install here"),
      v.member ? h("button", { class: "btn sm", onclick: () => openSetup(t) }, "Set up with your agent") : null));
}

async function openSetup(t) {
  try {
    const r = await api(`ugs/setup/prompt?template=${encodeURIComponent(t.name)}`);
    const pre = h("pre", { class: "ugs-prompt" }, r.prompt);
    const how = h("p", { class: "small dim" }, (r.variants[0] || {}).how || "");
    const tabs = h("div", { class: "row" }, r.variants.map(x => h("button", { class: "btn sm", tip: x.tip, onclick: () => { pre.textContent = x.text; how.textContent = x.how; } }, x.label)));
    modal(h("div", null, h("h2", null, r.title), h("p", { class: "dim" }, r.intro), tabs, pre, how,
      r.setup_url ? h("p", { class: "small" }, h("a", { href: safeUrl(r.setup_url) || "#", target: "_blank", rel: "noopener noreferrer" }, "The setup guide ↗")) : null,
      h("p", { class: "small muted" }, r.security),
      h("div", { class: "mfoot" }, h("button", { class: "btn primary", onclick: () => { navigator.clipboard && navigator.clipboard.writeText(pre.textContent).then(() => toast("Copied", "success")); } }, "Copy"))), { wide: true });
  } catch (e) { failed(e); }
}

function availableSection(v) {
  const W = v.words || {};
  const body = h("div", null, h("button", { class: "btn sm", onclick: busy(async () => {
    const [c, sp] = await Promise.all([api("ugs/catalog"), api("ugs/spend").catch(() => null)]);
    put(body, catalogList(c, W), sp ? spendLine(sp, W) : null);
  }) }, "Show what you may call"));
  return h("section", { class: "ugs-sec", "aria-label": W.available }, h("h2", null, W.available),
    v.hub && v.hub.ok ? body : h("p", { class: "muted" }, (v.hub && v.hub.line) || ""));
}

function hubPricing(p) {
  if (!p || typeof p !== "object") return "—";
  const meters = Object.entries(p.meters || {}).map(([n, m]) => `${m.price} per ${m.unit || n}${m.async ? " (charged later)" : ""}`);
  return `${p.per_call ?? "0"} credits per call` + (meters.length ? ` + ${meters.join(", ")}` : "");
}

function ageWords(s, W) {
  const A = W.cat_age || {}, n = s.age_days;
  if (typeof n !== "number" || n < 0) return null;
  return n === 0 ? A["0"] : n === 1 ? A["1"] : (A.n || "published {n} days ago").replace("{n}", String(n));
}

function catFacts(s, W) {
  const rating = s.rating && typeof s.rating.avg === "number" && s.rating.count
    ? (W.rating || "★ {avg} ({n} review{s})").replace("{avg}", String(Math.round(s.rating.avg * 10) / 10)).replace("{n}", String(s.rating.count)).replace("{s}", s.rating.count === 1 ? "" : "s")
    : s.rating ? W.no_reviews : null;
  const up = s.health && typeof s.health.uptime_7d === "number" ? (W.cat_uptime || "up {pct} in 7 days").replace("{pct}", `${Math.round(s.health.uptime_7d * 1000) / 10}%`) : null;
  const state = s.health && s.health.state && s.health.state !== "unknown" ? ((W.health_state || {})[s.health.state] || s.health.state) : null;
  const age = ageWords(s, W);
  const reviews = safeUrl(s.reviews_url);
  const bits = [age, state, up].filter(Boolean);
  if (!rating && !bits.length) return null;
  return h("div", { class: "small ugs-catfacts" },
    rating ? (reviews ? h("a", { href: reviews, target: "_blank", rel: "noopener noreferrer" }, rating) : h("span", null, rating)) : null,
    bits.length ? h("span", { class: "muted" }, (rating ? " · " : "") + bits.join(" · ")) : null);
}

function catalogList(c, W) {
  const list = c.services || [];
  if (!list.length) return h("p", { class: "muted" }, "No group of yours lists a service yet.");
  const owner = s => {
    if (!s.owner) return null;
    const url = safeUrl(s.owner_url);
    return h("span", { class: "muted" }, " by ", url ? h("a", { class: "ugs-owner", href: url, target: "_blank", rel: "noopener noreferrer", tip: W.cat_profile || null }, s.owner) : s.owner);
  };
  return list.map(s => h("div", { class: "card ugs-cat", "data-sid": s.id },
    h("div", { class: "row" }, h("h3", { class: "grow" }, s.name || s.id), h("code", null, s.id), owner(s)),
    catFacts(s, W),
    s.summary ? h("p", { class: "dim" }, s.summary) : null,
    h("div", { class: "small" }, "Price: ", hubPricing(s.pricing), s.status && s.status !== "active" ? ` · ${s.status}` : "",
      s.successor_id ? ` → ${s.successor_id}` : ""),
    h("div", { class: "small" }, "Worst case per call: ", String(s.max_charge ?? "—"), " credits",
      s.max_async_per_day ? ` · later charges up to ${s.max_async_per_day} a day` : ""),
    (s.discloses || []).length ? h("div", { class: "small muted" }, "Each call tells its owner: ", s.discloses.join(", ")) : null,
    h("div", { class: "row small" }, safeUrl(s.page_url || s.docs_url) ? h("a", { class: "ugs-catpage", href: safeUrl(s.page_url || s.docs_url), target: "_blank", rel: "noopener noreferrer" }, s.page_url ? ((s.listed_in || []).includes("public") ? (W.public_page || "Public page") : (W.its_page || "Its page on HyperC")) : "Docs", " ↗") : null,
      safeUrl(s.openapi_url) ? h("a", { href: safeUrl(s.openapi_url), target: "_blank", rel: "noopener noreferrer" }, "OpenAPI ↗") : null)));
}

function spendLine(sp, W) {
  const lim = sp.limits || {};
  const today = sp.today ?? lim.today;
  return h("div", { class: "small" }, today !== undefined && today !== null ? `Spent today: ${today} credits. ` : "",
    lim.daily_credits !== undefined ? (W.daily_limit || "").replace("{credits}", `${lim.daily_credits} credits`) : "",
    safeUrl(sp.raise_url) ? [" ", h("a", { href: safeUrl(sp.raise_url), target: "_blank", rel: "noopener noreferrer" }, W.raise_limit, " ↗")] : null);
}

function groupsSection(v) {
  const W = v.words || {};
  const body = h("div", { class: "small muted" }, "…");
  api("groups/inbox").then(r => put(body,
    h("span", null, r.items && r.items.length ? `${r.items.length} item${r.items.length > 1 ? "s" : ""} wait for you` : (r.line || W.inbox_none)),
    safeUrl(r.url) ? [" ", h("a", { href: safeUrl(r.url), target: "_blank", rel: "noopener noreferrer" }, W.inbox_open, " ↗")] : null))
    .catch(() => put(body, ""));
  return h("section", { class: "ugs-sec", "aria-label": W.groups }, h("h2", null, W.groups), body,
    safeUrl(v.groups_url) ? h("p", { class: "small" }, h("a", { href: safeUrl(v.groups_url), target: "_blank", rel: "noopener noreferrer" }, "Your groups on HyperC ↗")) : null);
}
