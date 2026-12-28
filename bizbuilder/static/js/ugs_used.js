import { api, h, busy, failed, toast, when, safeUrl } from "./core.js";

function link(url, text, tip) {
  const u = safeUrl(url);
  return u ? h("a", { href: u, target: "_blank", rel: "noopener noreferrer", tip }, text) : h("span", null, text);
}

function plural(n, w) { return w.replace("{calls}", String(n)).replace("{s}", n === 1 ? "" : "s"); }

function untrustedEl(r, w) {
  const last = r.last_call_at ? ` · ${w.last} ${when(r.last_call_at)}` : "";
  return h("li", { class: "ugs-used-row", "data-service": r.service_id },
    h("div", null,
      link(r.page_url, `${r.name} (${r.service_id})`, w.page_tip),
      r.owner ? h("span", null, " by ", link(r.owner_url, "@" + r.owner, w.owner_tip)) : null),
    h("div", { class: "small dim" }, plural(r.calls, w.calls).replace("{credits}", r.credits), last),
    (r.how || []).map(t => h("div", { class: "small dim" }, t)));
}

function untrustedBlock(d, w) {
  const unt = d.untrusted || [];
  if (!unt.length) return null;
  const lim = d.limit_url && safeUrl(d.limit_url);
  return h("section", { class: "ugs-used-untrusted" },
    h("h3", null, w.untrusted_title || ""),
    h("p", { class: "small dim" }, w.untrusted_intro || ""),
    h("ul", { class: "ugs-used-list" }, unt.map(r => untrustedEl(r, w))),
    lim ? h("a", { class: "btn sm ghost", href: lim, target: "_blank", rel: "noopener noreferrer" }, w.untrusted_limit) : null);
}

function rowEl(r, w, reload) {
  const used = r.calls ? plural(r.calls, w.calls).replace("{credits}", r.credits) : w.never;
  const last = r.last_call_at ? ` · ${w.last} ${when(r.last_call_at)}` : "";
  const decided = r.decided_at ? ` · ${when(r.decided_at)}` + (r.decided_by ? ` (${r.decided_by})` : "") : "";
  return h("li", { class: "ugs-used-row", "data-service": r.service_id },
    h("div", null,
      link(r.page_url, `${r.name} (${r.service_id})`, w.page_tip),
      r.owner ? h("span", null, " by ", link(r.owner_url, "@" + r.owner, w.owner_tip)) : null),
    h("div", { class: "small dim" }, r.decision_words, decided, r.price ? ` · ${r.price} per call` : ""),
    h("div", { class: "small dim" }, used, last),
    h("div", { class: "row", style: { margin: ".3rem 0" } },
      r.can_stop ? h("button", { class: "btn sm", tip: w.stop_tip, onclick: busy(async () => {
        try {
          const out = await api(`ugs/used/${encodeURIComponent(r.business_id)}/${encodeURIComponent(r.service_id)}/stop`, { body: {} });
          toast(out.said || "", "info");
          await reload();
        } catch (e) { failed(e); }
      }) }, w.stop) : null,
      r.review_url && safeUrl(r.review_url) ? h("a", { class: "btn sm ghost", href: safeUrl(r.review_url), target: "_blank", rel: "noopener noreferrer", tip: w.review_tip }, w.review) : null));
}

async function render(el) {
  let d;
  try { d = await api("ugs/used"); } catch (e) { el.replaceChildren(); failed(e); return; }
  const w = d.words || {};
  const by = new Map();
  for (const r of d.rows || []) {
    if (!by.has(r.business_id)) by.set(r.business_id, { name: r.business_name, rows: [] });
    by.get(r.business_id).rows.push(r);
  }
  const reload = () => render(el);
  el.replaceChildren(
    h("h2", null, w.title || ""),
    h("p", { class: "small dim" }, w.intro || ""),
    by.size ? h("div", null, [...by.values()].map(g => h("section", { class: "ugs-used-biz" },
      h("h3", null, g.name),
      h("ul", { class: "ugs-used-list" }, g.rows.map(r => rowEl(r, w, reload)))))) : h("p", { class: "small dim" }, w.none || ""),
    untrustedBlock(d, w));
}

window.ugsUsed = async (el) => { if (el) await render(el); };
for (const el of document.querySelectorAll(".ugs-used:empty")) window.ugsUsed(el);
