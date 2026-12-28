import { api, h, toast, busy, modal, copyButton } from "./core.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/invites.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/invites.css" }));
}

const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));

let openNow = false;

export async function openInvites({ onChange = () => {} } = {}) {
  stylesheet();
  if (openNow) return null;
  const v = await api("builder-invites");
  const W = v.words || {};
  const said = h("div", { class: "banner success inv-said", hidden: true, role: "status" });
  const errs = h("div", { class: "banner error inv-errs", hidden: true, role: "alert" });
  const head = h("div", { class: "inv-head" });
  const form = h("div", { class: "inv-form" });
  const list = h("div", { class: "inv-list" });
  const show = (box, text) => { put(box, h("div", { class: "inv-text" }, text)); box.hidden = !text; };
  const fail = e => { show(errs, String((e && e.message) || e)); errs.scrollIntoView({ block: "nearest" }); };
  const changed = (r, words) => {
    errs.hidden = true;
    show(said, words || r.said || "");
    draw(r);
    try { onChange(); } catch {  }
  };

  const draw = d => {
    put(head, d.count ? h("p", { class: "inv-count" }, h("b", null, d.count)) : null,
      d.waiting ? h("p", { class: "small muted inv-wait" }, W.wait) : null,
      !d.available && d.reason ? h("div", { class: "banner info inv-reason" }, h("div", null, d.reason)) : null);
    put(form, d.available ? makeForm(d) : null);
    const rows = d.invites || [];
    put(list, rows.length ? h("ul", { class: "inv-rows" }, rows.map(i => row(i))) : null);
  };

  const makeForm = d => {
    const choices = d.types || [];
    const type = choices.length ? h("select", { class: "inv-type", "aria-label": W.type_label },
      choices.map(o => h("option", { value: o.type, selected: o.type === d.default_type }, o.label))) : null;
    const email = h("input", { type: "email", class: "inv-email", autocomplete: "off", "aria-label": W.email_label, placeholder: "friend@example.com" });
    const note = h("input", { type: "text", class: "inv-note", maxlength: 500, "aria-label": W.note_label });
    const none = !(d.left > 0);
    const go = withEmail => busy(async () => {
      errs.hidden = true; said.hidden = true;
      try {
        const r = await api("builder-invites", { body: { email: withEmail ? email.value : null, note: note.value, ...(type ? { invite_type: type.value } : {}) } });
        email.value = ""; note.value = "";
        changed(r);
        const first = list.querySelector(".inv-url");
        if (first && !withEmail) first.focus();
      } catch (e) { fail(e); }
    });
    const make = h("button", { class: "btn primary inv-make", disabled: none || null, onclick: go(false) }, W.make);
    const send = h("button", { class: "btn inv-send", disabled: true, onclick: go(true) }, W.email);
    email.addEventListener("input", () => { send.disabled = none || !email.value.trim(); });
    return h("div", null,
      type ? h("div", { class: "field" }, h("label", null, W.type_label), type) : null,
      h("div", { class: "field" }, h("label", null, W.email_label), email),
      h("div", { class: "field" }, h("label", null, W.note_label), note),
      h("div", { class: "row inv-go" }, make, send));
  };

  const row = i => {
    const field = i.url ? h("input", { type: "text", class: "inv-url", readonly: true, value: i.url, "aria-label": W.copy, onfocus: e => e.target.select() }) : null;
    const extra = h("div", { class: "inv-extra" });
    return h("li", { class: `inv-row ${i.state}` },
      field ? h("div", { class: "row inv-linkrow" }, field,
        copyButton(W.copy, W.copy, () => i.url, { cls: "btn sm inv-copy", done: W.copied, select: field, failed: W.copy_failed })) : null,
      h("div", { class: "inv-body" },
        h("div", { class: "inv-who" }, h("div", { class: "small dim inv-line" }, i.line),
          i.mailed ? h("div", { class: "small muted inv-mailed" }, i.mailed) : i.email ? h("div", { class: "small muted inv-addr" }, i.email) : null,
          i.note ? h("div", { class: "small muted inv-text" }, i.note) : null),
        i.live ? h("div", { class: "inv-acts" },
          h("button", { class: "btn sm ghost inv-mailbtn", onclick: () => mailForm(extra, i) }, W.email),
          i.off ? offButton(extra, i) : null) : null),
      extra);
  };

  const mailForm = (box, i) => {
    if (box.querySelector(".inv-mailform")) { put(box); return; }
    const email = h("input", { type: "email", class: "inv-email2", autocomplete: "off", "aria-label": W.email_label, placeholder: "friend@example.com" });
    const note = h("input", { type: "text", class: "inv-note2", maxlength: 500, "aria-label": W.note_label });
    const send = h("button", { class: "btn sm primary inv-send2", onclick: busy(async () => {
      errs.hidden = true; said.hidden = true;
      try { changed(await api(`builder-invites/${encodeURIComponent(i.id)}/email`, { body: { email: email.value, note: note.value } })); }
      catch (e) { fail(e); }
    }) }, W.send);
    put(box, h("div", { class: "inv-mailform" },
      h("div", { class: "field" }, h("label", null, W.email_label), email),
      h("div", { class: "field" }, h("label", null, W.note_label), note),
      h("div", { class: "row" }, send)));
    email.focus();
  };

  const offButton = (box, i) => {
    const ask = () => {
      const yes = h("button", { class: "btn sm danger inv-off-yes", onclick: busy(async () => {
        errs.hidden = true; said.hidden = true;
        try { const r = await api(`builder-invites/${encodeURIComponent(i.id)}`, { method: "DELETE" }); changed(r); toast(r.said, "success", 6000); }
        catch (e) { fail(e); }
      }) }, i.off.label);
      put(box, h("div", { class: "inv-offask" }, h("div", { class: "small", role: "alert" }, i.off.confirm),
        h("div", { class: "row" }, h("button", { class: "btn sm ghost inv-off-no", onclick: () => put(box) }, i.off.cancel), yes)));
      yes.focus();
    };
    return h("button", { class: "btn sm ghost inv-off", onclick: ask }, i.off.label);
  };

  draw(v);
  openNow = true;
  const close = modal(h("div", { class: "inv-dialog" },
    h("h2", null, W.title),
    W.help ? h("p", { class: "small dim inv-help" }, W.help) : null,
    head, form, errs, said, list,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => close() }, W.close))),
  { onClose: () => { openNow = false; } });
  return close;
}
