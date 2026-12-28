import { api, h, toast, modal, busy, guard, badges, sw, setText, setTip, safeUrl, PAGE, stale, steerBox, failed } from "./core.js";
import { G, refreshBusinesses } from "./app.js";
import * as appModule from "./app.js";

const openCreatedBusiness = bid => {
  if (typeof appModule.openCreatedBusiness === "function") return appModule.openCreatedBusiness(bid);
  location.hash = `#/b/${encodeURIComponent(bid)}/tasks`;
  appModule.refreshBusinesses().catch(() => {});
};

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/build.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/build.css" }));
}

const ICONS = { byom: "✎", agent: "✦", store: "▦" };

export function openBuild() {
  stylesheet();
  const a = document.activeElement;
  const opener = a && a !== document.body ? a : null;
  const w = (G.boot && G.boot.build) || {};
  const L = w.link || {};
  const input = h("input", { type: "text", id: "bd-linkin", inputmode: "url", autocomplete: "off", spellcheck: "false", class: "bd-linkin",
    placeholder: L.placeholder || "", "aria-label": L.label || "", "data-draft": "build:link" });
  const go = h("button", { class: "btn sm bd-linkgo", tip: L.tip || null, onclick: busy(async () => {
    if (!input.value.trim()) { input.focus(); return; }
    await openLink({ link: input.value.trim() });
  }) }, L.button || "");
  input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); go.click(); } });
  const option = o => {
    let act;
    if (o.key === "store") {
      const url = safeUrl(o.url);
      act = url ? h("a", { class: "btn primary bd-go", href: url, target: "_blank", rel: "noopener noreferrer", tip: o.tip || null,
        onclick: () => close() }, o.button) : null;
    } else if (o.key === "agent") {
      act = h("button", { class: "btn primary bd-go", tip: o.tip || null, onclick: busy(() => setupDialog("prompt", opener, PAGE.nav)) }, o.button);
    } else {
      act = h("button", { class: "btn primary bd-go", tip: o.tip || null, autofocus: true, onclick: () => byomDialog() }, o.button);
    }
    return h("section", { class: `bd-opt bd-${o.key}`, "aria-labelledby": `bd-${o.key}-t` },
      h("div", { class: "bd-ico", "aria-hidden": "true" }, ICONS[o.key] || "+"),
      h("div", { class: "row spread bd-head" }, h("h3", { id: `bd-${o.key}-t` }, o.title), o.badge ? h("span", { class: "bd-badge" }, ...badges([o.badge])) : null),
      h("p", { class: "small dim bd-text" }, o.text),
      o.none ? h("p", { class: "tiny muted bd-none" }, o.none) : null,
      act ? h("div", { class: "bd-act" }, act) : null);
  };
  const docs = w.docs && safeUrl(w.docs.url) ? h("a", { class: "small bd-docs", href: safeUrl(w.docs.url), target: "_blank", rel: "noopener noreferrer", tip: w.docs.tip || null }, w.docs.label) : null;
  const close = modal(h("div", { class: "bd" },
    h("h2", null, w.title || ""),
    w.intro ? h("p", { class: "dim small" }, w.intro) : null,
    h("div", { class: "bd-opts" }, (w.options || []).map(option)),
    h("div", { class: "bd-link" }, h("label", { class: "small", for: "bd-linkin" }, L.label || ""),
      h("div", { class: "row bd-linkrow" }, input, go),
      L.hint ? h("div", { class: "hint" }, L.hint) : null),
    h("div", { class: "mfoot" }, docs, h("span", { class: "grow" }), h("button", { class: "btn ghost", onclick: () => close() }, "Close"))), { wide: true });
  return close;
}

export function openFromAddress(params, nav = PAGE.nav) {
  if (stale(nav)) return;
  if (params.get("agent")) return guard(setupDialog)(params.get("agent") === "paste" ? "paste" : "prompt", null, nav);
  if (params.get("draft") && params.get("scout") === "1") return guard(startScout)(params.get("draft"));
  if (params.get("draft")) return guard(byomDialog)({ draftId: params.get("draft"), nav });
  if (params.get("byom") === "1") return guard(byomDialog)({ nav });
  if (params.get("m"))
    return guard(openLink)({ market_id: params.get("m"), version: params.get("v") ? Number(params.get("v")) : null, k: params.get("k") || null },
      nav, params.get("run") === "1" ? "run" : "claim");
  return openBuild();
}

async function openLink(body, nav = PAGE.nav, mode = "claim") {
  const r = await api("store/link", { body });
  if (stale(nav)) return;
  await claimDialog(r.market, "", { version: r.version, k: r.k, line: r.line }, mode);
}

async function setupDialog(tab = "prompt", opener = null, nav = PAGE.nav) {
  const { openSetupDialog } = await import("./setup.js");
  if (stale(nav)) return;
  await openSetupDialog({ tab, opener, nav, onCreated: res => {
    G.catalog = null;
    openCreatedBusiness(res.business_id);
  } });
}

async function byomDialog({ draftId = null, draft = null, nav = PAGE.nav } = {}) {
  stylesheet();
  if (!G.boot?.build?.byom?.add_start) {
    try { G.boot = await api("bootstrap"); } catch {  }
    if (stale(nav)) return;
  }
  const w = (G.boot && G.boot.build && G.boot.build.byom) || {};
  if (!draft && draftId) {
    try { draft = (await api(`byom/drafts/${encodeURIComponent(draftId)}`)).draft; }
    catch (e) { toast(e.message, "error", 9000); }
    if (stale(nav)) return;
  }
  const name = h("input", { type: "text", class: "bd-byname", placeholder: w.name_placeholder || "", "aria-label": w.name || "" });
  const desc = h("textarea", { rows: 8, class: "bd-bydesc", placeholder: w.desc_placeholder || "", "aria-label": w.desc || "" });
  if (draft) { name.value = draft.name || ""; desc.value = draft.description || ""; }
  let launch = null;
  let submitting = false;
  let closedWhileSubmitting = false;
  const close = modal(h("div", { class: "bd-byom" }, h("h2", null, w.title || ""),
    draft && draft.words ? h("p", { class: "small gold bd-from" }, draft.words.from_store) : null,
    h("div", { class: "field" }, h("label", null, w.name || ""), name),
    h("div", { class: "field" }, h("label", null, w.desc || ""), desc),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: w.cancel_tip || null, onclick: () => close() }, w.cancel || ""),
      h("button", { class: "btn primary bd-bygo", tip: w.add_start_tip || null, onclick: busy(async () => {
        submitting = true;
        closedWhileSubmitting = false;
        name.readOnly = desc.readOnly = true;
        try {
          if (!launch) {
            const body = { name: name.value.trim(), description: desc.value.trim() };
            if (draft) body.draft_id = draft.id;
            const m = await api("byom", { body });
            launch = { market_id: m.id, name: body.name, intro: body.description, start: true };
            G.catalog = null;
          }
          if (closedWhileSubmitting) {
            if (w.kept) toast(w.kept, "info", 8000);
            return;
          }
          const b = await api("businesses", { body: launch });
          const visible = close.box.isConnected && !stale(nav);
          close();
          if (visible) {
            toast(w.added_started, "success", 8000);
            openCreatedBusiness(b.id);
          } else {
            refreshBusinesses().catch(() => {});
          }
        } finally {
          submitting = false;
          name.readOnly = desc.readOnly = !!launch;
        }
      }) }, w.add_start || ""))),
    { onClose: () => {
      if (submitting) closedWhileSubmitting = true;
      else if (launch && w.kept) toast(w.kept, "info", 8000);
      if (draft && !launch && !submitting) {
        api(`byom/drafts/${encodeURIComponent(draft.id)}/consume`, { body: { outcome: "dismissed" } }).catch(() => {});
      }
    } });
  return close;
}

let draftAsked = false;
export async function offerPendingDraft(nav = PAGE.nav) {
  if (draftAsked) return;
  draftAsked = true;
  let r;
  try { r = await api("byom/drafts/pending"); } catch { return; }
  if (!r || !r.draft || stale(nav) || document.querySelector("#overlay .modal")) return;
  if (r.draft.scout_run) return startScout(r.draft.id);
  await byomDialog({ draft: r.draft, nav });
}

export async function claimMarket(mid) {
  await claimDialog(await api(`markets/${encodeURIComponent(mid)}`));
}

const CLAIM_FIELD_WAIT_MS = 1500;
let claimOpening = false;

export async function claimDialog(m, intro = "", pick = null, mode = "claim") {
  if (claimOpening) return;
  stylesheet();
  if (!m.claim) {
    try { m = await api(`markets/${encodeURIComponent(m.id)}`); } catch {  }
  }
  const C = m.claim || {};
  const run = mode === "run";
  const gate = m.store && m.store.claim && m.store.claim.ok === false ? m.store.claim : null;
  let refused = gate ? gate.refusal : null;
  const name = h("input", { type: "text", value: m.name, maxlength: 80, "aria-label": C.name_label || null });
  const s = steerBox(C.steer_placeholder || "");
  s.el.open = true;
  let start = C.start !== false;
  const modelBox = h("div", { class: "rm-claim" });
  let model = null;
  const field = import("./robotmodels.js").then(rm => rm.claimField(m)).then(f => { model = f; modelBox.replaceChildren(f.el); }).catch(() => {});
  claimOpening = true;
  try { await Promise.race([field, new Promise(r => setTimeout(r, CLAIM_FIELD_WAIT_MS))]); } finally { claimOpening = false; }
  const label = () => (start ? C.add_start : C.add) || "";
  const tip = () => (refused ? (C.buy ? C.buy_first || refused : refused) : (start ? C.add_start_tip : C.add_tip)) || null;
  const go = h("button", { class: "btn primary bd-add", disabled: refused ? true : null, tip: tip(), onclick: busy(async () => {
    const body = { market_id: m.id, name: name.value, intro, steer: s.value(), start };
    if (model && model.value()) body.robot_model = model.value();
    if (pick && pick.version) body.version = pick.version;
    if (pick && pick.k) body.link_key = pick.k;
    const b = await api("businesses", { body });
    go._done = true;
    close(); G.catalog = null;
    toast(start ? C.added_started : C.added, "success", 8000);
    openCreatedBusiness(b.id);
  }) }, label());
  const banner = h("div", { class: "bd-gate" });
  const bought = async said => {
    const fresh = await api(`markets/${encodeURIComponent(m.id)}` + (pick && pick.k ? `?k=${encodeURIComponent(pick.k)}` : ""));
    const g = fresh.store && fresh.store.claim && fresh.store.claim.ok === false ? fresh.store.claim : null;
    refused = g ? g.refusal : null;
    go.disabled = !!refused;
    setTip(go, tip());
    banner.replaceChildren(...(refused ? [h("div", { class: "banner warn" }, h("div", null, refused)), B ? buyBlock(B, m, pick, bought, buyLink) : null].filter(Boolean) : []));
    if (said) toast(said, "success", 8000);
    if (!refused) go.focus({ preventScroll: true });
  };
  const B = C.buy;
  const buyLink = gate && gate.buy && safeUrl(gate.buy.url) ? gate.buy : null;
  if (refused) banner.replaceChildren(h("div", { class: "banner warn" }, h("div", null, refused,
      !B && buyLink ? [" ", h("a", { class: "bd-buy", href: safeUrl(buyLink.url), target: "_blank", rel: "noopener noreferrer", tip: buyLink.tip || null }, buyLink.label)] : null)),
    ...(B ? [buyBlock(B, m, pick, bought, buyLink)] : []));
  const close = modal(h("div", { class: "bd-claim" + (run ? " bd-run" : "") },
    h("h2", null, (run ? C.title_run : C.title) || m.name),
    pick && pick.line ? h("p", { class: "small gold bd-pickline" }, pick.line) : null,
    h("p", { class: "dim small bd-intro" }, (run ? C.intro_run : C.intro) || ""),
    h("div", { class: "field" }, h("label", null, C.name_label || ""), name),
    modelBox,
    s.el,
    h("div", { class: "bd-start" }, sw(C.start_label || "", start, v => {
      start = v;
      setText(go, label());
      setTip(go, tip());
    }, C.start_tip || "")),
    h("p", { class: "tiny muted bd-spend" }, C.spending || ""),
    m.store && m.store.sharing ? h("p", { class: "tiny muted bd-sharing" }, m.store.sharing) : null,
    C.copies_line || C.buy_more ? moreBlock(C, m, pick) : null,
    banner,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: C.cancel_tip || null, onclick: () => close() }, C.cancel || ""), go)));
}

function buyBlock(B, m, pick, onBought, link) {
  const W = B.words || {};
  const status = h("p", { class: "small gold bd-buystatus", role: "status", hidden: true });
  const err = h("div", { class: "banner error bd-buyerr", role: "alert", hidden: true });
  const out = h("p", { class: "small bd-buyout", hidden: true });
  let timer = 0, tries = 0, pid = null, live = true;
  const box = h("section", { class: "bd-buyblock", "aria-label": B.title || null });
  const stop = () => { live = false; clearTimeout(timer); };
  const say = (words, url = null, urlLabel = null) => {
    status.hidden = !words; status.textContent = words || "";
    out.hidden = !url;
    out.replaceChildren(...(url ? [h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, urlLabel || url)] : []));
  };
  const fail = e => {
    const body = e && e.body && e.body.detail;
    const top = body && body.topup && safeUrl(body.topup.url) ? body.topup : null;
    err.replaceChildren(h("div", null, String((e && e.message) || e),
      top ? [" ", h("a", { class: "bd-topup", href: safeUrl(top.url), target: "_blank", rel: "noopener noreferrer", tip: top.tip || null }, top.label)] : null,
      refusalLink(e)));
    err.hidden = false;
  };
  const poll = async () => {
    if (!live || !box.isConnected || !pid) return;
    let r;
    try { r = await api(`purchases/${encodeURIComponent(pid)}`); } catch (e) { fail(e); return; }
    if (!box.isConnected) return;
    if (r.entitled) { stop(); say(r.said); methods.forEach(b => { b.disabled = true; b._done = true; }); await onBought(r.said); return; }
    if (r.done) { stop(); say(r.said); methods.forEach(b => { b._done = false; b.disabled = !b._enabled; }); return; }
    say(r.said, safeUrl(r.confirm_url || r.checkout_url), r.confirm_url ? W.open_confirm : W.open_checkout);
    const after = B.poll_after || [2, 3, 5, 8, 13, 20, 30];
    timer = setTimeout(poll, 1000 * after[Math.min(tries++, after.length - 1)]);
  };
  const pay = async kind => {
    err.hidden = true;
    let tab = null;
    try { tab = window.open("about:blank", "_blank"); if (tab) tab.opener = null; } catch { tab = null; }
    let r;
    try {
      const shown = Number.isInteger(B.cents) && B.cents > 0 ? { expect_cents: B.cents } : {};
      r = await api(`markets/${encodeURIComponent(m.id)}/purchase` + (pick && pick.k ? `?k=${encodeURIComponent(pick.k)}` : ""), { body: { pay: kind, ...shown } });
    } catch (e) { if (tab) tab.close(); fail(e); return; }
    if (r.claim) { if (tab) tab.close(); stop(); say(r.said); methods.forEach(b => { b.disabled = true; b._done = true; }); await onBought(r.said); return; }
    const url = safeUrl(r.confirm_url || r.checkout_url);
    if (tab && url) tab.location.replace(url);
    else if (tab) tab.close();
    pid = r.purchase && r.purchase.id;
    methods.forEach(b => { b.disabled = true; b._done = true; });
    say(tab ? r.said : W.popup_blocked || r.said, url, r.confirm_url ? W.open_confirm : W.open_checkout);
    tries = 0; live = true; clearTimeout(timer);
    timer = setTimeout(poll, 1000 * ((B.poll_after || [2])[0]));
  };
  const methods = (B.methods || []).map((x, i) => {
    const b = h("button", { class: "btn sm" + (x.enabled && !(B.methods || []).slice(0, i).some(y => y.enabled) ? " primary" : ""),
      "data-pay": x.kind, disabled: x.enabled ? null : true, tip: x.refusal || null, onclick: busy(() => pay(x.kind)) }, x.label);
    b._enabled = !!x.enabled;
    return b;
  });
  const refusals = (B.methods || []).filter(x => !x.enabled && x.refusal).map(x => h("li", null, x.refusal));
  const pend = B.pending;
  box.append(
    h("h3", { class: "bd-buytitle" }, B.title || ""),
    h("p", { class: "small bd-buyline" }, B.price_line || ""),
    B.group_line ? h("p", { class: "small bd-groupprice" }, B.group_line) : null,
    B.lapsed_line ? h("p", { class: "tiny gold bd-grouplapsed" }, B.lapsed_line) : null,
    B.note ? h("p", { class: "tiny muted bd-buynote" }, B.note) : null,
    B.wallet ? h("p", { class: "tiny bd-wallet" }, B.wallet) : null,
    (B.includes || []).length ? h("details", { class: "bd-includes" }, h("summary", { class: "small" }, B.includes_head || ""),
      h("ul", { class: "small" }, B.includes.map(x => h("li", null, x)))) : null,
    h("div", { class: "row bd-pay" }, methods),
    refusals.length ? h("ul", { class: "tiny muted bd-refusals" }, refusals) : null,
    B.topup && safeUrl(B.topup.url) && (B.methods || []).some(x => x.kind === "credits" && !x.enabled) ?
      h("p", { class: "tiny" }, h("a", { class: "bd-topup", href: safeUrl(B.topup.url), target: "_blank", rel: "noopener noreferrer", tip: B.topup.tip || null }, B.topup.label)) : null,
    status, out, err,
    B.after ? h("p", { class: "tiny muted bd-after" }, B.after) : null,
    link ? h("p", { class: "tiny" }, h("a", { class: "bd-buy", href: safeUrl(link.url), target: "_blank", rel: "noopener noreferrer", tip: link.tip || null }, link.label)) : null);
  if (pend && pend.id) {
    pid = pend.id;
    say(pend.pay === "credits" ? W.confirm_wait : W.waiting, safeUrl(pend.confirm_url), W.open_confirm);
    timer = setTimeout(poll, 1000);
  }
  return box;
}

function refusalLink(e) {
  const d = e && e.body && e.body.detail;
  const l = d && d.link && safeUrl(d.link.url) ? d.link : null;
  return l ? [" ", h("a", { class: "bd-buy", href: safeUrl(l.url), target: "_blank", rel: "noopener noreferrer", tip: l.tip || null }, l.label)] : null;
}

const hex = n => Array.from(crypto.getRandomValues(new Uint8Array(n)), x => x.toString(16).padStart(2, "0")).join("");

function moreBlock(C, m, pick) {
  const M = C.buy_more && safeUrl(C.buy_more.url) ? C.buy_more : null;
  const O = M && M.order && Number.isInteger(M.order.max) ? M.order : null;
  const status = h("p", { class: "small gold bd-morestatus", role: "status", hidden: true });
  const err = h("div", { class: "banner error bd-moreerr", role: "alert", hidden: true });
  let key = null, keyFor = 0;
  const count = O ? h("input", { type: "number", class: "bd-morecount", min: 1, max: O.max, step: 1, value: 1, inputmode: "numeric",
    "aria-label": O.count || null, style: { width: "4.5rem" } }) : null;
  const order = O ? h("button", { class: "btn sm bd-moreorder", tip: O.tip || null, onclick: busy(async () => {
    err.hidden = true;
    const copies = Math.max(1, Math.min(O.max, Math.round(Number(count.value) || 1)));
    count.value = String(copies);
    if (!key || keyFor !== copies) { key = "app-" + hex(12); keyFor = copies; }
    let tab = null;
    try { tab = window.open("about:blank", "_blank"); if (tab) tab.opener = null; } catch { tab = null; }
    let r;
    try {
      r = await api(`markets/${encodeURIComponent(m.id)}/purchase` + (pick && pick.k ? `?k=${encodeURIComponent(pick.k)}` : ""),
        { body: { pay: "credits", copies, client_key: key, expect_cents: O.cents } });
    } catch (e) {
      if (tab) tab.close();
      err.replaceChildren(h("div", null, String((e && e.message) || e), refusalLink(e)));
      err.hidden = false;
      return;
    }
    const url = safeUrl(r.confirm_url);
    if (tab && url) tab.location.replace(url);
    else if (tab) tab.close();
    status.replaceChildren(r.said || "", ...(url ? [" ", h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, O.open_confirm || url)] : []));
    status.hidden = !r.said && !url;
  }) }, O.label) : null;
  return h("section", { class: "bd-more" },
    C.copies_line || M ? h("p", { class: "small bd-copies" }, C.copies_line || "", C.copies_line && M ? " · " : "",
      M ? h("a", { class: "bd-buymore", href: safeUrl(M.url), target: "_blank", rel: "noopener noreferrer", tip: M.tip || null }, M.label) : null) : null,
    O ? h("div", { class: "row bd-moreform" }, h("label", { class: "small" }, O.count || "", " ", count), order,
      O.price ? h("span", { class: "tiny muted" }, O.price) : null) : null,
    status, err);
}

async function startScout(id) {
  try {
    const r = await api(`byom/drafts/${encodeURIComponent(id)}/scout-start`, { body: {} });
    openCreatedBusiness(r.business_id);
  } catch (e) {
    try { if ((await import("./ops.js")).showCapacityRefusal(e)) return; } catch (_) {  }
    failed(e);
  }
}
