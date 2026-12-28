import { api, h, md, toast, modal, busy, guard, confirmAction, steerBox, sw, setText, setTip, lineDiff, copyButton, usd,
  signedUsd, num, int, ago, llmCost, STATUS_TEXT, PAGE, stale, safeUrl } from "./core.js";
import { G } from "./app.js";
import * as appModule from "./app.js";
import { openRun } from "./console.js";

const openCreatedBusiness = bid => {
  if (typeof appModule.openCreatedBusiness === "function") return appModule.openCreatedBusiness(bid);
  location.hash = `#/b/${encodeURIComponent(bid)}/tasks`;
  appModule.refreshBusinesses().catch(() => {});
};

const REPLY_MAX = 2_000_000;

export async function renderMarket(box, b, V) {
  const nav = PAGE.nav;
  const ap = h("div", { class: "ap-slot" });
  const apDone = import("./applicability.js").then(x => x.renderApplicability(ap, b)).catch(e => {
    if (e && e.status === 404 && /unknown business/i.test(String(e.message || ""))) throw e;
    ap.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e)));
  });
  const sc = h("div", { class: "sc-slot" });
  const scDone = import("./scheme.js").then(x => x.renderScheme(sc, b)).catch(e => {
    if (e && e.status === 404 && /unknown business/i.test(String(e.message || ""))) throw e;
    sc.replaceChildren(h("div", { class: "banner error" }, String((e && e.message) || e)));
  });
  const dsDone = import("./descriptions.js").then(async x => ({ x, v: await x.load(b) })).catch(e => {
    if (e && e.status === 404 && /unknown business/i.test(String(e.message || ""))) throw e;
    return { error: e };
  });
  const bc = h("div", { class: "bc-slot" });
  const bcDone = import("./changes.js").then(x => x.renderChanges(bc, b)).catch(() => bc.replaceChildren());
  const licDone = api(`businesses/${b.id}/license`).then(r => (r && r.license) || null).catch(() => null);
  const [m, , , ds, lic] = await Promise.all([api(`businesses/${b.id}/market`), apDone, scDone, dsDone, licDone, bcDone]);
  if (stale(nav)) return;
  const st = V.mk || (V.mk = {});
  const redraw = () => V.redraw();
  const failedCard = ds.error ? h("div", { class: "banner error" }, String((ds.error && ds.error.message) || ds.error)) : null;
  const licCard = licenseCard(lic);
  box.append(bc);
  if (licCard) box.append(licCard);
  box.append(ds.x ? ds.x.summaryCard(b, ds.v, st.summary || (st.summary = {}), redraw) : failedCard,
    sc,
    ds.x ? ds.x.p34Card(b, ds.v, redraw, st.p34 || (st.p34 = {}), descOpts(b, V)) : null,
    lineItemCard(b, m, st, redraw),
    h("div", { class: "wf-mkgrid" }, feasibilityCard(m)),
    ap,
    familyCard(b, m),
    assistantCard(b, m, st, redraw));
  const ps = V.params || new URLSearchParams();
  if (ps.get("show") === "description" && st.shownDesc !== location.hash) {
    st.shownDesc = location.hash; st.scrollDesc = true;
    if (ps.get("edit") === "1" && !(st.p34 || {}).editing) { (st.p34 ||= {}).editing = true; redraw(); return; }
  }
  if (st.scrollDesc) {
    const card = box.querySelector("#dc-p34");
    if (card && typeof requestAnimationFrame === "function") {
      st.scrollDesc = false;
      const go = (n = 20) => requestAnimationFrame(() => { if (card.isConnected) card.scrollIntoView({ block: "start" }); else if (n > 0) go(n - 1); });
      go();
    }
  }
}

function descOpts(b, V) {
  return {
    params: (G.boot && G.boot.params) || [],
    dirty: on => { V.dirty = !!on; },
    reload: async () => {
      try { const nb = await api(`businesses/${b.id}`); if (V.bid === nb.id && !V.left) V.b = nb; }
      catch (e) { if (e && e.status === 404) throw e; }
      V.redraw();
    },
    action: async (action, steer) => {
      const r = await api(`businesses/${b.id}/action`, { body: { action, steer } });
      if (r.ok === false) { toast(r.detail || "Not started", "error"); return false; }
      toast("Robot instructed — watch it in the thinking console.", "success");
      if (r.run_id) openRun(r.run_id);
      return true;
    },
  };
}

function licenseCard(lic) {
  if (!lic) return null;
  const more = lic.buy_more && safeUrl(lic.buy_more.url) ? lic.buy_more : null;
  if (!lic.line && !lic.copies_line && !more) return null;
  return h("div", { class: `banner ${lic.line ? "warn" : "info"} wf-license` }, h("div", null,
    lic.line ? h("div", { class: "wf-license-line" }, lic.line) : null,
    lic.copies_line || more ? h("div", { class: "small wf-license-copies" }, lic.copies_line || "", lic.copies_line && more ? " · " : "",
      more ? h("a", { href: safeUrl(more.url), target: "_blank", rel: "noopener noreferrer", tip: more.tip || null }, more.label) : null) : null));
}

function lineItemCard(b, m, st, redraw) {
  const again = focus => {
    if (!card.isConnected) { redraw(); return; }
    const n = lineItemCard(b, m, st, redraw), f = (card.replaceWith(n), focus && n.querySelector(focus));
    if (f) f.focus();
  };
  const card = h("div", { class: "card wf-li" },
    h("div", { class: "row spread" },
      h("h3", { style: { margin: 0 } }, m.line_item_title || "Decision line item",
        h("span", { class: `badge plain wf-srcb ${m.line_item_source || "none"}`, tip: m.source_text }, m.source_label)),
      m.line_item_at ? h("span", { class: "tiny muted" }, `changed ${ago(m.line_item_at)}`) : null),
    h("p", { class: "small dim" }, m.source_text));
  if (m.proposal) card.appendChild(proposalBlock(b, m, redraw));
  if (st.editing) {
    const ta = h("textarea", { class: "code wf-lita", rows: 10, "data-draft": "line-item", value: m.line_item, "aria-label": "The decision line item (markdown)" });
    const preview = h("div", { class: "md wf-lipreview", hidden: true });
    const tgl = h("button", { class: "btn sm ghost", tip: "Show the line item formatted, as P34 and the robot read it", onclick: () => {
      const showing = !preview.hidden;
      preview.hidden = showing;
      if (!showing) preview.innerHTML = md(ta.value);
      setText(tgl, showing ? "Preview" : "Hide preview");
      setTip(tgl, showing ? "Show the line item formatted, as P34 and the robot read it" : "Hide the formatted preview");
    } }, "Preview");
    card.append(ta, preview, h("div", { class: "row", style: { marginTop: ".6rem" } },
      h("button", { class: "btn primary", tip: "P34 reads it at the next fit; changing the key or the decision usually needs new tables", onclick: busy(async () => {
        const r = await api(`businesses/${b.id}/line-item`, { method: "PUT", body: { text: ta.value } });
        st.editing = false; ta._typed = false;
        toast(r.stored === "unchanged" ? "No change — the line item is the same." : "Saved — P34 reads it at the next fit.", "success");
        redraw();
      }) }, "Save for this business"),
      h("button", { class: "btn", tip: "Keep this business as it is and try the edited line item in a new variant of the same market", onclick: () => variantDialog(b, m, { lineItem: ta.value }) }, "Try it as a variant"),
      tgl,
      h("button", { class: "btn ghost", tip: "Close the editor without saving", onclick: () => { st.editing = false; ta._typed = false; again(".wf-edit"); } }, "Cancel")));
  } else {
    card.append(h("div", { class: "md wf-litext", html: md(m.line_item) }),
      h("div", { class: "row", style: { marginTop: ".6rem" } },
        h("button", { class: "btn wf-edit", tip: "Edit the line item: save it for this business, or try it as a variant", onclick: () => { st.editing = true; again("textarea.wf-lita"); } }, "Edit"),
        h("button", { class: "btn ghost", tip: "Let the AI write a line item from the description, the parameters, the discovery notes and the tables' columns — you see it as a proposal first", onclick: busy(async () => {
          const r = await api(`businesses/${b.id}/line-item/generate`, { body: {} });
          if (!r.changed) { toast("The AI proposes the same line item — nothing to change."); return; }
          st.gen = r;
          again(".wf-prop .btn.primary");
        }) }, "Generate with AI")));
  }
  if (st.gen) card.appendChild(generatedBlock(b, m, st, redraw, again));
  return card;
}

const diffCount = (a, r) => `+${a} line${a === 1 ? "" : "s"} · −${r} line${r === 1 ? "" : "s"}`;

function proposalBlock(b, m, redraw) {
  const p = m.proposal;
  const answer = apply => busy(async () => {
    try { await api(`businesses/${b.id}/line-item/proposal`, { body: { apply } }); }
    catch (e) { if ([404, 409].includes(e.status)) redraw(); throw e; }
    toast(apply ? "Applied — P34 reads it at the next fit." : "Rejected — the line item stays as it is.", "success");
    redraw();
  });
  return h("div", { class: "wf-prop" },
    h("div", { class: "row spread" }, h("b", null, p.label), h("span", { class: "tiny muted" }, diffCount(p.added || 0, p.removed || 0), p.at ? ` · ${ago(p.at)}` : "")),
    p.why ? h("p", { class: "small dim" }, p.why) : null,
    h("div", { class: "diff", html: lineDiff(m.line_item, p.text) }),
    h("div", { class: "row", style: { marginTop: ".5rem" } },
      h("button", { class: "btn sm primary", tip: "Use the robot's line item (green lines added, red removed); robots then only propose changes to it", onclick: answer(true) }, "Apply"),
      h("button", { class: "btn sm ghost", tip: "Throw the proposal away — the line item stays as it is", onclick: answer(false) }, "Reject")));
}

function generatedBlock(b, m, st, redraw, again) {
  const g = st.gen;
  return h("div", { class: "wf-prop" },
    h("div", { class: "row spread" }, h("b", null, "The AI's line item"), h("span", { class: "tiny muted" }, diffCount(g.added || 0, g.removed || 0))),
    g.why ? h("p", { class: "small dim" }, g.why) : null,
    h("div", { class: "diff", html: lineDiff(m.line_item, g.text) }),
    h("div", { class: "row", style: { marginTop: ".5rem" } },
      h("button", { class: "btn sm primary", tip: "Save the AI's line item for this business (green lines added, red removed)", onclick: busy(async () => {
        await api(`businesses/${b.id}/line-item`, { method: "PUT", body: { text: g.text } });
        st.gen = null;
        toast("Saved — P34 reads it at the next fit.", "success");
        redraw();
      }) }, "Apply"),
      h("button", { class: "btn sm", tip: "Try the AI's line item in a new variant of this market instead", onclick: () => variantDialog(b, m, { lineItem: g.text }) }, "Try it as a variant"),
      h("button", { class: "btn sm ghost", tip: "Throw the AI's line item away — nothing changes", onclick: () => { st.gen = null; again(".wf-edit"); } }, "Reject")));
}

function feasibilityCard(m) {
  const f = m.feasibility || {}, r = f.readiness || {}, d = f.discovery || {};
  const chip = (n, cls, word, tip) => n ? h("span", { class: `badge ${cls}`, tip }, `${n} ${word}`) : null;
  return h("div", { class: "card wf-feas" }, h("h3", null, "Feasibility"),
    h("div", { class: "row", style: { gap: ".4rem" } }, h("b", null, f.label),
      chip(r.pass, "s-green", "pass", "P34 data checks the tables pass"), chip(r.warn, "s-amber", "warn", "P34 data checks with a warning"),
      chip(r.fail, "HARD", "fail", "P34 data checks the tables fail"), chip(r.todo, "s-grey", "to do", "P34 data checks not run yet")),
    f.text ? h("p", { class: "small dim", style: { marginTop: ".4rem" } }, f.text) : null,
    d.exists && d.excerpt ? h("details", { class: "wf-disc" }, h("summary", { tip: "Show the start of the robot's discovery notes (research/discovery.md)" }, "Discovery notes"),
      h("div", { class: "md small", html: md(d.excerpt) })) : null);
}

function familyCard(b, m) {
  const rows = m.family || [];
  const cols = [["Variant", ""], ["Stage", ""], ["Menus", "num"], ["Selected / menu", "num"], ["Predicted / menu", "num"], ["Placed", "num"],
    ["Realized", "num"], ["Realized ÷ predicted", "num"], ["Robot spend 7 d", "num"], ["P34 fits 7 d", "num"], ["Held by siblings", "num"], ["", ""]];
  const ratio = x => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);
  const count = x => (Number.isInteger(x) ? int(x) : num(x));
  const table = rows.length > 1 ? h("div", { class: "tablewrap", style: { marginTop: ".6rem" } }, h("table", { class: "t wf-family" },
    h("thead", null, h("tr", null, cols.map(([l, c]) => h("th", { class: c }, l)))),
    h("tbody", null, rows.map(r => h("tr", { class: r.is_self ? "wf-cur" : "", title: r.label },
      h("td", null, h("b", null, r.name), r.is_self ? h("span", { class: "badge s-blue", style: { marginLeft: ".35rem" } }, "this one") : null,
        r.variant_label ? h("div", { class: "small gold" }, r.variant_label) : null,
        r.line_item_excerpt ? h("div", { class: "tiny muted wf-liex" }, r.line_item_excerpt) : null),
      h("td", { class: "small" }, r.stage_title, h("div", { class: "tiny muted" }, STATUS_TEXT[r.status] || r.status)),
      h("td", { class: "num" }, int(r.menus_ok), r.menus_failed ? h("div", { class: "tiny neg" }, `${r.menus_failed} failed`) : null),
      h("td", { class: "num" }, count(r.median_selected_per_menu)),
      h("td", { class: "num" }, usd(r.median_predicted_per_menu)),
      h("td", { class: "num" }, int(r.placed_portfolios)),
      h("td", { class: "num " + ((r.realized_pnl || 0) >= 0 ? "pos" : "neg") }, signedUsd(r.realized_pnl)),
      h("td", { class: "num" }, ratio(r.realized_vs_predicted)),
      h("td", { class: "num" }, llmCost(r.robot_spend_7d)),
      h("td", { class: "num" }, int(r.p34_fits_7d)),
      h("td", { class: "num" }, r.held_by_siblings === null || r.held_by_siblings === undefined ? "—" : int(r.held_by_siblings)),
      h("td", null, r.is_self ? null : h("a", { class: "btn sm ghost", href: `#/b/${r.id}/market`, tip: `Open “${r.name}”` }, "Open"))))))) : null;
  return h("div", { class: "card" },
    h("div", { class: "row spread" }, h("h3", { style: { margin: 0 } }, "Experiments in this market"),
      h("button", { class: "btn sm primary", tip: "Copy this business onto the same market with another line item, to compare the two menu by menu",
        onclick: () => variantDialog(b, m, { lineItem: m.line_item }) }, "New variant")),
    table, m.family_footer ? h("p", { class: "small dim", style: { marginTop: ".6rem" } }, m.family_footer) : null);
}

function variantDialog(b, m, { lineItem = "", description = null } = {}) {
  const name = h("input", { type: "text", maxlength: 80, placeholder: `${b.name} · B` });
  const label = h("input", { type: "text", maxlength: 80, placeholder: "e.g. B — bundles across sessions" });
  const li = h("textarea", { class: "code wf-vli", rows: 9, "aria-label": "The variant's line item" });
  li.value = lineItem;
  const steer = steerBox("What should this variant try first? The robot reads it once.", null);
  let copy = true, start = false;
  const go = h("button", { class: "btn primary", tip: "Create the variant — nothing runs unless “Start it now” is on", onclick: busy(async () => {
    const body = { name: name.value, variant_label: label.value, line_item: li.value, copy_data: copy, start, steer: steer.value() };
    if (description) body.description = description;
    const nb = await api(`businesses/${b.id}/variants`, { body });
    go._done = true;
    close();
    toast(`Variant “${nb.name}” created${start ? " — its robot starts now" : ""}.`, "success");
    openCreatedBusiness(nb.id);
  }) }, "Create variant");
  const close = modal(h("div", null, h("h2", null, "New variant"),
    h("p", { class: "small dim" }, "A copy of this business on the same market that tries another line item. It joins this market's experiments, so the two can be compared menu by menu."),
    description ? h("div", { class: "banner info small" }, h("div", null, "It starts with the business description from the assistant's reply.")) : null,
    h("div", { class: "grid g2" },
      h("div", { class: "field" }, h("label", null, "Name"), name, h("div", { class: "hint" }, "Empty: this business's name with the label.")),
      h("div", { class: "field" }, h("label", null, "Label"), label, h("div", { class: "hint" }, "Short, shown next to the name — what this variant tries."))),
    h("div", { class: "field" }, h("label", null, "Decision line item"), li),
    h("div", { class: "stack", style: { margin: ".6rem 0" } },
      h("div", null, sw("Copy the data collected so far", true, v => { copy = v; }, "On: the variant starts with this business's tables, data status and collectors (paused). Off: it collects its own from scratch")),
      h("div", null, sw("Start it now", false, v => { start = v; }, "On: the variant's robot starts right away. Off: nothing runs until you press Start robot on it"),
        m.variant_start_note ? h("div", { class: "tiny muted", style: { marginTop: ".25rem" } }, m.variant_start_note) : null)),
    steer.el,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: "Close without creating a variant", onclick: () => close() }, "Cancel"), go)));
}

function assistantCard(b, m, st, redraw) {
  const again = focus => {
    if (!card.isConnected) { redraw(); return; }
    const n = assistantCard(b, m, st, redraw), f = (card.replaceWith(n), focus && n.querySelector(focus));
    if (f) f.focus();
  };
  const read = async text => {
    if (!text.trim()) { toast("The reply is empty.", "error"); return; }
    if (text.length > REPLY_MAX) { toast("The reply is too long for one file — paste only the .md the assistant returned.", "error"); return; }
    st.imp = await api(`businesses/${b.id}/contract/import`, { body: { text } });
    st.paste = false;
    again(".wf-import summary, .wf-import .btn");
  };
  const file = h("input", { type: "file", accept: ".md,.markdown,.txt,text/markdown,text/plain", class: "wf-file", tip: "The .md file the assistant returned" });
  file.onchange = guard(async () => {
    const f = file.files && file.files[0];
    file.value = "";
    if (f) await read(await f.text());
  });
  const card = h("div", { class: "card" }, h("h3", null, "Work on it with another assistant"),
    h("p", { class: "small dim" }, "Download this business as one .md file — the description and the line item to refine, the current state as context — and work on it with ChatGPT or another assistant. Bring its reply back here: every change is shown before anything is applied."),
    h("div", { class: "row" },
      h("a", { class: "btn sm", href: m.export_url, download: "", tip: "Download the business as one .md file for another assistant (no keys, no passwords)" }, "Download .md"),
      copyButton("Copy .md", "Copy the whole .md to paste into a chat with another assistant (no keys, no passwords)",
        () => api(`businesses/${b.id}/contract.md?inline=1`), { cls: "btn sm", done: "Copied — paste it into the assistant's chat." }),
      h("label", { class: "btn sm wf-upload", tip: "Upload the .md file the assistant returned — every change is shown before anything is applied" }, "Upload .md", file),
      h("button", { class: "btn sm ghost wf-paste", "aria-expanded": st.paste ? "true" : "false", tip: "Paste the assistant's reply instead of uploading a file",
        onclick: () => { st.paste = !st.paste; again(st.paste ? "textarea.wf-reply" : ".wf-paste"); } }, st.paste ? "Hide the paste box" : "Paste the reply")));
  if (st.paste) {
    const ta = h("textarea", { class: "code wf-reply", rows: 8, "data-draft": "contract-reply", placeholder: "Paste the assistant's whole reply here — the complete .md file, with its “# EDIT 1” and “# EDIT 2” headings", "aria-label": "The assistant's reply" });
    card.append(ta, h("div", { class: "row", style: { marginTop: ".5rem" } },
      h("button", { class: "btn sm primary", tip: "Read the reply and show what it would change — nothing is applied yet", onclick: busy(async () => { await read(ta.value); ta._typed = false; }) }, "Read the reply")));
  }
  if (st.imp) card.appendChild(importBlock(b, m, st, redraw, again));
  return card;
}

function importBlock(b, m, st, redraw, again) {
  const r = st.imp;
  const desc = r.description, item = r.line_item, params = (r.params && r.params.changed) || {};
  const plabel = Object.fromEntries((m.params || []).map(p => [p.key, p.label]));
  const part = (title, p, before, open) => h("details", { class: "wf-part", open: open || null },
    h("summary", { tip: `Show or hide the changes to the ${title.toLowerCase()}` }, h("b", null, title), " ",
      h("span", { class: "small " + (p.changed ? "gold" : "muted") }, p.changed ? diffCount(p.added || 0, p.removed || 0) : "unchanged")),
    p.changed ? h("div", { class: "diff", html: lineDiff(before, p.text) }) : null);
  const changes = [];
  if (desc && desc.changed) changes.push(`- **Business description**: ${diffCount(desc.added || 0, desc.removed || 0)}`);
  for (const [k, [was, now]] of Object.entries(params)) changes.push(`- **${plabel[k] || k}**: “${was || "—"}” → “${now || "—"}”`);
  if (item && item.changed) changes.push(`- **Decision line item**: ${diffCount(item.added || 0, item.removed || 0)}`);
  const apply = h("button", { class: "btn sm primary", disabled: changes.length ? null : true,
    tip: changes.length ? "Apply every change listed here to this business — asks to confirm" : "The reply changes nothing here", onclick: busy(async () => {
      const ok = await confirmAction({ title: "Apply the assistant's changes to this business?", text: changes.join("\n"), okText: "Apply", steer: false,
        okTip: "Write these changes into this business — the robot and P34 use them from the next run and fit" });
      if (!ok) return;
      const body = {};
      if (desc && desc.changed) body.description = desc.text;
      if (item && item.changed) body.line_item = item.text;
      const res = await api(`businesses/${b.id}/contract/apply`, { body });
      st.imp = null;
      toast((res.applied || []).length ? `Applied: ${res.applied.join(", ").replace(/_/g, " ")}.` : "Nothing changed — it was already the same.", "success");
      redraw();
    }) }, "Apply to this business");
  return h("div", { class: "wf-import" },
    (r.warnings || []).length ? h("div", { class: "banner warn" }, h("div", null, h("b", null, "Before you apply"), h("ul", { class: "small" }, r.warnings.map(w => h("li", null, w))))) : null,
    desc ? part("Business description", desc, b.description || "", false) : null,
    Object.keys(params).length ? h("table", { class: "t wf-pchanges" }, h("tr", null, h("th", null, "Parameter"), h("th", null, "Now"), h("th", null, "In the reply")),
      Object.entries(params).map(([k, [was, now]]) => h("tr", null, h("td", { class: "small" }, plabel[k] || k), h("td", { class: "small muted" }, was || "—"), h("td", { class: "small" }, now || "—")))) : null,
    item ? part("Decision line item", item, m.line_item, true) : null,
    h("div", { class: "row", style: { marginTop: ".6rem" } }, apply,
      h("button", { class: "btn sm", tip: "Keep this business as it is and start a variant with the reply's line item and description",
        onclick: () => variantDialog(b, m, { lineItem: item ? item.text : m.line_item, description: desc && desc.changed ? desc.text : null }) }, "Create a variant from it"),
      h("button", { class: "btn sm ghost", tip: "Forget this reply — nothing changes", onclick: () => { st.imp = null; again(".wf-paste"); } }, "Discard")));
}
