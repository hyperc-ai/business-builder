import { api, h, md, toast, busy, confirmAction, lineDiff, ago, steerBox, setText, setTip, onLeave } from "./core.js";
import { confirmed } from "./confirmed.js";

export function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/descriptions.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/descriptions.css" }));
}

export async function load(b) {
  stylesheet();
  return api(`businesses/${b.id}/descriptions`);
}

export function summaryCard(b, v, st, redraw) {
  if (st.stopSummary) st.stopSummary();
  const s = v.summary || {};
  const again = focus => {
    if (!card.isConnected) { redraw(); return; }
    const n = summaryCard(b, v, st, redraw), f = (card.replaceWith(n), focus && n.querySelector(focus));
    if (f) f.focus();
  };
  const card = h("section", { class: `card dc-card dc-summary${s.draft ? " dc-draft" : ""}`, "aria-label": s.title, "data-state": s.draft ? "draft" : "written" },
    h("div", { class: "dc-head" }, h("h3", null, s.title),
      h("span", { class: `dc-chip ${s.draft ? "draft" : "ok"}`, tip: s.chip_tip || null }, s.chip)),
    h("p", { class: "small dim dc-note" }, s.note),
    s.draft_line ? h("p", { class: "small dc-draftline" }, s.draft_line) : null,
    summaryText(b, s, st),
    s.by_label ? h("div", { class: "tiny muted dc-who" }, s.by_label, s.at ? ` · ${ago(s.at)}` : "") : null,
    (s.problems || []).length ? h("div", { class: "small dc-warn dc-problems" }, h("div", { class: "dim" }, s.problems_label),
      h("ul", null, s.problems.map(w => h("li", null, w)))) : null);
  if (s.proposal) card.appendChild(proposalBlock(b, s.proposal, redraw));
  if (st.editing) {
    const ta = h("textarea", { class: "code dc-ta", rows: 10, "data-draft": "market-summary", value: s.text || "", "aria-label": s.title });
    card.append(h("p", { class: "small dim dc-hint" }, s.hint), ta,
      h("div", { class: "dc-actions" },
        h("button", { class: "btn primary", tip: s.save.tip, onclick: busy(async () => {
          const r = await api(`businesses/${b.id}/market-summary`, { method: "PUT", body: { text: ta.value } });
          st.editing = false; ta._typed = false;
          toast(r.said, "success");
          redraw();
        }) }, s.save.label),
        h("button", { class: "btn ghost", onclick: () => { st.editing = false; ta._typed = false; again(".dc-edit"); } }, s.cancel.label)));
  } else {
    card.appendChild(h("div", { class: "dc-actions" },
      h("button", { class: "btn sm dc-edit", tip: s.edit.tip, onclick: () => { st.editing = true; again("textarea.dc-ta"); } }, s.edit.label)));
  }
  return card;
}

function summaryText(b, s, st) {
  const text = h("div", { class: "dc-summary-text", id: `dc-summary-text-${b.id}` },
    s.short ? h("p", { class: "dc-short" }, s.short) : null,
    s.long ? h("div", { class: "md small dc-long", html: md(s.long) }) : null);
  const copy = h("div", { class: "dc-summary-copy", style: { maxHeight: st.expanded ? "none" : "9rem" } }, text);
  const toggle = h("button", { class: "btn sm ghost dc-summary-toggle", type: "button", hidden: true,
    "aria-controls": text.id, "aria-expanded": st.expanded ? "true" : "false",
    onclick: () => { st.expanded = !st.expanded; measure(); } });
  const measure = () => {
    if (!text.isConnected) return;
    const limit = parseFloat(getComputedStyle(text).lineHeight) * 6;
    const overflows = text.getBoundingClientRect().height > limit + 1;
    toggle.hidden = !overflows;
    toggle.setAttribute("aria-expanded", st.expanded ? "true" : "false");
    setText(toggle, st.expanded ? s.collapse_label : s.expand_label);
    copy.style.maxHeight = overflows && !st.expanded ? `${limit}px` : "none";
  };
  const observer = new ResizeObserver(measure);
  observer.observe(text);
  const unleave = onLeave(() => observer.disconnect());
  st.stopSummary = () => { observer.disconnect(); unleave(); };
  return h("div", { class: "dc-summary-body" }, copy, toggle);
}

function proposalBlock(b, p, redraw) {
  const answer = apply => busy(async () => {
    let r;
    try { r = await api(`businesses/${b.id}/market-summary/proposal`, { body: { apply } }); }
    catch (e) { if ([404, 409].includes(e.status)) redraw(); throw e; }
    toast(r.said, "success");
    redraw();
  });
  return h("div", { class: "wf-prop dc-prop" },
    h("div", { class: "row spread" }, h("b", null, p.label), p.at ? h("span", { class: "tiny muted" }, ago(p.at)) : null),
    p.why ? h("p", { class: "small dim" }, p.why) : null,
    h("div", { class: "diff", html: lineDiff(p.old || "", p.text || "") }),
    h("div", { class: "dc-actions" },
      h("button", { class: "btn sm primary", tip: p.apply.tip, onclick: answer(true) }, p.apply.label),
      h("button", { class: "btn sm ghost", tip: p.reject.tip, onclick: answer(false) }, p.reject.label)));
}

const phone = () => typeof matchMedia === "function" && matchMedia("(max-width: 760px)").matches;

export function p34Card(b, v, redraw, st = {}, o = {}) {
  const p = v.p34 || {}, pd = b.p34_description || {}, prop = b.description_proposal;
  const reload = o.reload || redraw;
  const again = () => { if (!card.isConnected) { redraw(); return; } card.replaceWith(p34Card(b, v, redraw, st, o)); };
  const card = h("section", { class: `card dc-card dc-p34${st.editing ? " dc-editing" : ""}`, id: "dc-p34", "aria-label": p.title },
    h("div", { class: "dc-head" }, h("h3", null, p.title),
      p.edit && !st.editing ? h("button", { class: "btn sm dc-edit-desc", tip: p.edit.tip, onclick: () => { st.editing = true; again(); } }, p.edit.label) : null),
    prop && prop.text ? descProposalBlock(b, prop, st, reload, o) : null,
    p.paragraph ? h("p", { class: "small dc-para" }, p.paragraph) : null,
    (p.params || []).length && !st.editing ? h("details", { class: "dc-pdet", open: phone() ? null : true },
      h("summary", null, p.params_label),
      h("dl", { class: "kv wf-params dc-params", "aria-label": p.params_label },
        p.params.map(x => [h("dt", null, x.label), h("dd", { class: x.value ? "" : "muted" }, x.value || "—")]))) : null,
    h("p", { class: "small dim dc-compile" }, p.compile),
    p.line ? h("p", { class: "small dc-line" }, p.line) : null,
    p.pending ? pendingBlock(b, p.pending, redraw) : null,
    p.discarded_line ? h("p", { class: "small muted dc-disc" }, p.discarded_line) : null);
  if (st.editing) card.appendChild(editorBlock(b, p, pd, st, o, reload, () => { st.editing = false; again(); }));
  return card;
}

function descProposalBlock(b, prop, st, reload, o) {
  const answer = apply => busy(async () => {
    try { await api(`businesses/${b.id}/description/proposal`, { body: { apply } }); }
    catch (e) { if ([404, 409].includes(e.status)) await reload(); throw e; }
    for (const f of st.fields || []) f._typed = false;
    if (o.dirty) o.dirty(false);
    toast(apply ? prop.applied : prop.rejected, "success");
    await reload();
  });
  const diff = h("div", { class: "diff dc-diff dc-propdiff", html: lineDiff(prop.base ?? (b.description || ""), prop.text) });
  showFirstChange(diff);
  return h("div", { class: "wf-prop dc-prop dc-descprop", "data-proposal": "description" },
    h("div", { class: "row spread" }, h("b", null, prop.title), prop.at ? h("span", { class: "tiny muted" }, ago(prop.at)) : null),
    prop.why ? h("p", { class: "small dim" }, prop.why) : null,
    prop.note ? h("p", { class: "small" }, prop.note) : null,
    diff,
    h("div", { class: "dc-actions" },
      h("button", { class: "btn sm primary dc-apply", tip: prop.apply_tip, onclick: answer(true) }, prop.apply),
      h("button", { class: "btn sm ghost dc-reject", tip: prop.reject_tip, onclick: answer(false) }, prop.reject)));
}

function editorBlock(b, p, pd, st, o, redraw, close) {
  const dirty = () => { if (o.dirty) o.dirty(true); };
  const clean = () => { if (o.dirty) o.dirty(false); };
  const hints = Object.fromEntries((o.params || []).map(x => [x.key, x]));
  const inputs = {};
  const keys = (p.params || []).length ? p.params : (o.params || []);
  const grid = h("div", { class: "grid g2 dc-pgrid" }, keys.map(x => {
    inputs[x.key] = h("input", { type: "text", "data-draft": `p34-param:${x.key}`, value: (b.params || {})[x.key] || "", oninput: dirty });
    return h("div", { class: "field" }, h("label", null, x.label || (hints[x.key] || {}).label || x.key), inputs[x.key],
      (hints[x.key] || {}).hint ? h("div", { class: "hint" }, hints[x.key].hint) : null);
  }));
  const ta = h("textarea", { class: "code dc-ta dc-work", rows: 18, "data-draft": "p34-description", value: b.description || "",
    "aria-label": pd.title || p.title, oninput: dirty });
  const P = p.preview || {};
  const preview = h("div", { class: "md dc-preview", hidden: true });
  const tgl = h("button", { class: "btn sm ghost", tip: P.tip, onclick: () => {
    const showing = !preview.hidden; preview.hidden = showing; ta.hidden = !showing;
    if (!showing) preview.innerHTML = md(ta.value);
    setText(tgl, showing ? P.label : P.back);
    setTip(tgl, showing ? P.tip : P.back_tip);
  } }, P.label);
  const s = steerBox((p.improve || {}).placeholder, "improve");
  st.fields = [ta, ...Object.values(inputs)];
  const W = p.saved || {};
  const done = async (r, fallback) => {
    clean();
    for (const i of [ta, ...Object.values(inputs)]) i._typed = false;
    toast((r && r.said) || fallback, "success");
    await redraw();
  };
  const accepted = pd.differs && pd.accepted_text !== null && pd.accepted_text !== undefined ? (() => {
    const diff = h("div", { class: "diff dc-diff", html: lineDiff(pd.accepted_text || "", b.description || "") });
    showFirstChange(diff);
    return h("div", { class: "dc-acc", "aria-label": pd.accepted_title },
      h("b", null, pd.accepted_title), h("p", { class: "small dim" }, pd.accepted_note), diff);
  })() : null;
  return h("div", { class: "dc-editor" },
    pd.banner ? h("p", { class: "small dc-banner" }, pd.banner) : null,
    b.setup_notice ? h("p", { class: "small dim setupnote" }, b.setup_notice) : null,
    accepted,
    h("div", { class: "dc-sub" }, h("b", null, p.params_label), grid,
      h("div", { class: "dc-actions" }, h("button", { class: "btn sm primary dc-psave", tip: (p.params_save || {}).tip, onclick: busy(async () => {
        const all = Object.entries(inputs).map(([k, i]) => [k, i.value]);
        const changed = all.filter(([k, val]) => val !== ((b.params || {})[k] || ""));
        const r = await api(`businesses/${b.id}/params`, { body: { params: Object.fromEntries(changed.length ? changed : all) } });
        await done(r, W.params);
      }) }, (p.params_save || {}).label))),
    h("div", { class: "dc-sub" }, h("div", { class: "row spread" }, h("b", null, pd.title), tgl), ta, preview,
      pd.cache_warning ? h("p", { class: "small gold dc-cache", role: "note" }, "⚠ ", pd.cache_warning) : null,
      h("div", { class: "dc-actions" },
        h("button", { class: "btn sm primary dc-save", tip: (p.save || {}).tip, onclick: busy(async () => {
          const r = await api(`businesses/${b.id}/description`, { method: "PUT", body: { text: ta.value } });
          await done(r, W.text);
        }) }, (p.save || {}).label),
        h("button", { class: "btn sm dc-improve", tip: (p.improve || {}).tip, onclick: busy(async () => {
          if (o.action && await o.action("improve_description", s.value())) s.clear();
        }) }, (p.improve || {}).label),
        h("button", { class: "btn sm ghost dc-close", tip: (p.close || {}).tip, onclick: () => {
          clean(); for (const i of [ta, ...Object.values(inputs)]) i._typed = false; close();
        } }, (p.close || {}).label)),
      s.el));
}

export function pendingBlock(b, p, after) {
  const A = p.actions || {};
  const op = (a, path) => confirmed({ title: a.confirm_title, text: a.confirm, okText: a.label, okTip: a.tip, steer: false }, async () => {
    let r;
    try { r = await api(`businesses/${b.id}/p34-description/${path}`, { body: path === "send" && p.sig ? { sig: p.sig } : {} }); }
    catch (e) { if (e.status === 409) await after(); throw e; }
    toast(r.said, "success");
    await after();
  });
  return h("div", { class: "dc-pend", "data-pending": "1" },
    h("b", null, p.title), h("p", { class: "small dc-pline" }, p.line),
    (p.warnings || []).length ? h("div", { class: "small dc-warn" }, h("div", { class: "dim" }, p.warnings_label),
      h("ul", null, p.warnings.map(w => h("li", null, w)))) : null,
    h("div", { class: "dc-actions" },
      A.send ? h("button", { class: "btn sm primary dc-send", disabled: A.send.refusal ? true : null, tip: A.send.refusal || A.send.tip,
        onclick: A.send.refusal ? null : op(A.send, "send") }, A.send.label) : null,
      A.discard ? h("button", { class: "btn sm ghost dc-discard", tip: A.discard.tip, onclick: op(A.discard, "discard") }, A.discard.label) : null));
}

export function showFirstChange(box, tries = 20) {
  if (typeof requestAnimationFrame !== "function") return;
  requestAnimationFrame(() => {
    if (!box.isConnected || !box.clientHeight) { if (tries > 0) showFirstChange(box, tries - 1); return; }
    const first = box.querySelector(".a, .d");
    if (!first) return;
    const top = first.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
    box.scrollTop = Math.max(0, top - box.clientHeight / 3);
  });
}
