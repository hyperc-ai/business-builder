import { api, h, toast, busy, busyButton, failed, modal, confirmAction, sw, ago, when, PAGE, stale, onBus, lifecycle,
  debounce, editing, drafts, restoreDrafts, bar, miniSpark } from "./core.js";
import { confirmed } from "./confirmed.js";

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/mymarkets.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/mymarkets.css" }));
}

function fileData(file) {
  return new Promise((resolve, reject) => {
    const rd = new FileReader();
    rd.onload = () => resolve(String(rd.result || "").replace(/^data:[^,]*,/, ""));
    rd.onerror = () => reject(rd.error || new Error("unreadable"));
    rd.readAsDataURL(file);
  });
}

const said = r => {
  if (r && r.said) toast(r.said, r.ok === false ? (r.publication && r.publication.status === "submitted" ? "info" : "error") : "success");
};
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));

const hubLinks = (...links) => {
  const ls = links.filter(l => l && l.url && /^https:\/\//.test(l.url));
  return ls.length ? h("div", { class: "row mm-links small" }, ls.map(l => h("a", { href: l.url, target: "_blank", rel: "noopener noreferrer", tip: l.tip || null }, l.label))) : null;
};

export function gpWaiting(G) {
  const items = ((G && G.items) || []).filter(it => it && /^https:\/\//.test(it.url || ""));
  if (!items.length) return null;
  const note = h("div", { class: "hint gold mm-gp-blocked", role: "status", hidden: true });
  const openAll = () => {
    let blocked = 0;
    for (const it of items) {
      let tab = null;
      try {
        tab = window.open("about:blank", "_blank");
        if (tab) { tab.opener = null; tab.location.replace(it.url); }
      } catch { tab = null; }
      if (!tab) blocked += 1;
    }
    note.textContent = blocked ? String(G.blocked || "").replace("{n}", String(blocked)) : "";
    note.hidden = !blocked;
    if (blocked) toast(note.textContent, "info", 15000);
  };
  return h("div", { class: "mm-gp-wait" },
    h("p", { class: "small gold" }, G.line),
    h("ul", { class: "small mm-gp-list" }, items.map(it => h("li", { "data-cnf": it.id || "" }, it.line,
      it.expires_at ? h("span", { class: "dim" }, ` · ${G.by} ${when(it.expires_at)}`) : null, " ",
      h("a", { href: it.url, target: "_blank", rel: "noopener noreferrer", class: "mm-gp-link", tip: G.tip || null }, G.open, " ↗")))),
    h("button", { type: "button", class: "btn sm mm-gp-all", tip: G.tip || null, onclick: openAll }, G.open_all || G.open),
    note);
}

function imagePicker(spec, onPick) {
  const img = h("img", { class: "mm-preview", alt: "", hidden: true });
  const warn = h("div", { class: "hint mm-warn", hidden: true }, spec.hint);
  let url = null;
  const input = h("input", { type: "file", accept: spec.accept, class: "mm-file", "aria-label": spec.label || spec.upload || "Image",
    onchange: () => {
      if (url) URL.revokeObjectURL(url);
      const f = input.files && input.files[0];
      url = f ? URL.createObjectURL(f) : null;
      img.hidden = !f; if (url) img.src = url;
      warn.hidden = !(f && f.size > spec.max_bytes);
      onPick(f && f.size <= spec.max_bytes ? f : null);
    } });
  return { el: h("div", { class: "mm-picker" }, input, warn, img), clear: () => { if (url) URL.revokeObjectURL(url); } };
}


export async function renderMyMarkets(main) {
  const nav = PAGE.nav;
  stylesheet();
  const v = await api("mymarkets");
  if (stale(nav)) return;
  const box = h("div", { class: "mm-page" });
  main.appendChild(box);
  drawMine(box, v, nav);
}

function drawMine(box, v, nav) {
  const redraw = nv => {
    if (stale(nav) || !box.isConnected) return;
    const saved = drafts(box);
    drawMine(box, nv, nav);
    restoreDrafts(box, saved);
  };
  const subs = v.submissions, roy = v.royalties, byom = v.byom;
  const gpBox = gpWaiting(v.group_prices);
  put(box,
    h("div", { class: "pagehead" }, h("div", { class: "grow" }, h("h1", null, v.title), h("p", { class: "sub" }, v.sub))),
    v.detail ? h("div", { class: "banner info" }, h("div", null, v.detail)) : null,
    v.username ? h("p", { class: "small dim mm-user" }, v.username) : null,
    v.totals ? h("div", { class: "card mm-totals" }, h("div", { class: "mm-line" }, v.totals.line),
      v.totals.earned ? h("div", { class: "small mm-earned-total" }, v.totals.earned) : null,
      v.totals.earned_split ? h("div", { class: "small mm-earned-split" }, v.totals.earned_split) : null,
      h("div", { class: "small dim" }, v.totals.payouts), v.totals.sales ? h("div", { class: "small gold" }, v.totals.sales) : null) : null,
    (v.markets || []).length ? h("div", { class: "mm-list" }, v.markets.map(m => marketCard(m, redraw)))
      : (v.available && !v.detail ? h("p", { class: "muted" }, v.none) : null),
    gpBox ? h("div", { class: "card mm-gp-card" }, h("h3", null, v.group_prices.title), gpBox) : null,
    subs ? h("div", { class: "card mm-subs" }, h("h3", null, subs.title), subs.rows.length ? table(subs.head,
      subs.rows.map(s => [when(s.at), s.permalink && s.permalink.url ? h("a", { href: s.permalink.url,
        target: "_blank", rel: "noopener noreferrer" }, s.name) : s.name, s.status, s.version, s.note])) : h("p", { class: "muted" }, subs.none)) : null,
    roy ? h("div", { class: "card mm-roy" }, h("h3", null, roy.title), roy.rows.length ? h("div", null,
      roy.total ? h("p", null, h("b", null, roy.total)) : null,
      table(roy.head, roy.rows.map(e => [when(e.at), e.market, e.event, e.points == null ? "—" : Number(e.points).toFixed(2)]))) :
      h("p", { class: "muted" }, roy.none)) : null,
    byom ? h("div", { class: "card mm-byom" }, h("h3", null, byom.title), byom.rows.length ?
      table(byom.head, byom.rows.map(r => [r.name, when(r.at), r.submission, byom.claim && r.id ? h("button", { class: "btn sm mm-claim", tip: byom.claim_tip || null,
        onclick: busy(() => import("./build.js").then(b => b.claimMarket(r.id))) }, byom.claim) : null])) : h("p", { class: "muted" }, byom.none)) : null);
}

function table(head, rows) {
  return h("div", { class: "mm-tablewrap" }, h("table", { class: "t mm-table" },
    h("thead", null, h("tr", null, head.map(x => h("th", null, x)))),
    h("tbody", null, rows.map(r => h("tr", null, r.map((c, i) => h("td", { "data-th": head[i] || "" }, c ?? "—")))))));
}

function priceBoxV2(m, P, redraw) {
  const key = k => `mm:${m.id}:${k}`;
  const mode = h("select", { class: "mm-select mm-mode", "aria-label": P.modes.label, "data-draft": key("mode") },
    P.modes.options.map(o => h("option", { value: o.value }, o.label)));
  mode.value = P.mode;
  const price = h("input", { type: "text", inputmode: "decimal", value: P.manual, "data-draft": key("manual"), class: "mm-price", "aria-label": P.manual_label });
  const terms = h("input", { type: "checkbox" });
  const manualRow = h("div", { class: "mm-manual" }, h("label", null, P.manual_label), price, h("div", { class: "hint" }, P.bounds),
    P.terms && P.terms.needed ? h("label", { class: "mm-check" }, terms, h("span", null, P.terms.label)) : null);
  const sync = () => { manualRow.hidden = mode.value !== "manual"; };
  mode.addEventListener("change", sync); sync();
  return h("div", { class: "field mm-pricebox mm-pricev2" }, h("label", null, P.modes.label), mode, manualRow,
    P.note ? h("div", { class: "hint" }, P.note) : null,
    h("button", { class: "btn sm primary", onclick: busy(async () => {
      const body = { price_mode: mode.value, price: price.value, terms: terms.checked, terms_needed: !!(P.terms && P.terms.needed) };
      const r = await api(`mymarkets/${encodeURIComponent(m.id)}`, { method: "PATCH", body });
      said(r); redraw(r); }) }, P.save));
}

function priceFactsV2(P) {
  if (P.kind === "derivative") return h("div", { class: "small mm-derivative" }, P.line);
  return h("div", { class: "mm-pricefacts" },
    P.assessed ? h("div", { class: "small mm-assessed" }, P.assessed) : null,
    P.spark ? h("div", { class: "mm-spark", tip: P.spark.label }, miniSpark(P.spark.series, { w: 120, h: 28, label: P.spark.label, cls: "mm-sparkline" })) : null);
}

function marketCard(m, redraw) {
  const key = k => `mm:${m.id}:${k}`;
  const P = m.price_v2 || null;
  const short = h("input", { type: "text", maxlength: 200, value: m.text.short, "data-draft": key("short"), "aria-label": m.text.short_label });
  const long = h("textarea", { rows: 6, value: m.text.long, "data-draft": key("long"), "aria-label": m.text.long_label });
  long.value = m.text.long;
  const price = h("input", { type: "text", inputmode: "decimal", value: m.price.text, "data-draft": key("price"), class: "mm-price", "aria-label": m.price.field });
  const terms = h("input", { type: "checkbox" });
  let file = null;
  const pick = imagePicker({ ...m.image, label: m.image.upload }, f => { file = f; up.disabled = !f; });
  const up = h("button", { class: "btn sm", disabled: true, onclick: busy(async () => {
    if (!file) return;
    const r = await api(`mymarkets/${encodeURIComponent(m.id)}/image`, { method: "PUT", body: { data: await fileData(file) } });
    said(r); redraw(r); }) }, m.image.upload);
  const edit = m.editable ? h("details", { class: "mm-edit" }, h("summary", null, m.text.edit),
    h("div", { class: "field" }, h("label", null, m.text.short_label), short),
    h("div", { class: "field" }, h("label", null, m.text.long_label), long),
    h("div", { class: "row mm-btns" },
      m.text.summary ? h("button", { class: "btn sm ghost", tip: m.text.summary.tip, onclick: () => {
        short.value = m.text.summary.short; long.value = m.text.summary.long; short.focus(); } }, m.text.summary.label) : null,
      h("button", { class: "btn sm primary", onclick: busy(async () => {
        const r = await api(`mymarkets/${encodeURIComponent(m.id)}`, { method: "PATCH", body: { short: short.value, long: long.value } });
        said(r); redraw(r); }) }, m.text.save)),
    P ? (P.kind === "root" ? priceBoxV2(m, P, redraw) : null) :
      h("div", { class: "field mm-pricebox" }, h("label", null, m.price.field), price, h("div", { class: "hint" }, m.price.hint),
        m.price.sales ? h("div", { class: "hint gold" }, m.price.sales) : null,
        h("label", { class: "mm-check" }, terms, h("span", null, m.terms.label)),
        h("button", { class: "btn sm primary", onclick: busy(async () => {
          const r = await api(`mymarkets/${encodeURIComponent(m.id)}`, { method: "PATCH", body: { price: price.value, terms: terms.checked } });
          said(r); redraw(r); }) }, m.price.save)),
    h("div", { class: "field" }, h("label", null, m.image.upload), pick.el, h("div", { class: "hint" }, m.image.hint),
      h("div", { class: "row mm-btns" }, up, m.image.url ? h("button", { class: "btn sm ghost", onclick: busy(async () => {
        const r = await api(`mymarkets/${encodeURIComponent(m.id)}/image`, { method: "DELETE" }); said(r); redraw(r); }) }, m.image.remove) : null))) : null;
  const reviewsBox = h("div", { class: "mm-reviews-body" });
  const reviews = h("details", { class: "mm-reviews", ontoggle: async e => {
    if (!e.currentTarget.open || reviewsBox.childElementCount) return;
    try {
      const r = await api(`mymarkets/${encodeURIComponent(m.id)}/reviews`);
      reviewsBox.replaceChildren(...(r.reviews.length ? r.reviews.map(x => h("div", { class: "mm-review" },
        h("div", { class: "small" }, h("span", { class: "gold" }, x.stars), " ", h("span", { class: "dim" }, `${x.by} · ${x.at}`)),
        x.text ? h("div", { class: "small mm-text" }, x.text) : null)) : [h("p", { class: "small muted" }, r.none)]));
    } catch (err) { failed(err); }
  } }, h("summary", null, m.reviews_label), reviewsBox);
  const rec = m.reconcile;
  return h("section", { class: "card mm-card", "aria-label": m.name },
    h("div", { class: "mm-head" },
      m.image.url ? h("img", { class: "mm-thumb", src: m.image.url, alt: "" }) : null,
      h("div", { class: "mm-headtext" }, h("h3", null, m.name),
        h("div", { class: "mm-chips" }, h("span", { class: "chip" }, m.listing_label), h("span", { class: "chip" }, m.version),
          h("span", { class: "chip mm-pricechip" }, P ? P.label : m.price.label), m.access_label ? h("span", { class: "chip mm-access" }, m.access_label) : null),
        hubLinks(m.permalink, m.manage))),
    P ? priceFactsV2(P) : null,
    h("div", { class: "mm-facts small" }, h("div", null, m.sales), h("div", null, m.rating), h("div", null, m.installs)),
    m.earned ? h("div", { class: "small mm-earned" }, m.earned) : null,
    m.family ? h("div", { class: "small dim mm-family" }, m.family) : null,
    h("div", { class: "mm-outcomes" }, h("div", { class: "small" }, m.outcomes.line),
      m.outcomes.by_version.length ? h("ul", { class: "small dim mm-byv" }, m.outcomes.by_version.map(x => h("li", null, x))) : null,
      h("button", { class: "btn sm", disabled: !!rec.refusal, tip: rec.refusal || rec.tip, onclick: busy(async () => {
        const r = await api(`mymarkets/${encodeURIComponent(m.id)}/reconcile`, { body: {} });
        said(r);
        if (r.run_id) import("./console.js").then(c => c.openRun(r.run_id)).catch(() => {});
      }) }, rec.label),
      rec.refusal ? h("div", { class: "hint" }, rec.refusal) : null),
    m.in_review.length ? h("ul", { class: "small mm-review-list" }, m.in_review.map(x => h("li", null, x.line,
      x.notes ? h("div", { class: "dim mm-text" }, x.notes) : null))) : null,
    m.versions.length ? h("details", { class: "mm-versions" }, h("summary", null, m.versions_label),
      h("ul", { class: "small" }, m.versions.map(x => h("li", null, x.line, x.notes ? h("div", { class: "dim mm-text" }, x.notes) : null)))) : null,
    edit, reviews,
    m.actions.length ? h("div", { class: "row mm-btns mm-actions" }, m.actions.map(a => h("button", {
      class: "btn sm" + (a.danger ? " danger" : ""), tip: a.refusal || a.tip, disabled: !!a.refusal,
      onclick: confirmed({ title: a.label, text: a.confirm, okText: a.label, danger: !!a.danger, steer: false }, async () => {
        const r = await api(`mymarkets/${encodeURIComponent(m.id)}/listing`, { body: { action: a.op } });
        said(r); redraw(r);
      }) }, a.label))) : null);
}


const FOLLOW = ["publishing", "business", "runs"];
let dialogOpen = 0;

const focusKey = el => { const a = document.activeElement; return a && el.contains(a) ? (a.dataset && a.dataset.focus) || "card" : null; };
function refocus(el, key) {
  if (!key) return;
  const t = key === "card" ? null : el.querySelector(`[data-focus="${key}"]`);
  if (t && !t.disabled) t.focus({ preventScroll: true });
  else { el.setAttribute("tabindex", "-1"); el.focus({ preventScroll: true }); }
}

export async function publishCard(b) {
  stylesheet();
  const card = h("section", { class: "card mm-pub", "aria-label": "Publish" });
  const nav = PAGE.nav;
  let last = null;
  const draw = async () => {
    if (stale(nav) || dialogOpen) return;
    const v = await api(`businesses/${b.id}/publish`);
    if (stale(nav) || dialogOpen) return;
    const sig = JSON.stringify(v);
    if (sig === last) return;
    last = sig;
    const key = focusKey(card);
    const saved = drafts(card);
    fillPublish(card, b, v, draw);
    restoreDrafts(card, saved);
    refocus(card, key);
  };
  await draw();
  const life = lifecycle(card);
  const soon = debounce(() => { if (life.alive() && card.isConnected && !editing(card)) draw().catch(() => {}); }, 800);
  life.on(onBus("state", ev => { if (ev.business_id === b.id && FOLLOW.includes(ev.text)) soon(); }));
  if (typeof window !== "undefined") {
    const back = () => { if (last && last.includes('"group_prices":{')) soon(); };
    window.addEventListener("focus", back);
    life.on(() => window.removeEventListener("focus", back));
  }
  return card;
}

function fillPublish(card, b, v, draw) {
  const p = v.publication, pk = v.pack;
  put(card,
    h("h3", null, v.title),
    h("p", { class: "small dim" }, v.intro),
    p ? h("p", { class: "small mm-state" }, h("b", null, p.line), p.at ? h("span", { class: "dim" }, ` · ${ago(p.at)}`) : null) :
      h("p", { class: "small muted" }, v.never),
    p ? hubLinks(p.permalink, p.manage) : null,
    p && p.note ? h("p", { class: "small mm-text" }, p.note) : null,
    p && p.warnings.length ? h("ul", { class: "small gold" }, p.warnings.map(w => h("li", null, w))) : null,
    p ? gpWaiting(p.group_prices) : null,
    v.running ? h("p", { class: "small" }, h("a", { href: "#", class: "gold", "data-focus": "run", onclick: e => {
      e.preventDefault(); import("./console.js").then(c => c.openRun(v.running.run_id)).catch(() => {}); } }, v.running.label)) : null,
    v.intent ? h("p", { class: "small gold" }, v.intent.line, h("span", { class: "dim" }, ` · ${ago(v.intent.at)}`)) : null,
    pk ? h("div", { class: "mm-pack" }, h("div", { class: "small" + (pk.status === "failed" ? " neg" : "") }, pk.line),
      pk.pct != null ? bar(pk.pct) : null,
      pk.problems.length ? h("ul", { class: "small neg" }, pk.problems.map(x => h("li", null, x))) : null) : null,
    v.refusal ? h("p", { class: "small gold" }, v.refusal) : null,
    h("button", { class: "btn primary", "data-focus": "open", disabled: !!v.refusal, tip: v.refusal || v.open_tip,
      onclick: () => openDialog(b, v.dialog, draw) }, v.open));
}

export async function openPublish(b) {
  stylesheet();
  try {
    const v = await api(`businesses/${b.id}/publish`);
    if (v.refusal) { toast(v.refusal, "error"); return; }
    openDialog(b, v.dialog, () => {});
  } catch (e) { failed(e); }
}

function openDialog(b, d, after) {
  const L = d.listing;
  const sel = (opts, value, label) => {
    const s = h("select", { class: "mm-select", "aria-label": label },
      opts.map(o => h("option", { value: o.value, disabled: !!o.disabled }, o.label)));
    s.value = value;
    return s;
  };
  const opts = d.target.options || [];
  const target = opts.length ? sel(opts, d.target.value, d.target.label) : null;
  const chosen = () => (target && opts.find(o => o.value === target.value)) || null;
  const price = h("input", { type: "text", inputmode: "decimal", class: "mm-price", disabled: !!d.price.disabled, "aria-label": d.price.label,
    value: d.price.value });
  const priceHint = h("div", { class: "hint" }, d.price.hint);
  const terms = h("input", { type: "checkbox" });
  const V2 = d.price.modes ? d.price : null;
  const modeSel = V2 ? sel(V2.modes.options, (V2.choice || {}).mode || "dynamic", V2.modes.label) : null;
  if (modeSel) modeSel.classList.add("mm-mode");
  const derivLine = h("p", { class: "small mm-derivative", hidden: true });
  const modeWrap = V2 ? h("div", { class: "mm-modewrap" }, modeSel, h("div", { class: "hint" }, V2.modes.hint || "")) : null;
  const manualWrap = V2 ? h("div", { class: "mm-manual" }, h("label", null, V2.manual_label), price, h("div", { class: "hint" }, V2.bounds),
    V2.formal ? h("div", { class: "hint" }, V2.formal) : null) : null;
  const termsLabel = d.terms ? h("label", { class: "mm-check mm-terms" }, terms, h("span", null, d.terms.label)) : null;
  const choiceOf = () => { const o = chosen(); return (o && o.pricing) || (V2 && V2.new) || null; };
  const syncPrice = () => {
    if (!V2) return;
    const c = choiceOf() || {};
    const deriv = c.kind === "derivative";
    derivLine.hidden = !deriv; derivLine.textContent = deriv ? c.line || "" : "";
    modeWrap.hidden = deriv;
    manualWrap.hidden = deriv || modeSel.value !== "manual";
    if (termsLabel) termsLabel.hidden = deriv;
  };
  if (modeSel) modeSel.addEventListener("change", syncPrice);
  const GR = d.groups;
  const grpBoxes = GR ? GR.options.map(o => h("input", { type: "checkbox", value: o.value, "data-grp": o.value })) : [];
  const syncGroups = () => { const n = grpBoxes.filter(c => c.checked).length; grpBoxes.forEach(c => { c.disabled = !c.checked && n >= (GR.max || 20); }); };
  grpBoxes.forEach(c => c.addEventListener("change", syncGroups));
  const GP = GR && GR.prices ? GR.prices : null;
  const gpRows = GP ? GR.options.map(o => {
    const mode = h("select", { class: "mm-gp-mode", "data-gp": o.value, "aria-label": `${GP.label}: ${o.label}` },
      GP.options.map(x => h("option", { value: x.value }, x.label)));
    const amt = h("input", { type: "text", inputmode: "decimal", class: "mm-gp-price", placeholder: "0.00", hidden: true,
      "aria-label": String(GP.custom || "").replace("{group}", o.label) });
    mode.addEventListener("change", () => { amt.hidden = mode.value !== "custom"; });
    return { id: o.value, mode, amt, row: h("div", { class: "row mm-gp", hidden: true }, h("span", { class: "small mm-gp-name" }, o.label), mode, amt) };
  }) : [];
  const gpDeriv = GP ? h("p", { class: "small dim mm-gp-deriv", hidden: true }, GP.derivative || "") : null;
  const gpDerivative = () => ((choiceOf() || {}).kind === "derivative");
  const syncGP = () => {
    if (!GP) return;
    const deriv = gpDerivative();
    gpDeriv.hidden = !deriv || !grpBoxes.some(c => c.checked);
    gpRows.forEach((r, i) => { r.row.hidden = deriv || !grpBoxes[i].checked; });
  };
  grpBoxes.forEach(c => c.addEventListener("change", syncGP));
  const pack = h("input", { type: "checkbox", checked: !!d.pack.value, disabled: !d.pack.available });
  const keep = h("input", { type: "checkbox", checked: true });
  const keepLabel = h("span");
  const keepRow = h("div", { class: "mm-keep", hidden: true }, h("label", { class: "mm-check" }, keep, keepLabel),
    h("div", { class: "hint" }, d.pack.keep_hint || ""));
  const replace = h("input", { type: "checkbox" });
  const replaceLabel = h("span");
  const replaceHint = h("div", { class: "hint" });
  const replaceRow = h("div", { class: "mm-replace", hidden: true }, h("label", { class: "mm-check" }, replace, replaceLabel), replaceHint);
  const model = sel(d.model.options, d.model.value, d.model.label);
  const modelWarn = h("div", { class: "hint gold" });
  const syncModel = () => { const w = (d.model.plan_words || {})[model.value]; modelWarn.textContent = w || ""; modelWarn.hidden = !w; };
  model.addEventListener("change", syncModel); syncModel();
  const access = d.access ? sel(d.access.options, d.access.value, d.access.label) : null;
  const C = d.categories;
  const cats = C ? C.options.map(o => h("input", { type: "checkbox", value: o.value, "data-cat": o.value })) : [];
  const syncCats = () => { const n = cats.filter(c => c.checked).length; cats.forEach(c => { c.disabled = !c.checked && n >= C.max; }); };
  const setCats = vals => { cats.forEach(c => { c.checked = (vals || []).includes(c.value); }); syncCats(); };
  cats.forEach(c => c.addEventListener("change", syncCats));
  if (C) setCats(C.value);
  const N = d.notes;
  const notesLabel = h("label", null, N.label);
  const notes = h("textarea", { class: "mm-notes", rows: 3, maxlength: N.max, placeholder: N.placeholder, "aria-label": N.label });
  const notesMin = Number(N.min) || 0;
  const notesCount = h("div", { class: "hint mm-notes-count", "aria-live": "polite", hidden: !notesMin });
  const notesLen = () => [...notes.value.split(/\s+/).filter(Boolean).join(" ")].length;
  const fillNotes = (t, n) => String(t || "").replaceAll("{min}", String(notesMin)).replaceAll("{n}", String(n));
  const notesRequired = () => notesMin > 0 && (!access || (N.required_access || []).includes(access.value));
  const syncNotes = () => {
    const req = notesRequired();
    notes.toggleAttribute("required", req);
    notes.setAttribute("aria-required", String(req));
    if (req) notes.setAttribute("minlength", String(notesMin)); else notes.removeAttribute("minlength");
    if (notesMin) notesCount.textContent = fillNotes(N.count, notesLen());
  };
  notes.addEventListener("input", syncNotes);
  if (access) access.addEventListener("change", syncNotes);
  const steer = h("textarea", { rows: 2, "aria-label": d.steer.label });
  let file = null;
  const pick = imagePicker(d.image, f => { file = f; });
  const syncPack = () => { const o = chosen(); keepRow.hidden = !(o && o.keep) || pack.checked; };
  const imgCurrent = d.image.current ? h("div", { class: "hint" }, d.image.current) : null;
  const syncTarget = moved => {
    const o = chosen(), upd = !!(o && o.value !== "new");
    if (imgCurrent) imgCurrent.hidden = !upd;
    priceHint.textContent = upd ? d.price.update_hint : d.price.hint;
    if (V2) {
      const c = choiceOf() || {};
      if (moved) { modeSel.value = c.mode || "dynamic"; price.value = c.price || ""; }
      syncPrice();
    } else if (moved) price.value = o ? o.price : "0";
    keepLabel.textContent = (o && o.keep) || "";
    replaceRow.hidden = !(o && o.replace);
    if (o && o.replace) { replaceLabel.textContent = o.replace.label; replaceHint.textContent = o.replace.hint; }
    if (moved) replace.checked = false;
    if (moved && access) access.value = (o && o.access) || "public";
    syncNotes();
    if (moved && C) setCats((o && o.categories) || []);
    const nl = upd ? d.notes.label : (d.notes.label_new || d.notes.label);
    notesLabel.textContent = nl; notes.setAttribute("aria-label", nl);
    syncPack();
    syncGP();
    syncSubmit();
  };
  if (target) target.addEventListener("change", () => syncTarget(true));
  pack.addEventListener("change", syncPack);
  const errs = h("div", { class: "banner error mm-errs", hidden: true, role: "alert" });
  const submit = h("button", { class: "btn primary", disabled: !!L.refusal, tip: L.refusal || d.submit.tip, onclick: busy(async () => {
    errs.hidden = true;
    if (notesRequired() && notesLen() < notesMin) {
      errs.replaceChildren(h("div", { class: "mm-text" }, fillNotes(N.required, notesLen())));
      errs.hidden = false;
      notes.focus();
      return;
    }
    try {
      let image = null;
      if (file) image = (await api(`businesses/${b.id}/publish/image`, { body: { data: await fileData(file) } })).sha;
      const body = { target: target ? target.value : "new", price: price.value, terms: terms.checked, model: model.value,
        notes: notes.value, steer: steer.value, pack: pack.checked, keep_pack: keep.checked, replace_listing: replace.checked, image };
      if (V2) body.price_mode = modeSel.value;
      if (GR) body.groups = grpBoxes.filter(c => c.checked).map(c => c.value);
      if (GP && !gpDerivative()) body.group_prices = Object.fromEntries(gpRows.filter((r, i) => grpBoxes[i].checked && r.mode.value !== "public")
        .map(r => [r.id, { mode: r.mode.value, price: r.amt.value }]));
      if (access) body.access = access.value;
      if (C) body.categories = cats.filter(c => c.checked).map(c => c.value);
      const r = await api(`businesses/${b.id}/publish`, { body });
      pick.clear(); close();
      if (r.ok === false && r.detail) toast(r.detail, "error"); else said(r);
      if (r.run_id) import("./console.js").then(c => c.openRun(r.run_id)).catch(() => {});
    } catch (e) {
      errs.replaceChildren(h("div", { class: "mm-text" }, String(e.message || e)));
      errs.hidden = false;
      errs.scrollIntoView({ block: "nearest" });
    }
  }) }, d.submit.label);
  const syncSubmit = () => {
    const privateDraft = access && access.value === "private";
    submit.textContent = (privateDraft && d.submit.private_label) || d.submit.label;
    const tip = L.refusal || (privateDraft && d.submit.private_tip) || d.submit.tip;
    submit.dataset.tip = tip;
    submit.setAttribute("title", tip);
  };
  if (access) access.addEventListener("change", syncSubmit);
  const field = (label, ...kids) => h("div", { class: "field" }, h("label", null, label), ...kids);
  const body = h("div", { class: "mm-dialog" },
    h("h2", null, d.title),
    d.store_missing ? h("div", { class: "banner info" }, h("div", null, d.store_missing)) : null,
    target ? field(d.target.label, target) : d.target.note ? h("p", { class: "small gold" }, d.target.note) : null,
    h("div", { class: "field mm-listing" }, h("label", null, L.label),
      L.refusal ? h("div", { class: "banner warn" }, h("div", null, L.refusal, " ", h("a", { href: L.link, onclick: () => close() }, L.link_label))) : null,
      h("div", { class: "mm-card-preview" }, h("b", null, L.short), L.long ? h("div", { class: "small dim mm-text mm-clamp" }, L.long) : null),
      h("div", { class: "hint" }, L.hint, " ", L.refusal ? null : h("a", { href: L.link, onclick: () => close() }, L.link_label)),
      replaceRow),
    h("div", { class: "grid g2 mm-two" },
      V2 ? h("div", { class: "field mm-pricev2" }, h("label", null, V2.modes.label), derivLine, modeWrap, manualWrap,
        d.price.sales ? h("div", { class: "hint gold" }, d.price.sales) : null, termsLabel) :
        field(d.price.label, price, priceHint, d.price.sales ? h("div", { class: "hint gold" }, d.price.sales) : null, termsLabel),
      field(d.model.label, model, h("div", { class: "hint" }, d.model.hint), modelWarn)),
    access ? field(d.access.label, access, h("div", { class: "hint" }, d.access.hint)) : null,
    GR ? h("fieldset", { class: "field mm-groups" }, h("legend", null, GR.label),
      h("div", { class: "mm-catlist" }, GR.options.map((o, i) => h("label", { class: "mm-check mm-grp" }, grpBoxes[i], h("span", null, o.label)))),
      h("div", { class: "hint" }, GR.hint),
      GP ? h("div", { class: "mm-gprices" }, h("div", { class: "small" }, h("b", null, GP.label)), gpDeriv, gpRows.map(r => r.row),
        h("div", { class: "hint" }, GP.hint, " ", GP.bounds || "")) : null) : null,
    C ? h("fieldset", { class: "field mm-cats" }, h("legend", null, C.label),
      h("div", { class: "mm-catlist" }, C.options.map((o, i) => h("label", { class: "mm-check mm-cat" }, cats[i], h("span", null, o.label)))),
      h("div", { class: "hint" }, C.hint)) : null,
    h("div", { class: "field" }, h("label", { class: "mm-check" }, pack, h("span", null, d.pack.label)),
      h("div", { class: "hint" }, d.pack.hint), keepRow),
    field(d.image.label, d.image.disabled ? h("div", { class: "hint" }, d.image.disabled_hint || "") : pick.el,
      d.image.disabled ? null : h("div", { class: "hint" }, d.image.hint), imgCurrent),
    h("div", { class: "field mm-notes-field" }, notesLabel, notes, notesCount, N.hint ? h("div", { class: "hint" }, N.hint) : null),
    field(d.steer.label, steer),
    errs,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", onclick: () => { pick.clear(); close(); } }, d.cancel), submit));
  dialogOpen += 1;
  const close = modal(body, { wide: true, onClose: () => { pick.clear(); dialogOpen = Math.max(0, dialogOpen - 1); after(); } });
  syncTarget(false);
}


export async function shareCard(b) {
  stylesheet();
  const card = h("section", { class: "card mm-share", "aria-label": "Sharing" });
  const draw = v => {
    put(card, h("h3", null, v.title), h("p", { class: "small dim" }, v.what),
      v.applies ? h("div", null,
        sw(v.label, v.on, async on => {
          try { const r = await api(`businesses/${b.id}/share-outcomes`, { method: "PUT", body: { on } }); said(r); draw(r); }
          catch (e) { failed(e); draw(await api(`businesses/${b.id}/share-outcomes`)); }
        }, v.tip),
        v.default ? h("div", { class: "hint" }, v.default) : null,
        h("p", { class: "small mm-counts" }, v.counts),
        v.error ? h("p", { class: "small gold" }, v.error) : null,
        v.forget ? h("button", { class: "btn sm ghost", tip: v.forget.tip,
          onclick: confirmed({ title: v.forget.label, text: v.forget.confirm, okText: v.forget.label, danger: true, steer: false }, async () => {
            const r = await api(`businesses/${b.id}/share-outcomes/forget`, { body: {} }); said(r); draw(r);
          }) }, v.forget.label) : null)
        : h("p", { class: "small muted" }, v.na));
  };
  const v = await api(`businesses/${b.id}/share-outcomes`);
  if (!v.applies) return null;
  draw(v);
  return card;
}
