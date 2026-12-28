import { api, h, md, modal, toast, busy, PAGE, stale, confirmAction, steerBox, onBus, onLeave, lifecycle, debounce,
  drafts, restoreDrafts, editing } from "./core.js";
import * as core from "./core.js";
import { openRun } from "./console.js";

const mq = q => (typeof matchMedia === "function" ? matchMedia(q) : null);
const PHONE = mq("(max-width: 760px)");
const isPhone = () => !!(PHONE && PHONE.matches);
let again = null;
if (PHONE && PHONE.addEventListener) PHONE.addEventListener("change", () => { if (again) again(); });

const OPEN = new Map();
const MORE = new Set();
const FOLLOW = ["runs", "business", "datastream", "tasks"];
let hooked = -1;

function visit() {
  if (hooked === PAGE.nav) return;
  hooked = PAGE.nav;
  onLeave(() => { OPEN.clear(); MORE.clear(); hooked = -1; again = null; });
}

function stylesheet() {
  if (typeof document === "undefined" || document.querySelector('link[href$="css/applicability.css"]')) return;
  document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/applicability.css" }));
}

function whenAttached(el, nav, fn, n = 0) {
  if (stale(nav)) return;
  if (el.isConnected) { fn(); return; }
  if (n < 300) requestAnimationFrame(() => whenAttached(el, nav, fn, n + 1));
}

function kept(bid, key, d) {
  const k = `${bid}:${key}`;
  if (OPEN.get(k)) d.open = true;
  d.addEventListener("toggle", () => { if (d.open) OPEN.set(k, true); else OPEN.delete(k); });
  return d;
}

const focusKey = root => {
  const a = document.activeElement;
  return a && root && root.contains(a) ? ((a.closest("[data-fk]") || {}).dataset || {}).fk || null : null;
};
function refocus(root, fk) {
  if (!fk || !root) return;
  const t = root.querySelector(`[data-fk="${CSS.escape(fk)}"]`);
  if (t && document.activeElement !== t) t.focus({ preventScroll: true });
}

export async function renderApplicability(box, b) {
  const nav = PAGE.nav;
  visit();
  stylesheet();
  const fk = focusKey(document.querySelector("#main .ap-card"));
  const v = await api(`businesses/${b.id}/applicability`);
  if (stale(nav)) return;
  draw(box, b, v, nav);
  if (fk) whenAttached(box, nav, () => refocus(box, fk));
  follow(box, b, nav);
}

async function redraw(box, b, nav, v = null) {
  if (stale(nav) || !box.isConnected) return;
  if (!v) {
    try { v = await api(`businesses/${b.id}/applicability`); }
    catch { return; }
    if (stale(nav) || !box.isConnected) return;
  }
  const saved = drafts(box), fk = focusKey(box);
  draw(box, b, v, nav);
  restoreDrafts(box, saved);
  refocus(box, fk);
}

function follow(box, b, nav) {
  const life = lifecycle(box);
  const run = () => {
    if (!life.alive() || !box.isConnected) return;
    if (editing(box)) { soon(); return; }
    redraw(box, b, nav);
  };
  const soon = debounce(run, 800);
  life.on(onBus("state", ev => { if (ev.business_id === b.id && FOLLOW.includes(ev.text)) soon(); }));
}

function fold(bid, key, label, el, phone) {
  if (!phone || !el || !label) return el;
  return kept(bid, `fold-${key}`, h("details", { class: "ap-fold", "data-fold": key },
    h("summary", { "data-fk": `fold-${key}` }, label), el));
}

function draw(box, b, v, nav) {
  const W = v.words || {};
  const phone = isPhone();
  again = () => redraw(box, b, nav);
  const card = h("section", { class: "card ap-card" + (phone ? " ap-phone" : ""), "aria-label": v.title },
    h("h3", { style: { margin: 0 } }, v.title),
    h("p", { class: "small dim ap-text" }, v.text),
    tilesView(v),
    v.running ? h("p", { class: "small ap-running" }, h("a", { href: "#", class: "gold", "data-fk": "running",
      onclick: e => { e.preventDefault(); openRun(v.running.run_id); } }, v.running.label)) : null,
    v.empty ? h("p", { class: "small muted ap-empty" }, v.empty) : null,
    questionView(v),
    conclusionsView(v, W),
    notesView("problems", v.problems, W.problems, W.problems_tip),
    notesView("warnings", v.warnings, W.warnings, W.warnings_tip),
    actionsView(box, b, v, nav),
    (v.items || []).length ? fold(b.id, "items", (v.fold || {}).items, itemsView(b, v, W), phone) : null,
    (v.facts || []).length ? kept(b.id, "facts", h("details", { class: "ap-det", "data-fold": "facts" },
      h("summary", { "data-fk": "facts" }, W.facts), factsView(v))) : null,
    (v.summary || []).length ? fold(b.id, "summary", (v.fold || {}).summary, summaryView(v, W), phone) : null);
  box.replaceChildren(card);
  whenAttached(card, nav, () => clampCheck(card));
  for (const d of card.querySelectorAll("details")) d.addEventListener("toggle", () => { if (d.open) clampCheck(d); });
}

function tilesView(v) {
  return h("div", { class: "ap-checks" }, (v.checks || []).map(t => h("div", { class: `ap-tile ap-s-${t.state}`, "data-check": t.check, "data-state": t.state },
    h("div", { class: "ap-thead" }, h("b", null, t.title), h("span", { class: `ap-chip t-${t.tone}` }, t.chip)),
    h("div", { class: "tiny muted ap-when" }, t.when),
    t.id ? h("div", { class: "small dim ap-rec" }, t.when_label) : null,
    t.share ? shareView(t.share) : null,
    t.state === "stale" && t.stale_label ? h("div", { class: "small gold ap-tline" }, t.stale_label) : null,
    ["fail", "accepted"].includes(t.state) && t.failing_label ? h("div", { class: `small ${t.state === "fail" ? "neg" : "dim"} ap-tline ap-failing` }, t.failing_label) : null,
    t.accepted ? h("div", { class: "small gold ap-tline ap-accepted" }, t.accepted.label) : null)));
}

function shareView(sh) {
  const parts = sh.parts || [];
  const bar = typeof core.shareBar === "function" ? core.shareBar(parts, { label: sh.aria, cls: "ap-bar" })
    : h("div", { class: "mtr share ap-bar", role: "img", "aria-label": sh.aria }, h("div", { class: "mtr-bar seg" },
      parts.filter(p => p.share > 0).map(p => h("i", { "data-part": p.id, title: `${p.label}: ${p.text}`, style: { width: `${Math.round(p.share * 1000) / 10}%`, background: `var(${p.var})` } }))));
  return h("div", { class: "ap-share" }, bar,
    h("div", { class: "ap-legend" }, parts.filter(p => p.count > 0).map(p => h("span", { "data-part": p.id },
      h("i", { style: { background: `var(${p.var})` }, "aria-hidden": "true" }), p.legend))));
}

function questionView(v) {
  const q = v.question;
  if (!q || !q.text) return null;
  const l = q.link || {};
  return h("p", { class: "small ap-question" + (q.holds ? " holds" : ""), "data-question": q.id }, q.text,
    l.href ? [" ", h("a", { href: l.href, "data-fk": "question" }, l.label, " →")] : null);
}

function conclusionsView(v, W) {
  const cs = v.conclusions || [];
  if (!cs.length) return null;
  return h("div", { class: "ap-concl", role: "group", "aria-label": W.conclusions },
    cs.map(c => h("div", { class: "ap-con", "data-key": c.key },
      h("div", { class: "ap-clabel" }, c.label),
      h("div", { class: `small ap-cval t-${c.tone}` }, c.value),
      c.robot ? h("div", { class: "tiny dim ap-robot" }, h("span", { class: "muted" }, `${W.robot_says}: `), c.robot) : null)));
}

function notesView(kind, list, title, tip) {
  if (!list || !list.length) return null;
  return h("div", { class: `ap-notes ap-${kind}`, "data-notes": kind },
    h("div", { class: "ap-ntitle", tip: tip || null }, title),
    h("ul", null, list.map(n => h("li", { "data-item": n.item }, h("b", null, n.label), " — ", n.text))));
}

function actionsView(box, b, v, nav) {
  const buttons = [], below = [];
  for (const a of v.actions || []) {
    if (a.action === "accept") buttons.push(acceptButton(box, b, a, nav));
    else if (a.action === "applicability") {
      const s = a.steer ? steerBox(undefined, "applicability") : null;
      if (s) {
        kept(b.id, "steer", s.el);
        const ta = s.el.querySelector("textarea");
        if (ta) ta.dataset.fk = "steer";
      }
      buttons.push(h("button", { class: "btn sm primary ap-assess", "data-fk": "assess", disabled: a.disabled || null, tip: a.why || a.tip,
        onclick: busy(async () => {
          const r = await api(a.route, { body: { ...a.body, steer: s ? s.value() : "" } });
          if (r && r.ok === false) { toast(r.detail || a.why || a.label, "error"); await redraw(box, b, nav); return; }
          if (s) s.clear();
          toast(a.done, "success");
          if (r && r.run_id) openRun(r.run_id);
          await redraw(box, b, nav);
        }) }, a.label));
      if (a.disabled && a.why) below.push(h("div", { class: "tiny muted ap-why" }, a.why));
      if (s) below.push(s.el);
    } else if (a.action === "file") {
      buttons.push(h("button", { class: "btn sm ghost ap-file", "data-fk": "file", tip: a.tip || a.file, onclick: busy(async () => {
        const f = await api(a.route);
        let m = null;
        try { m = await import("./menus.js"); } catch { m = null; }
        if (m && typeof m.fileModal === "function") m.fileModal(f); else fileModal(f);
      }) }, a.label));
    }
  }
  if (!buttons.length) return null;
  return h("div", { class: "ap-acts" }, h("div", { class: "row ap-btns" }, buttons), below);
}

function acceptButton(box, b, a, nav) {
  return h("button", { class: "btn sm ap-accept", "data-fk": "accept", tip: a.tip, onclick: busy(async () => {
    const c = a.confirm || {};
    const ok = await confirmAction({ title: c.title, text: c.text, okText: c.ok || a.label, okTip: a.tip, steer: false });
    if (!ok) return;
    let r;
    try { r = await api(a.route, { body: a.body }); }
    catch (e) { if (e.status === 409) await redraw(box, b, nav); throw e; }
    toast((r && r.said) || a.done, "success");
    await redraw(box, b, nav, r && r.checks ? r : null);
  }) }, a.label);
}

function fileModal(f) {
  let close = null;
  close = modal(h("div", null, h("h2", null, f.name), h("div", { class: "md ap-filebody", html: md(f.text) }),
    h("div", { class: "mfoot" }, h("button", { class: "btn", onclick: () => close && close() }, "Close"))), { wide: true });
}

function longText(bid, key, text, W) {
  const k = `${bid}:${key}`, open = MORE.has(k);
  const body = h("div", { class: "ap-long" + (open ? " open" : "") }, text);
  const btn = h("button", { class: "ap-more", type: "button", "data-fk": `more-${key}`, "aria-expanded": open ? "true" : "false", hidden: !open,
    onclick: () => {
      const on = !body.classList.contains("open");
      body.classList.toggle("open", on);
      if (on) MORE.add(k); else MORE.delete(k);
      btn.textContent = on ? W.less : W.more;
      btn.setAttribute("aria-expanded", on ? "true" : "false");
    } }, open ? W.less : W.more);
  return [body, btn];
}

function clampCheck(root) {
  for (const el of root.querySelectorAll(".ap-long")) {
    const btn = el.nextElementSibling;
    if (!btn || !btn.classList.contains("ap-more")) continue;
    if (el.classList.contains("open")) { btn.hidden = false; continue; }
    if (!el.getClientRects().length) continue;
    btn.hidden = !(el.scrollHeight > el.clientHeight + 1);
  }
}

function itemsView(b, v, W) {
  const sid = (v.shown || {}).id || 0;
  const cols = [W.col_n, W.col_requirement, W.col_level, W.col_verdict, W.col_evidence, W.col_remedy];
  return h("div", { class: "ap-items" },
    h("div", { class: "ap-ihead" }, h("h4", { style: { margin: 0 } }, W.items), v.shown ? h("span", { class: "tiny muted ap-shown" }, v.shown.label) : null),
    h("table", { class: "t ap-table" },
      h("thead", null, h("tr", null, cols.map((c, i) => h("th", { scope: "col", class: i === 0 ? "num" : null }, c)))),
      h("tbody", null, (v.items || []).map(it => h("tr", { "data-n": it.n, class: it.fails ? "ap-fails" : null },
        h("td", { class: "num ap-n" }, String(it.n)),
        h("td", { class: "ap-req" }, it.title),
        h("td", { class: "ap-lvl" }, h("span", { class: `ap-chip lv-${it.level}`, tip: it.level_tip }, it.level_label)),
        h("td", { class: "ap-ver" }, h("span", { class: `ap-chip t-${it.tone}` }, it.verdict_label),
          it.robot_label ? h("div", { class: "tiny muted ap-vrobot" }, it.robot_label) : null),
        h("td", { class: "ap-ev", "data-label": W.col_evidence },
          it.evidence ? longText(b.id, `${sid}:${it.n}:ev`, it.evidence, W) : null,
          it.problem ? h("div", { class: "small neg ap-prob" }, it.problem) : null),
        h("td", { class: "ap-rem" + (it.remedy ? "" : " ap-none"), "data-label": W.col_remedy },
          it.remedy ? longText(b.id, `${sid}:${it.n}:rem`, it.remedy, W) : h("span", { class: "muted" }, "—")))))));
}

function factsView(v) {
  return h("dl", { class: "kv ap-facts" }, (v.facts || []).map(f => [h("dt", null, f.label), h("dd", null, f.value)]));
}

function summaryView(v, W) {
  return h("div", { class: "ap-summary" }, h("h4", { class: "ap-shead" }, W.summary),
    h("dl", { class: "ap-sum" }, (v.summary || []).map(s => [h("dt", null, s.label), h("dd", null, s.text || "—")])));
}
