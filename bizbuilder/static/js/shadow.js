import { h, api, busy, toast, confirmAction, modal, isNum, num, usd, safeUrl } from "./core.js";
import { confidenceLabel } from "./confidence.js";

const opened = new Map();
const cardOpen = new Map();
const pending = new Map();
const money = v => isNum(v) ? usd(v) : "—";
const range = (lo, hi) => isNum(lo) || isNum(hi) ? `${money(lo)} … ${money(hi)}` : "—";
const near = (a, b) => !isNum(a) || Math.abs(a - b) < 1e-9;
const figure = l => isNum(l.value) ? (near(l.low, l.value) && near(l.high, l.value) ? money(l.value)
  : `${money(l.value)} (${range(l.low, l.high)})`) : isNum(l.low) || isNum(l.high) ? range(l.low, l.high)
  : isNum(l.known_value) ? money(l.known_value) : "—";
const chip = (state, text) => text ? h("span", { class: `cy-st s-${state || "idle"}` }, text) : null;
const dot = parts => parts.filter(Boolean).join(" · ");
const qty = q => isNum(q) && Number.isInteger(q) ? String(q) : num(q);

function actionButton(tid, a, reload, cls = "btn sm") {
  const btn = h("button", { class: cls, tip: a.refusal || a.tip, disabled: a.refusal ? true : null,
    onclick: busy(async () => {
      if (a.confirm) {
        const ok = await confirmAction({ title: a.label, text: a.confirm, okText: a.label, okTip: a.tip, steer: false });
        if (!ok) return;
      }
      const r = await api(`portfolios/${tid}/estimate/${a.op}`, { body: a.variant ? { variant: a.variant } : {} });
      toast(r.said, "success");
      if (reload) await reload();
    }) }, a.label);
  return btn;
}

function cell(v) { return h("td", { class: "num" }, v); }

function linesTable(d) {
  const c = d.columns || {};
  return h("div", { class: "tablewrap sh-lines" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, h("th", null, c.key), h("th", { class: "num" }, c.qty), h("th", { class: "num" }, c.predicted),
      h("th", { class: "num" }, c.value), h("th", null, c.basis))),
    h("tbody", null, (d.lines || []).map(l => h("tr", null,
      h("td", null, h("span", { class: "mono" }, l.key), l.title ? h("div", { class: "small dim" }, l.title) : null,
        l.text ? h("div", { class: "small" }, l.text) : null,
        (l.caveats || []).length ? h("ul", { class: "cy-changes small" }, l.caveats.map(x => h("li", null, x))) : null),
      cell(isNum(l.qty_full) && l.qty_full !== l.qty ? `${qty(l.qty)} / ${qty(l.qty_full)}` : qty(l.qty)),
      h("td", { class: "num", title: l.predicted_label || null }, money(l.predicted)),
      cell(figure(l)),
      h("td", { class: "small" }, l.basis_label, l.knowable_label ? h("div", { class: "dim" }, l.knowable_label) : null,
        l.checked_label ? h("div", { class: "dim" }, l.checked_label) : null))))));
}

export function estimateBlock(t, ctx = {}, lines = null) {
  const e = t.estimate;
  if (!e) return null;
  const reload = ctx.reload;
  const box = h("section", { class: "cy-pblock sh-pf", "aria-label": e.aria_label },
    h("div", { class: "sh-head" }, h("h4", null, e.title), e.tracked ? chip(e.state, e.status_label) : null),
    h("p", { class: "sh-hl" }, e.headline),
    e.tracked && e.coverage ? h("div", { class: "small sh-cov" }, e.coverage.label) : null,
    e.tracked && e.size_label ? h("div", { class: "small dim" }, e.size_label) : null,
    (e.caveats || []).length ? h("ul", { class: "cy-changes small" }, e.caveats.map(c => h("li", null, c))) : null,
    e.tracked ? h("div", { class: "small dim" }, dot([e.why_label, e.source_label, e.knowable_label, e.checked_label])) : null,
    (e.actions || []).length ? h("div", { class: "row sh-acts" }, e.actions.map(a => actionButton(t.id, a, reload))) : null,
    (e.also || []).map(x => h("div", { class: "small dim sh-also" },
      h("span", { class: "grow" }, dot([x.label, x.status_label, x.headline, x.coverage_label])),
      (x.actions || []).map(a => actionButton(t.id, a, reload, "btn sm ghost")))));
  if (e.tracked && lines) {
    box.appendChild(linesTable(lines));
  } else if (e.tracked) {
    const key = `${t.id}:${e.variant}`;
    const at = e.shown_at ?? e.changed_at;
    const st = opened.get(key) || { open: false, data: null, at };
    if (st.at !== at) { st.data = null; st.at = at; }
    const slot = h("div");
    const det = h("details", { open: st.open || null }, h("summary", { class: "small" }, e.lines_label), slot);
    const fill = async () => {
      if (!st.data) st.data = await api(`portfolios/${t.id}/estimate?variant=${encodeURIComponent(e.variant)}`);
      slot.replaceChildren(linesTable(st.data));
    };
    det.addEventListener("toggle", () => { st.open = det.open; opened.set(key, st); if (det.open) fill().catch(() => {}); });
    if (st.open) fill().catch(() => {});
    box.appendChild(det);
  }
  return box;
}

async function openTrack(tr, ctx) {
  const d = await api(`portfolios/${tr.trade_id}/estimate?variant=${encodeURIComponent(tr.variant)}`);
  let close = null;
  const link = d.card_link && safeUrl(d.card_link.href, { hash: true });
  close = modal(h("div", { class: "sh-dlg" }, confidenceLabel(tr.confidence, tr.confidence_value),
    estimateBlock({ id: tr.trade_id, estimate: d.estimate }, { reload: async () => { if (close) close(); if (ctx.reload) await ctx.reload(); } }, d),
    h("div", { class: "mfoot" },
      link ? h("a", { class: "btn ghost", href: link, tip: d.card_link.tip, onclick: () => close && close() }, d.card_link.label) : null,
      h("button", { class: "btn", tip: d.close.tip, onclick: () => close && close() }, d.close.label))), { wide: true });
}

export function unplacedCard(u, ctx) {
  const bid = ctx.bid;
  const s = u.setting;
  let want = pending.has(bid) ? pending.get(bid) : s.value;
  const sel = h("select", { "aria-label": s.title, tip: s.tip },
    s.options.map(o => h("option", { value: String(o.value), selected: o.value === want ? true : null }, o.label)));
  sel.value = String(want);
  const save = h("button", { class: "btn sm primary", tip: s.action.tip, disabled: want === s.value ? true : null,
    onclick: busy(async () => {
      const r = await api(`businesses/${bid}/unplaced`, { method: "PUT", body: { per_day: Number(sel.value) } });
      pending.delete(bid);
      toast(r.said, "success");
      if (ctx.reload) await ctx.reload();
    }) }, s.action.label);
  sel.addEventListener("change", () => {
    want = Number(sel.value);
    if (want === s.value) pending.delete(bid); else pending.set(bid, want);
    save.disabled = want === s.value;
  });
  const list = h("div", { class: "sh-list" });
  const drawList = tracks => list.replaceChildren(...tracks.map(tr => h("div", { class: "sh-row" },
    h("div", { class: "grow" }, h("b", null, tr.label), " ", chip(tr.state, tr.status_label), confidenceLabel(tr.confidence, tr.confidence_value),
      h("div", { class: "small" }, tr.headline), h("div", { class: "small dim" }, dot([tr.coverage_label, tr.origin_label]))),
    h("button", { class: "btn sm ghost", tip: tr.open.tip, onclick: busy(() => openTrack(tr, ctx)) }, tr.open.label))));
  drawList(u.tracks || []);
  const more = u.more_action ? h("div", { class: "row sh-more" }, h("span", { class: "small dim" }, u.more_label),
    h("button", { class: "btn sm ghost", tip: u.more_action.tip, onclick: busy(async (ev) => {
      const row = ev.currentTarget.closest(".sh-more");
      const all = await api(`businesses/${bid}/unplaced`);
      drawList(all.tracks || []);
      if (row) row.remove();
    }) }, u.more_action.label)) : null;
  const eng = u.engine || {};
  const retry = eng.action ? h("button", { class: "btn sm", tip: eng.action.tip, onclick: busy(async () => {
    if (eng.action.confirm) {
      const ok = await confirmAction({ title: eng.action.label, text: eng.action.confirm, okText: eng.action.label, okTip: eng.action.tip, steer: false });
      if (!ok) return;
    }
    const r = await api(`businesses/${bid}/unplaced/retry`, { body: {} });
    toast(r.said, "success");
    if (ctx.reload) await ctx.reload();
  }) }, eng.action.label) : null;
  const det = h("details", { class: "card sh-card", open: cardOpen.get(bid) || null },
    h("summary", null, h("b", null, u.label)),
    h("div", { class: "sh-body" },
      u.empty ? [h("p", null, h("b", null, u.empty.label)), h("p", { class: "small dim" }, u.empty.text)] :
        [u.text ? h("p", null, u.text) : null, h("p", { class: "small dim" }, u.about)],
      h("div", { class: "row sh-set" }, h("label", { class: "small" }, s.title), sel, save,
        h("span", { class: "small dim" }, s.tip), h("span", { class: "small dim" }, s.agent_note)),
      eng.label ? h("div", { class: `small sh-eng s-${eng.state || "idle"}` }, eng.label, eng.text ? h("div", { class: "dim" }, eng.text) : null, retry) : null,
      u.next_pick ? h("div", { class: "small dim" }, u.next_pick.label) : null,
      list, more));
  det.addEventListener("toggle", () => cardOpen.set(bid, det.open));
  return det;
}

export function unplacedLine(u) {
  const href = u.href && safeUrl(u.href, { hash: true });
  return h("div", { class: "card sh-line" },
    href ? h("a", { href, class: "lbl" }, u.label) : h("b", null, u.label),
    u.text ? h("p", { class: "small dim" }, u.text) : null,
    (u.rows || []).length ? h("ul", { class: "cy-changes small" }, u.rows.map(r => {
      const to = safeUrl(r.href, { hash: true });
      return h("li", null, to ? h("a", { href: to }, r.business) : r.business, " — ", r.label);
    })) : null);
}
