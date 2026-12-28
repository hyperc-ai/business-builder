import { api, h, toast, busy, guard, failed, modal, confirmAction, setText, PAGE, stale, lifecycle, onBus, debounce, copyButton, safeUrl } from "./core.js";
import { G } from "./app.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/sharing.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/sharing.css" }));
}

const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));


const SHARED_EVERY_MS = 600000;
const SHARED_FOCUS_MS = 30000;
let sharedAt = 0, sharedBusy = false, redraw = () => {};

export function initSharing({ redrawSidebar } = {}) {
  stylesheet();
  const s = (G.boot && G.boot.sharing) || {};
  if (redrawSidebar) redraw = redrawSidebar;
  if (s.available && !document.getElementById("sharebtn")) {
    const btn = h("button", { class: "btn sm sharebtn", id: "sharebtn", "aria-label": s.button, tip: s.button_tip,
      onclick: guard(() => openShare()) },
    h("span", { class: "shareicon", "aria-hidden": "true", html: '<svg viewBox="0 0 24 24" width="16" height="16"><path d="M16 6l-4-4-4 4M12 2v13M5 12v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>' }),
    h("span", { class: "sharelabel" }, s.button));
    const bell = document.getElementById("bell");
    if (bell && bell.parentNode) bell.parentNode.insertBefore(btn, bell);
  }
  if (s.sidebar) {
    loadShared();
    setInterval(() => { if (!document.hidden) loadShared(); }, SHARED_EVERY_MS);
    const again = () => { if (!document.hidden && Date.now() - sharedAt > SHARED_FOCUS_MS) loadShared(); };
    window.addEventListener("focus", again);
    document.addEventListener("visibilitychange", again);
  }
}

export async function loadShared() {
  if (sharedBusy) return;
  sharedBusy = true;
  sharedAt = Date.now();
  try {
    const v = await api("app-access");
    if (v && v.hub && v.hub.ok) G.shared = v.shared_with_me || [];
    else if (!G.shared) G.shared = [];
  } catch { if (!G.shared) G.shared = []; }
  finally { sharedBusy = false; }
  redraw();
}


let shareOpen = false;

export async function openShare() {
  stylesheet();
  if (shareOpen) return;
  const v = await api("app-access");
  const W = v.words || {};
  const emails = h("textarea", { rows: 2, class: "sh-emails", placeholder: W.emails_placeholder, "aria-label": W.emails_label, "data-draft": "share:emails" });
  const note = h("textarea", { rows: 2, class: "sh-note", maxlength: 500, placeholder: W.note_placeholder, "aria-label": W.note_label, "data-draft": "share:note" });
  const tick = h("input", { type: "checkbox", class: "sh-tick" });
  const errs = h("div", { class: "banner error sh-errs", hidden: true, role: "alert" });
  const said = h("div", { class: "banner success sh-said", hidden: true, role: "status" });
  const lists = h("div", { class: "sh-lists" });
  const send = h("button", { class: "btn primary sh-send", disabled: true, tip: W.send_tip, onclick: busy(async () => {
    errs.hidden = true; said.hidden = true;
    try {
      const r = await api("app-access/shares", { body: { emails: emails.value, note: note.value, understood: tick.checked } });
      emails.value = ""; note.value = "";
      put(said, h("div", null, h("div", null, r.said), (r.refused || []).length ? h("ul", { class: "small sh-refused" }, r.refused.map(x => h("li", null, x))) : null));
      said.hidden = false;
      drawLists(lists, r);
    } catch (e) {
      put(errs, h("div", { class: "sh-text" }, String(e.message || e)));
      errs.hidden = false;
      errs.scrollIntoView({ block: "nearest" });
    }
  }) }, W.send);
  const invite = inviteSection(v, tick);
  const sync = () => { send.disabled = !tick.checked || !emails.value.trim(); invite.sync(); };
  tick.addEventListener("change", sync);
  emails.addEventListener("input", sync);
  const form = v.available ? h("div", { class: "sh-form" },
    h("div", { class: "field" }, h("label", null, W.emails_label), emails, h("div", { class: "hint" }, W.emails_hint)),
    h("div", { class: "field" }, h("label", null, W.note_label), note),
    h("div", { class: "banner warn sh-warning", role: "note" }, h("div", null, h("b", null, W.warning_title), h("p", { class: "small" }, W.warning),
      v.console_url ? h("a", { class: "small", href: v.console_url, target: "_blank", rel: "noopener noreferrer" }, W.console, " ↗") : null)),
    h("label", { class: "sh-check" }, tick, h("span", null, W.understood)),
    errs, said) : (v.reason ? h("div", { class: "banner info" }, h("div", null, v.reason)) : null);
  drawLists(lists, v);
  shareOpen = true;
  const close = modal(h("div", { class: "sh-dialog" },
    h("h2", null, W.title),
    h("p", { class: "small dim" }, W.intro),
    v.hub && !v.hub.ok && v.hub.line ? h("div", { class: "banner info sh-hub" }, h("div", null, v.hub.line)) : null,
    form,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, W.close), v.available ? send : null),
    invite.el, groupSection(v), lists), { onClose: () => { shareOpen = false; } });
  return close;
}

function groupSection(v) {
  const S = v.group;
  if (!S || !S.offered) return null;
  const W = S.words || {};
  const list = h("div", { class: "sh-grplist" });
  const errs = h("div", { class: "banner error sh-grp-errs", hidden: true, role: "alert" });
  const said = h("div", { class: "banner success sh-grp-said", hidden: true, role: "status" });
  const sel = h("select", { class: "sh-grp-pick", "aria-label": W.group_label },
    (S.options || []).map(o => h("option", { value: o.value, disabled: !!o.disabled }, o.label)));
  const first = (S.options || []).find(o => !o.disabled);
  if (first) sel.value = first.value;
  const note = h("input", { type: "text", class: "sh-grp-note", maxlength: 500, "aria-label": W.group_note_label });
  const tick = h("input", { type: "checkbox", class: "sh-grp-tick" });
  const send = h("button", { class: "btn sh-grp-send", disabled: true, tip: W.group_send_tip, onclick: busy(async () => {
    errs.hidden = true; said.hidden = true;
    let tab = null;
    try { tab = window.open("about:blank", "_blank"); if (tab) tab.opener = null; } catch { tab = null; }
    let r;
    try {
      r = await api("app-access/group-shares", { body: { group_id: sel.value, note: note.value, understood: tick.checked } });
    } catch (e) {
      if (tab) tab.close();
      put(errs, h("div", { class: "sh-text" }, String(e.message || e)));
      errs.hidden = false;
      return;
    }
    const url = r.confirm && safeUrl(r.confirm.url);
    if (tab && url) tab.location.replace(url); else if (tab) tab.close();
    note.value = ""; tick.checked = false; sync();
    put(said, h("div", null, h("div", null, r.said),
      url ? h("a", { class: "small", href: url, target: "_blank", rel: "noopener noreferrer", tip: r.confirm.tip }, r.confirm.label) : null));
    said.hidden = false;
    drawGroupShares(list, r.group || S);
  }) }, W.group_send);
  const sync = () => { send.disabled = !tick.checked || !sel.value || !!(sel.selectedOptions[0] || {}).disabled; };
  tick.addEventListener("change", sync);
  sel.addEventListener("change", sync);
  drawGroupShares(list, S);
  return h("section", { class: "sh-group", "aria-label": W.group_title },
    h("h3", null, W.group_title),
    h("p", { class: "small dim sh-text" }, W.group_intro),
    S.line ? h("div", { class: "banner info sh-grp-line" }, h("div", null, S.line)) : null,
    S.available ? h("div", { class: "sh-grp-form" },
      h("div", { class: "field" }, h("label", null, W.group_label), sel),
      h("div", { class: "field" }, h("label", null, W.group_note_label), note),
      h("div", { class: "banner warn sh-grp-warning", role: "note" }, h("div", { class: "small" }, W.group_warning)),
      h("label", { class: "sh-check" }, tick, h("span", null, W.group_understood)),
      h("div", { class: "row" }, send),
      errs, said) : null,
    list);
}

function drawGroupShares(box, S) {
  const W = (S && S.words) || {};
  const shares = (S && S.shares) || [];
  put(box, h("h4", null, W.group_shares_title),
    shares.length ? h("ul", { class: "sh-grpshares" }, shares.map(s => h("li", { class: "sh-grpshare" },
      h("div", { class: "sh-who" }, h("div", { class: "small" }, s.line), h("div", { class: "small muted sh-text" }, s.how)),
      s.remove ? groupRemove(box, s) : null))) : h("p", { class: "small muted" }, W.group_shares_none));
}

function groupRemove(box, s) {
  const wrap = h("div", { class: "sh-rm sh-grp-rm" });
  const ask = () => {
    const yes = h("button", { class: "btn sm danger sh-grp-rm-yes", onclick: busy(async () => {
      const r = await api(`app-access/group-shares/${encodeURIComponent(s.id)}`, { method: "DELETE" });
      toast(r.said, "success", 8000);
      drawGroupShares(box, r.group);
    }) }, s.remove.label);
    put(wrap, h("div", { class: "small sh-rm-ask", role: "alert" }, s.remove.confirm),
      h("div", { class: "row sh-rm-btns" }, h("button", { class: "btn sm ghost", onclick: () => { idle(); wrap.querySelector(".sh-grp-rmbtn")?.focus(); } }, s.remove.cancel), yes));
    yes.focus();
  };
  const idle = () => put(wrap, h("button", { class: "btn sm ghost sh-grp-rmbtn", tip: s.remove.tip, onclick: ask }, s.remove.label));
  idle();
  return wrap;
}

function inviteSection(v, tick) {
  const W = v.words || {}, inv = v.invite || {};
  const list = h("div", { class: "sh-invlist" });
  if (!inv.available && !inv.line && !(v.invite_links || []).length) return { el: null, sync: () => {} };
  const pick = (cls, o) => {
    const sel = h("select", { class: cls, "aria-label": o.label }, (o.options || []).map(x => h("option", { value: String(x.value) }, x.label)));
    sel.value = String(o.value);
    return sel;
  };
  const days = pick("sh-inv-days", inv.expires || {}), uses = pick("sh-inv-uses", inv.uses || {});
  const note = h("input", { type: "text", class: "sh-inv-note", maxlength: 500, placeholder: W.invite_note_placeholder, "aria-label": W.invite_note_label });
  const hint = h("div", { class: "hint sh-inv-hint" }, W.invite_tick_hint);
  const errs = h("div", { class: "banner error sh-inv-errs", hidden: true, role: "alert" });
  const said = h("div", { class: "banner success sh-inv-said", hidden: true, role: "status" });
  const create = h("button", { class: "btn sh-inv-create", disabled: true, tip: W.invite_create_tip, onclick: busy(async () => {
    errs.hidden = true; said.hidden = true;
    try {
      const r = await api("app-access/invite-links", { body: { expires_in_days: Number(days.value), max_uses: Number(uses.value), note: note.value, understood: tick.checked } });
      note.value = "";
      put(said, h("div", null, r.said));
      said.hidden = false;
      drawInvites(list, r);
    } catch (e) {
      put(errs, h("div", { class: "sh-text" }, String(e.message || e)));
      errs.hidden = false;
      errs.scrollIntoView({ block: "nearest" });
    }
  }) }, W.invite_create);
  drawInvites(list, v);
  const el = h("section", { class: "sh-invite", "aria-label": W.invite_title },
    h("h3", null, W.invite_title),
    h("p", { class: "small dim sh-text" }, W.invite_intro),
    inv.line ? h("div", { class: "banner info sh-inv-old" }, h("div", null, inv.line)) : null,
    inv.available ? h("div", { class: "sh-inv-form" },
      h("div", { class: "row sh-inv-opts" },
        h("div", { class: "field" }, h("label", null, (inv.expires || {}).label), days),
        h("div", { class: "field" }, h("label", null, (inv.uses || {}).label), uses)),
      h("div", { class: "field" }, h("label", null, W.invite_note_label), note),
      h("div", { class: "row sh-inv-go" }, create, hint),
      errs, said) : null,
    list);
  return { el, sync: () => { create.disabled = !tick.checked; hint.hidden = tick.checked; } };
}

function drawInvites(box, v) {
  const W = v.words || {};
  const links = v.invite_links || [];
  put(box, links.length ? h("ul", { class: "sh-invites" }, links.map(l => inviteRow(box, l, W)))
    : h("p", { class: "small muted" }, W.invite_none));
}

function inviteRow(box, l, W) {
  let field = null;
  if (l.live && l.url) {
    field = h("input", { type: "text", class: "sh-inv-url", readonly: true, value: l.url, "aria-label": W.invite_link_label, onfocus: e => e.target.select() });
  }
  return h("li", { class: `sh-inv${l.live ? "" : " dead"}` },
    field ? h("div", { class: "row sh-inv-row" }, field,
      copyButton(W.invite_copy, W.invite_copy_tip, () => l.url, { cls: "btn sm sh-inv-copy", done: W.invite_copied, select: field, failed: W.invite_copy_failed })) : null,
    h("div", { class: "sh-inv-body" },
      h("div", { class: "sh-who" }, h("div", { class: "small dim sh-inv-line" }, l.line),
        l.joined ? h("div", { class: "small sh-inv-joined sh-text" }, l.joined) : null,
        l.note ? h("div", { class: "small muted sh-text" }, l.note) : null),
      l.off ? offButton(box, l) : null));
}

function offButton(box, l) {
  const wrap = h("div", { class: "sh-rm sh-inv-off" });
  const ask = () => {
    const yes = h("button", { class: "btn sm danger sh-inv-off-yes", onclick: busy(async () => {
      const r = await api(`app-access/invite-links/${encodeURIComponent(l.id)}`, { method: "DELETE" });
      toast(r.said, "success", 8000);
      drawInvites(box, r);
    }) }, l.off.label);
    put(wrap, h("div", { class: "small sh-rm-ask", role: "alert" }, l.off.confirm),
      h("div", { class: "row sh-rm-btns" }, h("button", { class: "btn sm ghost", onclick: () => { idle(); wrap.querySelector(".sh-inv-offbtn")?.focus(); } }, l.off.cancel), yes));
    yes.focus();
  };
  const idle = () => put(wrap, h("button", { class: "btn sm ghost sh-inv-offbtn", tip: l.off.tip, onclick: ask }, l.off.label));
  idle();
  return wrap;
}

function drawLists(box, v) {
  const W = v.words || {};
  const shares = v.shares || [], visitors = v.visitors || [];
  put(box,
    h("h3", null, W.shares_title),
    shares.length ? h("ul", { class: "sh-shares" }, shares.map(s => h("li", { class: "sh-share" },
      h("div", { class: "sh-who" }, h("b", { class: "sh-email" }, s.email), h("div", { class: "small dim" }, s.line),
        s.note ? h("div", { class: "small muted sh-text" }, s.note) : null),
      removeButton(box, s)))) : h("p", { class: "small muted" }, W.shares_none),
    h("h3", null, W.visitors_title),
    visitors.length ? h("ul", { class: "small sh-visitors" }, visitors.map(x => h("li", null, x.line)))
      : h("p", { class: "small muted" }, W.visitors_none));
}

function removeButton(box, s) {
  const wrap = h("div", { class: "sh-rm" });
  const ask = () => {
    const yes = h("button", { class: "btn sm danger sh-rm-yes", onclick: busy(async () => {
      const r = await api(`app-access/shares/${encodeURIComponent(s.id)}`, { method: "DELETE" });
      toast(r.said, "success", 8000);
      drawLists(box, r);
    }) }, s.remove.label);
    put(wrap, h("div", { class: "small sh-rm-ask", role: "alert" }, s.remove.confirm),
      h("div", { class: "row sh-rm-btns" }, h("button", { class: "btn sm ghost", onclick: () => { idle(); wrap.querySelector(".sh-remove")?.focus(); } }, s.remove.cancel), yes));
    yes.focus();
  };
  const idle = () => put(wrap, h("button", { class: "btn sm ghost sh-remove", tip: s.remove.tip, onclick: ask }, s.remove.label));
  idle();
  return wrap;
}


export async function mergeCard(b) {
  stylesheet();
  const card = h("section", { class: "card sh-merge", "aria-label": "Merge" });
  const nav = PAGE.nav;
  let last = null;
  const draw = async () => {
    const v = await api(`businesses/${b.id}/merge-from`);
    if (stale(nav)) return;
    const sig = JSON.stringify(v);
    if (sig === last) return;
    last = sig;
    fillMerge(card, b, v, draw);
  };
  await draw();
  const life = lifecycle(card);
  const soon = debounce(() => { if (life.alive() && card.isConnected) draw().catch(() => {}); }, 800);
  life.on(onBus("state", ev => { if (ev.business_id === b.id && (ev.text === "market" || ev.text === "runs")) soon(); }));
  return card;
}

function fillMerge(card, b, v, draw) {
  const opts = v.options || [];
  const sel = h("select", { class: "sh-source", "aria-label": v.source_label },
    h("option", { value: "" }, v.choose), opts.map(o => h("option", { value: o.id }, o.label)));
  const line = h("div", { class: "hint sh-mline" });
  const note = h("textarea", { rows: 2, class: "sh-mnote", placeholder: v.note_placeholder, "aria-label": v.note_label, "data-draft": `merge:${b.id}` });
  const go = h("button", { class: "btn primary sh-mgo", disabled: true, tip: v.submit_tip, onclick: busy(async () => {
    const o = opts.find(x => x.id === sel.value);
    if (!o) return;
    if (!(await confirmAction({ title: v.confirm_title, text: o.confirm, okText: v.submit, steer: false }))) return;
    const r = await api(`businesses/${b.id}/merge-from`, { body: { source: o.id, note: note.value } });
    toast(r.said, "success", 8000);
    if (r.run_id) import("./console.js").then(c => c.openRun(r.run_id)).catch(() => {});
    await draw();
  }) }, v.submit);
  const sync = () => { const o = opts.find(x => x.id === sel.value); setText(line, o ? o.line : ""); go.disabled = !o || !!v.refusal; };
  sel.addEventListener("change", sync);
  put(card,
    h("h3", null, v.title),
    h("p", { class: "small dim" }, v.intro),
    v.merge ? h("p", { class: "small gold sh-mstate" }, v.merge) : null,
    v.refusal ? h("p", { class: "small gold" }, v.refusal) : null,
    opts.length ? h("div", null,
      h("div", { class: "field" }, h("label", null, v.source_label), sel, line),
      h("div", { class: "field" }, h("label", null, v.note_label), note),
      h("div", { class: "row" }, go)) : h("p", { class: "small muted" }, v.none),
    v.upgrade ? h("p", { class: "tiny muted" }, v.upgrade) : null);
  sync();
}
