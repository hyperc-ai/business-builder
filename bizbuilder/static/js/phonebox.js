import { h, api, modal, busy, toast, setText } from "./core.js";

const POLL_MS = 2500;
const TONE = { learned: "pos", failed: "gold", stopped: "muted", waiting: "" };

export function phoneForm({ P, test = true, onTested = null }) {
  const L = (P && P.labels) || {}, boxes = (P && P.mailboxes) || [], group = `ph${Math.random().toString(36).slice(2, 8)}`;
  let entry = null, timer = 0, was = "";
  const radio = v => h("input", { type: "radio", name: group, value: v, "data-ph": v });
  const manual = radio("manual"), forwarded = radio("forwarded");
  const pick = h("select", { "data-ph": "mailbox", "aria-label": L.mailbox || "" });
  const none = h("div", { class: "hint vault-ph-none", "data-ph": "no-mailbox" }, L.mailbox_none || "");
  const ways = h("details", { class: "vault-ph-ways" }, h("summary", { class: "small" }, L.ways || ""),
    h("ul", { class: "small" }, ((P && P.ways) || []).map(w => h("li", null, h("b", null, w.label || ""), " — ", w.how || ""))),
    h("div", { class: "hint" }, L.ways_tip || ""));
  const btn = h("button", { class: "btn sm", type: "button", tip: L.test_tip || "", "data-ph": "test" }, L.test || "");
  const stop = h("button", { class: "btn sm ghost", type: "button", "data-ph": "stop", hidden: true }, L.test_stop || "");
  const text = h("code", { "data-ph": "text" });
  const copy = h("button", { class: "btn sm ghost", type: "button", "data-ph": "copy", onclick: async () => {
    try { await navigator.clipboard.writeText(text.textContent); toast("✓", "success"); } catch {  }
  } }, L.copy || "");
  const line = h("div", { class: "vault-ph-text", hidden: true }, text, copy);
  const out = h("div", { class: "hint", role: "status", "aria-live": "polite", "data-ph": "out" });
  const panel = h("div", { class: "vault-ph-test", hidden: true }, h("div", { class: "row" }, btn, stop), line, out);
  const first = h("div", { class: "hint", "data-ph": "save-first" }, L.save_first || "");
  const fwd = h("div", { class: "vault-ph-fwd" }, h("div", { class: "field" }, h("label", null, L.mailbox || ""), pick, none), ways, first, panel);
  const names = h("div", { class: "field vault-ph-names", hidden: true });
  const el = h("fieldset", { class: "field vault-phone", hidden: true }, h("legend", null, L.how || ""),
    h("label", { class: "vault-check" }, manual, h("span", null, L.manual || "", h("span", { class: "muted" }, ` — ${L.manual_tip || ""}`))),
    h("label", { class: "vault-check" }, forwarded, h("span", null, L.forwarded || "", h("span", { class: "muted" }, ` — ${L.forwarded_tip || ""}`))),
    fwd, names);

  const saved = () => !!(entry && entry.spec && !entry.spec.manual && entry.spec.mailbox === pick.value && forwarded.checked);
  function sync() {
    fwd.hidden = !forwarded.checked;
    none.hidden = boxes.length > 0;
    panel.hidden = !(test && saved());
    first.hidden = !panel.hidden;
  }
  for (const x of [manual, forwarded, pick]) x.addEventListener("change", sync);

  function draw(t) {
    const st = (t && t.state) || "none", on = st === "waiting";
    clearTimeout(timer);
    line.hidden = !on; stop.hidden = !on;
    setText(text, (t && t.text) || "");
    out.className = "hint " + (TONE[st] || "");
    setText(out, (t && t.words) || "");
    setText(btn, (st === "none" ? L.test : L.test_again) || "");
    btn.hidden = on;
    if (on) timer = setTimeout(look, POLL_MS);
    if (was === "waiting" && !on && onTested) onTested(st);
    was = st;
  }
  const url = () => `vault-phone/${encodeURIComponent(entry.name)}/test`;
  async function look(first) {
    const e = entry;
    if (!e || (first !== true && !el.isConnected)) return;
    try { const t = await api(url()); if (entry === e) draw(t); }
    catch { if (entry === e && was === "waiting") timer = setTimeout(look, 2 * POLL_MS); }
  }
  btn.addEventListener("click", busy(async () => { if (entry) draw(await api(url(), { body: {} })); }));
  stop.addEventListener("click", busy(async () => { if (entry) draw(await api(url(), { method: "DELETE" })); }));

  function drawNames() {
    const list = (P && P.names) || [];
    names.hidden = !list.length;
    names.replaceChildren(...(list.length ? [h("label", null, L.names || ""), h("ul", { class: "small" }, list.map(n => h("li", null, `${n.site}: “${n.name}” `,
      h("button", { class: "btn sm ghost", type: "button", "data-ph": "forget", onclick: busy(async () => {
        await api("vault-phone-names/forget", { body: { site: n.site, name: n.name } });
        P.names = P.names.filter(x => x !== n); drawNames();
      }) }, L.name_forget || ""))))] : []));
  }
  return {
    el,
    set(e) {
      clearTimeout(timer);
      entry = e && e.kind === "phone" ? e : null; was = "";
      const s = (entry && entry.spec) || {};
      const list = s.mailbox && !boxes.includes(s.mailbox) ? [s.mailbox, ...boxes] : boxes;
      pick.replaceChildren(...list.map(n => h("option", { value: n }, n)));
      if (s.mailbox) pick.value = s.mailbox;
      manual.checked = s.manual === true;
      forwarded.checked = !!entry && !manual.checked;
      draw(null); sync(); drawNames();
      if (saved()) look(true);
    },
    spec: () => manual.checked ? { manual: true } : forwarded.checked ? { manual: false, mailbox: pick.value } : {},
    sync,
  };
}

export async function askDialog(id, P) {
  const L = (P && P.labels) || {};
  const a = await api(`vault-phone-asks/${encodeURIComponent(id)}`);
  return new Promise(resolve => {
    let answered = false, close = () => {};
    const group = `pa${Math.random().toString(36).slice(2, 8)}`;
    const opts = [...(a.names || []), ""].map(n => h("label", { class: "vault-check" }, h("input", { type: "radio", name: group, value: n, "data-pa": "name", checked: n === "" }),
      h("span", null, n || L.ask_none || "")));
    const say = yes => busy(async () => {
      const on = opts.map(o => o.querySelector("input")).find(i => i.checked);
      const r = await api(`vault-phone-asks/${encodeURIComponent(id)}`, { body: { yes, name: yes && on ? on.value : "" } });
      answered = true;
      toast(r.said || "", yes ? "success" : "info");
      close();
    });
    const open = !a.answer && !a.error;
    const content = h("div", { class: "vault-ask" }, h("h3", null, a.title || ""), h("p", null, a.body || ""),
      a.subject ? h("p", { class: "muted", "data-pa": "subject" }, `${L.ask_subject || ""}: ${a.subject}`) : null,
      a.error ? h("p", { class: "gold", "data-pa": "error" }, a.error) : h("blockquote", { "data-pa": "text" }, a.text || ""),
      open ? h("p", { class: "gold" }, a.warn || "") : null,
      open && (a.names || []).length ? h("fieldset", { class: "field" }, h("legend", null, L.ask_which || ""), opts) : null,
      h("div", { class: "mfoot" },
        h("button", { class: "btn ghost", type: "button", "data-pa": "close", onclick: () => close() }, L.ask_close || ""),
        open ? h("button", { class: "btn", type: "button", "data-pa": "no", onclick: say(false) }, L.ask_no || "") : null,
        open ? h("button", { class: "btn primary", type: "button", "data-pa": "yes", onclick: say(true) }, L.ask_yes || "") : null));
    close = modal(content, { onClose: () => resolve(answered) });
  });
}

export function askRow(name, P, done) {
  const L = (P && P.labels) || {}, mine = ((P && P.asks) || []).filter(a => a.entry === name);
  if (!mine.length) return null;
  return h("div", { class: "small gold vault-ph-asks" }, mine.map(a => h("div", null, a.title || "", " ",
    h("button", { class: "btn sm", type: "button", "data-ask": a.id, onclick: busy(async () => { if (await askDialog(a.id, P)) done(); }) }, a.button || L.ask_open || ""))));
}

export function openAsk(id, P, done) {
  history.replaceState(null, "", location.pathname + location.search + location.hash.replace(/([?&])text=[^&]*(&|$)/, (m, a, b) => b ? a : ""));
  return askDialog(id, P).then(ok => { if (ok) done(); }, e => toast((e && e.message) || "", "info"));
}
