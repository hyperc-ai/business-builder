import { $, api, h, modal, toast, sw, failed } from "./core.js";

const S = { items: [], words: null, email: true, loaded: false, busy: false, again: false, guest: () => false,
  close: null, root: null, shownIds: [], sig: "", silent: false, waiting: false, toasted: new Set(), listeners: new Set() };
const DIALOG_MAX = 8, TOAST_MAX = 3;

const fill = (s, v) => String(s || "").replace(/\{(\w+)\}/g, (m, k) => (k in v ? String(v[k]) : m));
const timeOf = ts => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const put = (el, ...kids) => el.replaceChildren(...kids.filter(k => k !== null && k !== undefined && k !== false));

export function initAlerts({ guest } = {}) {
  if (guest) S.guest = guest;
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshAlerts(); });
  refreshAlerts();
}

export async function refreshAlerts() {
  if (S.guest()) return;
  if (S.busy) { S.again = true; return; }
  S.busy = true;
  try {
    const r = await api("alerts");
    S.items = (r && r.items) || []; S.words = (r && r.words) || S.words; S.email = !!(r && r.email); S.loaded = true;
  } catch { S.busy = false; return; }
  S.busy = false;
  if (S.again) { S.again = false; refreshAlerts(); return; }
  for (const fn of S.listeners) { try { fn(); } catch (e) { console.warn("alerts panel", e); } }
  if (document.hidden) return;
  showToasts();
  showDialog();
}

function showToasts() {
  const W = S.words || {};
  const fresh = S.items.filter(a => a.auto && !a.seen && !S.toasted.has(a.id));
  if (!fresh.length) return;
  fresh.forEach(a => S.toasted.add(a.id));
  for (const a of fresh.slice(0, TOAST_MAX))
    toast(`${W.auto_prefix || "Autopilot"}${a.detail ? ` · ${a.detail}` : ""}: ${a.title}`, "info auto", 9000);
  if (fresh.length > TOAST_MAX) toast(`${W.auto_prefix || "Autopilot"}: ${fresh.length - TOAST_MAX} more — see the Execute and Portfolios tabs`, "info auto", 9000);
  api("alerts/seen", { body: { ids: fresh.map(a => a.id) } }).catch(() => {  });
}

const pending = () => S.items.filter(a => !a.auto && !a.seen);

function showDialog() {
  const list = pending();
  if (S.close) {
    if (!list.length) { S.silent = true; S.close(); return; }
    draw(list);
    return;
  }
  if (!list.length) return;
  const ov = $("#overlay");
  if (ov && ov.childElementCount) { waitForFree(ov); return; }
  S.root = h("div", { class: "alerts-dlg", "data-alerts": "1" });
  draw(list);
  S.silent = false;
  S.close = modal(S.root, { onClose: () => {
    const ids = S.shownIds, silent = S.silent;
    S.close = null; S.root = null; S.shownIds = []; S.sig = ""; S.silent = false;
    if (!silent && ids.length) {
      S.items = S.items.map(a => (ids.includes(a.id) ? { ...a, seen: true } : a));
      api("alerts/seen", { body: { ids } }).catch(failed);
    }
  } });
}

function waitForFree(ov) {
  if (S.waiting) return;
  S.waiting = true;
  const mo = new MutationObserver(() => {
    if (ov.childElementCount) return;
    mo.disconnect();
    S.waiting = false;
    setTimeout(() => { if (!document.hidden) showDialog(); }, 350);
  });
  mo.observe(ov, { childList: true });
}

function draw(list) {
  const sig = list.map(a => `${a.id}:${a.title}:${a.until || ""}`).join("|");
  if (sig === S.sig) return;
  S.sig = sig;
  const W = S.words || {};
  const shown = list.slice(0, DIALOG_MAX);
  S.shownIds = list.map(a => a.id);
  const done = () => { if (S.close) S.close(); };
  put(S.root,
    h("h2", { class: "al-head" }, h("span", { class: "al-dot", "aria-hidden": "true" }), W.dialog_title || "Waiting for you on Positions"),
    W.dialog_sub ? h("p", { class: "dim small" }, W.dialog_sub) : null,
    h("ul", { class: "al-list" }, shown.map(a => h("li", { class: `al-row ${a.kind}` },
      h("span", { class: "al-kind" }, a.kind_label || ""),
      h("div", { class: "al-main" }, h("b", null, a.title),
        h("div", { class: "small dim" }, [a.detail, a.until ? fill(W.closes, { when: timeOf(a.until) }) : ""].filter(Boolean).join(" · "))),
      h("a", { class: "btn sm primary", href: a.href || "#/positions", title: W.open_tip || "", onclick: done }, W.open || "Open")))),
    list.length > DIALOG_MAX ? h("p", { class: "small dim" }, fill(W.dialog_more, { n: list.length - DIALOG_MAX })) : null,
    h("div", { class: "mfoot" },
      h("button", { class: "btn ghost", type: "button", title: W.later_tip || "", onclick: done }, W.later || "Later"),
      h("a", { class: "btn primary", href: "#/positions", title: W.open_all_tip || "", onclick: done }, W.open_all || "Open Positions")));
}

export function waitingPanel(bid) {
  if (S.guest()) return null;
  const box = h("section", { class: "al-panel", "aria-live": "polite" });
  let mounted = false;
  const draw_ = () => {
    if (box.isConnected) mounted = true;
    else if (mounted) { S.listeners.delete(draw_); return; }
    const W = S.words || {};
    const list = S.items.filter(a => !a.auto && (!bid || a.business_id === bid));
    const toggle = sw(W.email_label || "E-mail me when a portfolio or a position action waits for me", S.email, async v => {
      try { const r = await api("alerts/settings", { body: { email: v } }); S.email = !!r.email; }
      catch (e) { failed(e); }
      refreshAlerts();
    }, W.email_tip || "");
    box.hidden = false;
    box.classList.toggle("on", list.length > 0);
    put(box,
      list.length ? h("h3", { class: "al-head" }, h("span", { class: "al-dot", "aria-hidden": "true" }), W.dialog_title || "Waiting for you") : null,
      list.length ? h("ul", { class: "al-list" }, list.map(a => h("li", { class: `al-row ${a.kind}` },
        h("span", { class: "al-kind" }, a.kind_label || ""),
        h("div", { class: "al-main" }, h("b", null, a.title),
          h("div", { class: "small dim" }, [a.detail, a.until ? fill(W.closes, { when: timeOf(a.until) }) : "", a.mail_label].filter(Boolean).join(" · "))),
        h("a", { class: "btn sm primary", href: a.href || "#/positions", title: W.open_tip || "" }, W.open || "Open")))) : null,
      h("div", { class: "al-mail small" }, toggle));
  };
  S.listeners.add(draw_);
  draw_();
  if (!S.loaded) refreshAlerts();
  return box;
}
