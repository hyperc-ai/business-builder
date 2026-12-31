import { api, h, toast, busy, failed, modal, confirmAction, stale, safeUrl } from "./core.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/groupvault.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/groupvault.css" }));
}

const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));
const fill = (s, args) => String(s || "").replace(/\{(\w+)\}/g, (m, k) => (k in args ? args[k] : m));

function rowOf(main, name) {
  const esc = typeof CSS !== "undefined" && CSS.escape ? CSS.escape(name) : String(name).replace(/["\\]/g, "\\$&");
  const btn = main.querySelector(`button[data-edit="${esc}"]`);
  return btn ? btn.closest("tr") : null;
}

function blankTab() {
  let tab = null;
  try { tab = window.open("about:blank", "_blank"); if (tab) tab.opener = null; } catch { tab = null; }
  return tab;
}
function follow(tab, confirm) {
  const url = confirm && safeUrl(confirm.url);
  if (tab && url) tab.location.replace(url);
  else if (tab) tab.close();
  return !!(tab && url);
}

export async function decorateVault(main, data, nav) {
  if (!main || !data) return;
  stylesheet();
  let v;
  try { v = await api("group-vault"); } catch { return; }
  if (stale(nav) || !main.isConnected) return;
  const W = v.words || {};
  const entries = data.entries || [];
  for (const e of entries) {
    if (!(e.readonly || String(e.origin || "").startsWith("group:"))) continue;
    const row = rowOf(main, e.name);
    const cell = row && row.querySelector(".row");
    if (!cell) continue;
    const args = { owner: String(e.shared_by || "").replace(/^@/, "") || "?", group: e.group_name || "?" };
    put(cell, h("span", { class: "gv-badge", tip: fill(W.badge_tip, args) }, fill(W.badge, args)));
  }
  if (v.guest) return;
  const share = v.available && v.share && v.share.available ? v.share : null;
  if (share) {
    for (const e of entries) {
      if (e.readonly || String(e.origin || "").startsWith("group:") || e.kind === "code" || e.kind === "mailbox" || e.kind === "signin" || e.kind === "phone" || e.kind === "connection" || !e.has_secret || String(e.name).startsWith("__")) continue;
      const row = rowOf(main, e.name);
      const cell = row && row.querySelector(".row");
      if (!cell || cell.querySelector(".gv-share")) continue;
      cell.appendChild(h("button", { class: "btn sm ghost gv-share", tip: W.share_tip, "data-gv-share": e.name, onclick: () => openShare(main, e, v, nav) }, W.share));
    }
  }
  if (!v.offered && !(v.in || []).length) return;
  const card = h("section", { class: "card gv-card", "aria-label": W.title });
  draw(card, v, main, nav);
  const log = main.lastElementChild;
  if (log && log !== card) main.insertBefore(card, log); else main.appendChild(card);
}

function draw(card, v, main, nav) {
  const W = v.words || {};
  const again = r => { if (r && r.said) toast(r.said, "success", 8000); draw(card, r, main, nav); };
  const me = v.me;
  const reg = me ? h("div", { class: "gv-me" },
    h("div", { class: "small" }, h("b", null, W.fingerprint_label, ": "), h("code", { class: "gv-fp", tip: W.fingerprint_tip }, me.fingerprint)),
    h("div", { class: "small dim gv-reg" }, me.line),
    h("div", { class: "row gv-actions" },
      me.register ? h("button", { class: "btn sm gv-register", tip: me.register.tip, onclick: busy(async () => {
        const tab = blankTab();
        let r;
        try { r = await api("group-vault/register", { body: {} }); } catch (e) { if (tab) tab.close(); failed(e); return; }
        follow(tab, r.confirm);
        again(r);
      }) }, me.register.label) : null,
      me.confirm && safeUrl(me.confirm.url) ? h("a", { class: "small gv-confirm", href: safeUrl(me.confirm.url), target: "_blank", rel: "noopener noreferrer", tip: me.confirm.tip }, me.confirm.label) : null,
      me.sync ? h("button", { class: "btn sm ghost gv-sync", tip: me.sync.tip, onclick: busy(async () => { again(await api("group-vault/sync", { body: {} })); }) }, me.sync.label) : null)) : null;
  const outs = (v.out || []).map(o => h("li", { class: "gv-out" },
    h("div", { class: "grow" }, h("div", null, o.line), h("div", { class: "small dim" }, o.state)),
    h("div", { class: "row" },
      o.confirm && safeUrl(o.confirm.url) ? h("a", { class: "small", href: safeUrl(o.confirm.url), target: "_blank", rel: "noopener noreferrer", tip: o.confirm.tip }, o.confirm.label) : null,
      o.unshare ? h("button", { class: "btn sm danger gv-unshare", "data-gv-unshare": o.id, tip: o.unshare.tip, onclick: busy(async () => {
        if (!(await confirmAction({ title: o.unshare.title, text: o.unshare.text, okText: o.unshare.label, danger: true, steer: false }))) return;
        again(await api(`group-vault/shares/${encodeURIComponent(o.id)}`, { method: "DELETE" }));
      }) }, o.unshare.label) : null)));
  const ins = (v.in || []).map(x => h("li", { class: `gv-in gv-${x.state}` }, h("div", null, x.line), h("div", { class: "small dim" }, x.state_line)));
  const changes = (v.key_changes || []).map(c => h("li", { class: "gv-keychange" }, h("div", { class: "small gold" }, c.line),
    h("button", { class: "btn sm gv-accept", tip: c.accept.tip, onclick: busy(async () => {
      again(await api("group-vault/keys/accept", { body: { account_id: c.account_id, install_id: c.install_id } }));
    }) }, c.accept.label)));
  put(card,
    h("h3", null, W.title),
    h("p", { class: "small dim" }, W.intro),
    v.line ? h("div", { class: "banner info gv-line" }, h("div", null, v.line)) : null,
    reg,
    v.share && v.share.none ? h("p", { class: "small muted" }, v.share.none) : null,
    v.share && v.share.line ? h("p", { class: "small muted" }, v.share.line) : null,
    changes.length ? h("ul", { class: "gv-list gv-changes" }, changes) : null,
    v.available ? h("h4", null, W.out_head) : null,
    v.available ? (outs.length ? h("ul", { class: "gv-list" }, outs) : h("p", { class: "small muted" }, W.out_none)) : null,
    ins.length ? h("h4", null, W.in_head) : null,
    ins.length ? h("ul", { class: "gv-list" }, ins) : null,
    (v.keys || []).length ? h("details", { class: "gv-keys" }, h("summary", { class: "small" }, W.keys_head),
      h("p", { class: "tiny muted" }, W.keys_intro),
      h("ul", { class: "small gv-list" }, v.keys.map(k => h("li", null, h("code", null, k.line))))) : null);
}

function openShare(main, e, v, nav) {
  const W = v.words || {};
  const opts = (v.share && v.share.options) || [];
  const sel = h("select", { class: "gv-group", "aria-label": W.share_group },
    opts.map(o => h("option", { value: o.value, disabled: !!o.disabled }, o.label)));
  const first = opts.find(o => !o.disabled);
  if (first) sel.value = first.value;
  const suggested = String(e.name).replace(/[^A-Za-z0-9 ._-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64);
  const name = h("input", { type: "text", class: "gv-name", maxlength: 64, value: suggested, "aria-label": W.share_name });
  const errs = h("div", { class: "banner error gv-errs", hidden: true, role: "alert" });
  const go = h("button", { class: "btn primary gv-go", onclick: busy(async () => {
    errs.hidden = true;
    const tab = blankTab();
    let r;
    try {
      r = await api("group-vault/shares", { body: { name: e.name, group_id: sel.value, share_name: name.value } });
    } catch (err) {
      if (tab) tab.close();
      put(errs, h("div", null, String(err.message || err)));
      errs.hidden = false;
      return;
    }
    follow(tab, r.confirm);
    close();
    toast(r.said, "success", 9000);
    if (!stale(nav)) {
      const card = main.querySelector(".gv-card");
      if (card) draw(card, r, main, nav);
    }
  }) }, W.share_go);
  const close = modal(h("div", { class: "gv-dialog" },
    h("h2", null, fill(W.share_title, { name: e.name })),
    h("div", { class: "field" }, h("label", null, W.share_group), sel),
    h("div", { class: "field" }, h("label", null, W.share_name), name, h("div", { class: "hint" }, W.share_name_hint)),
    h("div", { class: "banner warn gv-warning", role: "note" }, h("div", { class: "small" }, W.share_warning)),
    errs,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, W.share_cancel), go)));
}

export async function settingsCard(main, nav) {
  if (!main) return;
  stylesheet();
  let v;
  try { v = await api("group-vault"); } catch { return; }
  if (stale(nav) || !main.isConnected || v.guest || !v.me) return;
  const W = v.words || {};
  main.appendChild(h("div", { class: "card gv-settings", id: "set-groupvault" }, h("h3", null, W.settings_title),
    h("div", { class: "small" }, h("b", null, W.fingerprint_label, ": "), h("code", { class: "gv-fp", tip: W.fingerprint_tip }, v.me.fingerprint)),
    h("div", { class: "small dim gv-reg" }, v.me.line),
    h("p", { class: "small" }, h("a", { href: "#/vault", tip: W.settings_link_tip }, W.settings_link))));
}
