import { api, ApiError, busy, confirmAction, failed, h, safeUrl, setText, stale, toast, when } from "./core.js";
import { backToTask } from "./taskact.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/identity.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/identity.css" }));
}

export function put(el, ...kids) {
  el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false && k !== ""));
}

const fill = (words, vals) => String(words || "").replace(/\{(\w+)\}/g, (m, k) => k in vals ? String(vals[k]) : m);

export const readFile = f => new Promise((ok, no) => {
  const r = new FileReader();
  r.onload = () => ok(String(r.result || "").replace(/^data:[^,]*,/, ""));
  r.onerror = () => no(r.error || new Error("file"));
  r.readAsDataURL(f);
});

export async function detailsCard(slot, params, nav) {
  stylesheet();
  const asked = params.get("details") || "", bid = params.get("for") || "", task = /^\d{1,12}$/.test(params.get("task") || "") ? params.get("task") : "";
  const q = new URLSearchParams();
  if (bid) q.set("business", bid);
  if (task) q.set("task", task);
  const from = () => ({ ...(bid ? { business: bid } : {}), ...(task ? { task } : {}) });
  let v = await api("vault-identity" + (q.toString() ? "?" + q : ""));
  if (stale(nav) || !slot.isConnected) return;

  const need = (params.get("need") || "").split(",").map(x => x.trim()).filter(Boolean);
  const facts = new Map(v.groups.flatMap(g => g.facts.map(f => [f.key, f])));
  const needFacts = [...facts.values()].filter(f => need.includes(f.key)), needDocs = v.docs.filter(d => need.includes(d.key));
  const found = v.profiles.find(p => p.id === asked);
  const own = asked && !found && bid ? v.profiles.filter(p => p.all || p.scope_ids.includes(bid)) : [];
  const S = {
    only: needFacts.length + needDocs.length > 0,
    pid: found ? found.id : own.length ? (own.length === 1 ? own[0].id : "") : asked || !v.profiles.length ? "new" : v.profiles[0].id,
    page: "",
    also: new Set(),
    open: new Set(),
    typed: new Map(),
    ticks: null,
    name: "",
    who: new Map(),
    picks: new Map(),
    error: new Map(),
  };
  if (S.pid === "new") S.open.add(v.groups[0].key);
  const card = h("div", { class: "card idn-card", id: "company-details" });
  slot.replaceChildren(card);

  const W = () => v.words;
  const profile = () => v.profiles.find(p => p.id === S.pid) || null;
  const saved = key => ((profile() || {}).values || {})[key] || null;
  const slotOf = key => `${S.pid}/${key}`;
  const valueOf = key => S.typed.has(slotOf(key)) ? S.typed.get(slotOf(key)) : (saved(key) || {}).value || "";

  const into = r => {
    v = r.view;
    const kept = r.profile && v.profiles.some(p => p.id === r.profile);
    S.pid = kept ? r.profile : v.profiles.length ? v.profiles[0].id : "new";
    const [path, qs] = location.hash.split("?"), at = new URLSearchParams(qs || "");
    if (!kept || !asked || stale(nav) || at.get("details") === S.pid) return;
    at.set("details", S.pid);
    history.replaceState(history.state, "", `${path}?${at}`);
  };
  const took = r => {
    into(r);
    toast(r.said, "success");
    draw();
  };

  const notice = () => h("div", { class: "idn-notice small", role: "note" }, v.notices.map(x => h("div", null, x)));
  const field = f => {
    const s = saved(f.key), had = valueOf(f.key), err = S.error.get(f.key);
    const attrs = { "data-idn": f.key, id: `idn-${f.key}`, "aria-invalid": err ? "true" : null, "aria-describedby": `idn-${f.key}-say` };
    let box, eye = null;
    if (f.kind === "country" || f.kind === "choice") {
      box = h("select", attrs, h("option", { value: "" }, W().choose),
        (f.kind === "country" ? v.countries : f.options).map(([key, name]) => h("option", { value: key }, name)));
      box.value = had;
    } else if (f.kind === "date") {
      box = h("input", { ...attrs, type: "date", max: f.sensitive ? new Date().toISOString().slice(0, 10) : null, value: had });
    } else {
      box = h("input", { ...attrs, type: "text", maxlength: "200", autocomplete: "off", spellcheck: "false", value: had,
        class: f.sensitive ? "idn-dots" : null, inputmode: ["ssn", "ein"].includes(f.key) ? "numeric" : null,
        placeholder: f.sensitive && s && s.state === "saved" ? s.words : "" });
      if (f.sensitive) {
        eye = h("button", { class: "btn sm ghost idn-eye", type: "button", "aria-pressed": "false", onclick: () => {
          const on = box.classList.toggle("idn-dots");
          setText(eye, on ? W().show : W().hide);
          eye.setAttribute("aria-pressed", String(!on));
        } }, W().show);
      }
    }
    const note = (e => {
      S.typed.set(slotOf(f.key), e.target.value);
      if (S.error.delete(f.key)) { box.removeAttribute("aria-invalid"); put(say, words()); }
    });
    box.addEventListener("input", note);
    box.addEventListener("change", note);
    const words = () => {
      if (S.error.has(f.key)) return h("span", { class: "neg" }, S.error.get(f.key));
      if (s && s.state === "unreadable") return h("span", { class: "gold" }, s.words);
      if (f.sensitive && s) return [f.kind === "date" ? null : `${s.words} · `, W().keep, " ",
        h("button", { class: "idn-link", type: "button", "data-remove": f.key, onclick: busy(() => remove(f)) }, W().remove)];
      return f.hint || null;
    };
    const say = h("div", { class: "hint", id: `idn-${f.key}-say`, "data-private": f.sensitive ? "" : null });
    put(say, words());
    return h("div", { class: "field idn-field" },
      h("label", { for: `idn-${f.key}` }, f.label, f.optional ? h("span", { class: "muted" }, ` (${W().optional})`) : null),
      eye ? h("div", { class: "idn-secret" }, box, eye) : box, say);
  };
  const remove = async f => {
    if (!await confirmAction({ title: fill(W().remove_ask, { label: f.label }), okText: W().remove, danger: true, steer: false })) return;
    const back = new URLSearchParams({ profile: S.pid, ...from() });
    S.typed.delete(slotOf(f.key));
    took(await api(`vault-identity/facts/${encodeURIComponent(f.key)}?${back}`, { method: "DELETE" }));
  };

  const changed = fs => {
    const out = {};
    for (const f of fs) {
      if (!S.typed.has(slotOf(f.key))) continue;
      const text = S.typed.get(slotOf(f.key)), was = (saved(f.key) || {}).value || "";
      if (f.sensitive ? text.trim() : text.trim() !== was) out[f.key] = text;
    }
    return out;
  };
  const target = () => S.pid !== "new" ? { profile: S.pid } : { profile: "new", label: S.name, ...(S.page ? { page: S.page } : {}), ...(S.ticks ? { scope: S.ticks } : {}) };
  const send = async (path, body) => {
    try { return await api(path, { body: { ...from(), ...target(), ...body } }); } catch (e) {
      const told = e instanceof ApiError && e.body && e.body.detail && e.body.detail.fields;
      if (!told) throw e;
      S.error = new Map(Object.entries(told));
      for (const k of S.error.keys()) if (!need.includes(k)) S.also.add(k);
      draw();
      const first = card.querySelector('[aria-invalid="true"]');
      if (first) first.focus();
      return null;
    }
  };
  const forget = (fs, pid) => { for (const f of fs) S.typed.delete(`${pid}/${f.key}`); };
  const saveFacts = async fs => {
    const values = changed(fs), was = S.pid;
    if (!Object.keys(values).length) { toast(W().nothing, "info"); return; }
    if (S.pid === "new" && !bid && !(S.ticks || []).length) { toast(W().scope_none, "info"); return; }
    const r = await send("vault-identity/facts", { values });
    if (!r) return;
    S.error.clear();
    forget(fs, was);
    if (was === "new") for (const [k, t] of [...S.typed]) if (k.startsWith("new/")) { S.typed.delete(k); S.typed.set(`${r.profile}/${k.slice(4)}`, t); }
    took(r);
  };

  const ticks = (ids, all, onchange) => {
    const every = h("input", { type: "checkbox", "data-idn-scope": "*", checked: all || null });
    const boxes = v.businesses.map(b => h("input", { type: "checkbox", "data-idn-scope": b.id, checked: !all && ids.includes(b.id) || null }));
    const list = h("div", { class: "vault-scope-list" }, v.businesses.map((b, i) => h("label", { class: "vault-check" }, boxes[i],
      h("span", null, b.label, b.note ? h("span", { class: "muted" }, ` (${b.note})`) : null))));
    const sync = () => { for (const x of boxes) x.disabled = every.checked; };
    const read = () => every.checked ? "*" : boxes.filter(x => x.checked).map(x => x.dataset.idnScope);
    every.addEventListener("change", () => { sync(); if (onchange) onchange(read()); });
    for (const x of boxes) x.addEventListener("change", () => { if (onchange) onchange(read()); });
    sync();
    return { read, el: h("fieldset", { class: "vault-scope idn-scope" }, h("legend", null, W().scope),
      h("label", { class: "vault-check" }, every, h("span", null, W().scope_all, " ", h("span", { class: "muted" }, `(${W().scope_all_hint})`))), list) };
  };
  const nameBox = value => h("input", { type: "text", maxlength: "80", autocomplete: "off", placeholder: W().label_ph, "data-idn": "label", id: "idn-label", value });
  const who = p => {
    if (!p) {
      const box = nameBox(S.name);
      box.addEventListener("input", () => { S.name = box.value; });
      if (S.ticks === null) S.ticks = bid ? [bid] : v.businesses.length === 1 ? [v.businesses[0].id] : [];
      return h("div", { class: "idn-who" }, h("div", { class: "field" }, h("label", { for: "idn-label" }, W().label), box),
        ticks(S.ticks === "*" ? [] : S.ticks, S.ticks === "*", x => { S.ticks = x; }).el);
    }
    const had = S.who.get(p.id) || { label: p.label, scope: p.all ? "*" : p.scope_ids };
    const keep = () => S.who.set(p.id, { label: box.value, scope: t.read() });
    const box = nameBox(had.label), t = ticks(had.scope === "*" ? [] : had.scope, had.scope === "*", keep);
    box.addEventListener("input", keep);
    return fold("who", p.label, p.used_by, [
      h("div", { class: "field" }, h("label", { for: "idn-label" }, W().label), box), t.el,
      h("div", { class: "row" }, h("button", { class: "btn", type: "button", "data-idn-save": "who", onclick: busy(async () => {
        const scope = t.read();
        if (Array.isArray(scope) && !scope.length) { toast(W().scope_none, "info"); return; }
        const r = await api("vault-identity/profile", { body: { ...from(), profile: p.id, label: box.value, scope } });
        S.who.delete(p.id);
        took(r);
      }) }, W().scope_save))], p.orphan ? h("div", { class: "banner warn idn-orphan", role: "status" }, h("div", { class: "grow small" }, p.orphan)) : null);
  };

  const fold = (key, name, state, kids, above = null) => {
    const d = h("details", { class: "idn-group", "data-idn-group": key, open: S.open.has(key) || null },
      h("summary", null, h("span", { class: "idn-gname" }, name), h("span", { class: "muted small idn-gstate" }, state)),
      h("div", { class: "idn-gbody" }, kids));
    d.addEventListener("toggle", () => { S.open[d.open ? "add" : "delete"](key); });
    return above ? h("div", null, above, d) : d;
  };
  const group = g => {
    const n = g.facts.filter(f => saved(f.key)).length;
    const state = n ? fill(W().count, { n, all: g.facts.length }) : W().none_saved;
    return fold(g.key, g.label, state, [g.hint ? h("p", { class: "small dim" }, g.hint) : null,
      g.facts.some(f => f.sensitive) ? notice() : null, h("div", { class: "idn-fields" }, g.facts.map(field)),
      h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", "data-idn-save": g.key, onclick: busy(() => saveFacts(g.facts)) }, W().save))]);
  };

  const picker = kind => {
    if (S.picks.has(kind)) return S.picks.get(kind);
    const kinds = h("select", { "data-idn": "doc-kind", "aria-label": W().doc_kind }, h("option", { value: "" }, W().doc_kind), v.docs.map(d => h("option", { value: d.key }, d.label)));
    const file = h("input", { type: "file", accept: v.accept, "data-idn": `file-${kind || "any"}`, "aria-label": W().doc_file });
    const until = h("input", { type: "date", "data-idn": `until-${kind || "any"}`, id: `idn-until-${kind || "any"}` });
    const p = {
      kind,
      el: h("div", { class: "idn-pick" }, kind ? null : h("div", { class: "field" }, kinds), h("div", { class: "field" }, file),
        h("div", { class: "field" }, h("label", { for: `idn-until-${kind || "any"}` }, W().doc_expires), until)),
      chosen: () => file.files.length > 0,
      body: async () => {
        const f = file.files[0];
        if (!f) { toast(W().doc_none, "info"); return null; }
        if (f.size > v.file_max) { toast(v.too_big, "error", 8000); return null; }
        return { kind: kind || kinds.value, name: f.name, data: await readFile(f), expires_on: until.value };
      } };
    S.picks.set(kind, p);
    return p;
  };
  const upload = async p => {
    const body = await p.body(), r = body ? await send("vault-identity/file", body) : null;
    if (r) S.picks.delete(p.kind);
    return r;
  };
  const docRow = f => h("div", { class: "idn-doc", "data-idn-file": f.kind }, h("b", null, f.label),
    h("span", { class: "small muted" }, fill(W().doc_line, { at: when(f.created_at).slice(0, 10), size: f.size }),
      f.expires_on ? ` · ${fill(W().doc_until, { at: f.expires_on })}` : null, f.expired ? h("span", { class: "neg" }, ` · ${W().doc_expired}`) : null,
      f.unreadable ? h("span", { class: "neg" }, ` · ${W().doc_unreadable}`) : null),
    h("button", { class: "btn sm ghost", type: "button", onclick: busy(async () => {
      if (!await confirmAction({ title: W().doc_delete, text: fill(W().doc_delete_ask, { label: f.label }), okText: W().doc_delete, danger: true, steer: false })) return;
      const back = new URLSearchParams(from());
      took(await api(`vault-identity/file/${encodeURIComponent(f.id)}?${back}`, { method: "DELETE" }));
    }) }, W().doc_delete));
  const docs = p => {
    const add = picker("");
    const list = (p || {}).files || [];
    return fold("docs", W().docs, list.length ? String(list.length) : W().none_saved, [h("p", { class: "small dim" }, W().docs_sub),
      list.length ? h("div", { class: "idn-docs" }, list.map(docRow)) : h("p", { class: "muted small" }, W().docs_empty),
      h("h4", null, W().doc_add), notice(), add.el,
      h("div", { class: "row" }, h("button", { class: "btn", type: "button", "data-idn-save": "docs", onclick: busy(async () => {
        if (S.pid === "new" && !bid && !(S.ticks || []).length) { toast(W().scope_none, "info"); return; }
        const r = await upload(add);
        if (r) took(r);
      }) }, W().doc_upload))]);
  };
  const used = p => p.used.length ? fold("used", W().used, String(p.used.length), p.used.map(x =>
    h("div", { class: "small idn-used" }, x.text, h("span", { class: "muted" }, ` · ${when(x.at)}${x.business ? ` · ${x.business}` : ""}`)))) : null;

  const missing = () => {
    const p = profile();
    return { facts: needFacts.filter(f => !saved(f.key) || saved(f.key).state !== "saved"),
      docs: needDocs.filter(d => !((p || {}).files || []).some(f => f.kind === d.key && !f.expired && !f.unreadable)) };
  };
  const backLink = () => v.back && safeUrl(v.back.url, { hash: true }) ? h("a", { class: "small", href: safeUrl(v.back.url, { hash: true }), "data-idn": "back" }, v.back.label) : null;
  const setTabs = (ps, name) => h("div", { class: "row idn-tabs", role: "group", "aria-label": name },
    ps.map(x => h("button", { class: "btn sm" + (x.id === S.pid ? " idn-on" : " ghost"), type: "button", "aria-pressed": String(x.id === S.pid),
      "data-idn-tab": x.id, onclick: () => { S.pid = x.id; S.error.clear(); draw(); } }, x.label)),
    h("button", { class: "btn sm" + (S.pid === "new" ? " idn-on" : " ghost"), type: "button", "aria-pressed": String(S.pid === "new"), "data-idn-tab": "new", onclick: () => {
      S.pid = "new"; S.page = `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`; S.ticks = null; S.name = ""; S.error.clear(); S.open.add(v.groups[0].key); draw();
    } }, W().add_profile));
  const wanted = () => {
    const choice = own.length > 1 ? [h("p", { class: "small" }, W().which), setTabs(v.profiles.filter(p => p.id === S.pid || own.some(x => x.id === p.id)), W().which)] : null;
    if (!S.pid) {
      put(card, h("h3", null, needFacts.length ? W().need_title : W().need_docs), h("p", { class: "small dim" }, W().sub), choice, h("div", { class: "row" }, backLink()));
      return;
    }
    const asks = [...facts.values()].filter(f => needFacts.includes(f) || S.also.has(f.key));
    const lack = missing(), done = !lack.facts.length && !lack.docs.length, picks = needDocs.map(d => ({ d, p: picker(d.key) }));
    const secret = needDocs.length || needFacts.some(f => f.sensitive);
    const save = async () => {
      const values = changed(asks), files = picks.filter(x => x.p.chosen());
      if (!Object.keys(values).length && !files.length) { toast(W().nothing, "info"); return; }
      if (S.pid === "new" && !bid && !(S.ticks || []).length) { toast(W().scope_none, "info"); return; }
      let r = null;
      if (Object.keys(values).length) {
        const was = S.pid;
        r = await send("vault-identity/facts", { values });
        if (!r) return;
        S.error.clear();
        forget(asks, was);
        into(r);
      }
      for (const x of files) {
        let got = null;
        try { got = await upload(x.p); } catch (e) { failed(e); }
        if (!got) { if (r) draw(); return; }
        r = got;
        into(r);
      }
      const lack = missing(), met = !lack.facts.length && !lack.docs.length;
      if (met && await backToTask(task, "facts", () => card.isConnected) === true) return;
      took({ ...r, said: met ? W().saved_need : W().saved });
    };
    put(card, h("h3", null, needFacts.length ? W().need_title : W().need_docs), h("p", { class: "small dim" }, W().sub),
      asked && asked !== "new" && !found && S.pid === "new" && !choice ? h("p", { class: "small gold" }, W().gone) : null, choice,
      done ? h("p", { class: "small pos", "data-idn": "done" }, W().need_done, " ", backLink()) : null,
      secret ? notice() : null,
      S.pid === "new" && (!bid || S.page) ? who(null) : null,
      asks.length ? h("div", { class: "idn-fields" }, asks.map(field)) : null,
      picks.map(({ d, p }) => h("div", { class: "idn-need-doc", "data-idn-need": d.key }, h("h4", null, d.label,
        lack.docs.includes(d) ? null : h("span", { class: "muted small" }, ` · ${W().is_saved}`)), p.el)),
      needDocs.length ? h("p", { class: "hint" }, W().docs_sub) : null,
      h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", "data-idn-save": "need", onclick: busy(save) }, W().save),
        h("button", { class: "btn ghost", type: "button", "data-idn": "all", onclick: () => { S.only = false; draw(); } }, W().show_all), done ? null : backLink()));
  };

  const all = () => {
    if (!S.pid) S.pid = own[0].id;
    const p = profile();
    const tabs = v.profiles.length ? setTabs(v.profiles, W().title) : null;
    put(card, h("h3", null, W().title), h("p", { class: "small dim" }, W().sub), tabs,
      p ? null : v.profiles.length ? h("h4", null, W().new_title) : h("p", { class: "small muted" }, W().empty),
      who(p), v.groups.map(group), docs(p), p ? used(p) : null,
      p ? h("div", { class: "row idn-end" }, h("button", { class: "btn sm ghost", type: "button", "data-idn": "delete", onclick: busy(async () => {
        if (!await confirmAction({ title: W().delete, text: fill(W().delete_ask, { label: p.label }), okText: W().delete, danger: true, steer: false })) return;
        const back = new URLSearchParams(from());
        S.ticks = null;
        took(await api(`vault-identity/profile/${encodeURIComponent(p.id)}?${back}`, { method: "DELETE" }));
      }) }, W().delete)) : null);
  };
  const draw = () => { if (S.only) wanted(); else all(); };
  draw();
  if (asked) {
    requestAnimationFrame(() => {
      if (stale(nav) || !card.isConnected) return;
      const lack = missing().facts[0], first = lack && card.querySelector(`[data-idn="${lack.key}"]`);
      if (first) first.focus({ preventScroll: true });
      card.scrollIntoView({ block: "start" });
    });
  }
}
