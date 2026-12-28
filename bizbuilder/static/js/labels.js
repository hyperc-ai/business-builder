import { api, h, toast, busy, PAGE, stale, confirmAction, liveAgo, steerBox, shareBar, TOUCH, drafts, restoreDrafts,
  failed, onLeave } from "./core.js";
import { chart, palette } from "./orderbook.js";
import { openRun } from "./console.js";
import { profitabilityCharts } from "./profit_charts.js";
import { hatchFill, hatchKey, xBands } from "./unsettled.js";
import { sheet } from "./sheet.js";

const CSS_V = "1";

const mq = q => (typeof matchMedia === "function" ? matchMedia(q) : null);
const PHONE = mq("(max-width: 760px)");
const WIDE = mq("(min-width: 1101px)");
const isPhone = () => !!(PHONE && PHONE.matches);
const isWide = () => !WIDE || WIDE.matches;
let again = null;
for (const m of [PHONE, WIDE]) if (m && m.addEventListener) m.addEventListener("change", () => { if (again) again(); });

const DAYS = new Map();
const POLICY = new Map();
const POLICY_SLOTS = new WeakMap();
const PLOT_SLOTS = new WeakMap();
const BLANK = new Map();
const WATCH = new Map();
const OPEN = new Map();
const PLOTS = new Map();
const VIEWS = new Map();
const PROFIT_PLOTS = new Map();
const query = bid => DAYS.has(bid) ? `?days=${DAYS.get(bid)}` : "";
let hooked = -1;

function visit() {
  if (hooked === PAGE.nav) return;
  hooked = PAGE.nav;
  onLeave(() => { OPEN.clear(); PLOTS.clear(); VIEWS.clear();
    for (const p of PROFIT_PLOTS.values()) p.widget.destroy();
    PROFIT_PLOTS.clear(); hooked = -1; again = null; });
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

export async function renderLabels(box, b, { outcomes = null, plots = null } = {}) {
  const nav = PAGE.nav;
  sheet("labels", CSS_V);
  visit();
  if (outcomes) POLICY_SLOTS.set(box, outcomes);
  if (plots) PLOT_SLOTS.set(box, plots);
  const fk = focusKey(document.querySelector("#main .lb-card")) || focusKey(document.querySelector("#main .lb-policy"))
    || focusKey(document.querySelector("#main .lb-plots"));
  const v = await api(`businesses/${b.id}/labels${query(b.id)}`);
  if (stale(nav)) return;
  draw(box, b, v, nav);
  if (fk) {
    whenAttached(box, nav, () => refocus(box, fk));
    if (outcomes) whenAttached(outcomes, nav, () => refocus(outcomes, fk));
    if (plots) whenAttached(plots, nav, () => refocus(plots, fk));
  }
}

async function redraw(box, b, nav) {
  if (stale(nav) || !box.isConnected) return;
  const v = await api(`businesses/${b.id}/labels${query(b.id)}`);
  if (stale(nav) || !box.isConnected) return;
  const outcomes = POLICY_SLOTS.get(box);
  const plots = PLOT_SLOTS.get(box);
  const saved = drafts(box), fk = focusKey(box) || focusKey(outcomes) || focusKey(plots);
  draw(box, b, v, nav);
  restoreDrafts(box, saved);
  refocus(box, fk);
  refocus(outcomes, fk);
  refocus(plots, fk);
}

function fold(bid, key, label, el, phone) {
  if (!phone || !el || !label) return el;
  return kept(bid, `fold-${key}`, h("details", { class: "lb-fold", "data-fold": key }, h("summary", null, label), el));
}

function draw(box, b, v, nav) {
  const previousProfit = PROFIT_PLOTS.get(b.id);
  const profitFocus = previousProfit && previousProfit.widget.el.contains(document.activeElement)
    ? document.activeElement : null;
  const W = v.words || {};
  const phone = isPhone();
  again = () => redraw(box, b, nav);
  const report = reportView(b, v);
  const policy = fold(b.id, "policy", (v.policy || {}).fold_label, policyView(box, b, v.policy, nav), phone);
  const outcomes = POLICY_SLOTS.get(box);
  if (outcomes) outcomes.replaceChildren(...(policy ? [policy] : []));
  const card = h("div", { class: "card lb-card" + (phone ? " lb-phone" : "") },
    h("h3", { style: { margin: 0 } }, v.title),
    h("p", { class: "small dim lb-text" }, v.text),
    stepsTrack(v.steps || [], W),
    v.running ? h("p", { class: "small lb-running" }, h("span", { class: "gold" }, v.running.label), " — ",
      h("a", { href: "#", tip: v.running.tip, onclick: e => { e.preventDefault(); openRun(v.running.run_id); } }, W.watch || "watch")) : null,
    shareView(v.share || {}),
    v.leaning ? h("p", { class: "small gold lb-lean", "data-leaning": (v.leaning.ids || []).join(" ") }, v.leaning.text) : null,
    h("div", { class: "lb-cols" }, fold(b.id, "report", (v.report || {}).fold_label, report, phone),
      h("div", { class: "lb-side" }, actionsView(box, b, v, nav), scheduleView(box, b, v, nav))),
    fold(b.id, "issues", (v.issues || {}).fold_label, issuesView(box, b, v, nav), phone),
    fold(b.id, "audit", (v.audit || {}).fold_label, auditView(box, b, v, nav), phone),
    outcomes ? null : policy);
  const charts = h("div", { class: "lb-charts" });
  const profitSlot = h("div", { class: "lb-profitability" });
  const chartGroup = h("div", { class: "lb-chartgroup" }, charts, v.profitability ? profitSlot : null);
  const plots = PLOT_SLOTS.get(box);
  const folded = plots ? chartGroup : fold(b.id, "charts", W.charts_fold, chartGroup, phone);
  if (plots) plots.replaceChildren(h("div", { class: "card lb-plots-card" }, chartGroup));
  else card.appendChild(folded);
  box.replaceChildren(card);
  let runProfit = () => {};
  if (v.profitability) {
    const sig = JSON.stringify(v.profitability);
    let p = PROFIT_PLOTS.get(b.id);
    if (!p || p.sig !== sig) {
      if (p) p.widget.destroy();
      p = { sig, widget: profitabilityCharts(v.profitability, { tUnit: (b.params || {}).t_unit, link: `data-history-profit-${b.id}` }) };
      PROFIT_PLOTS.set(b.id, p);
    }
    const rec = p;
    runProfit = () => whenAttached(profitSlot, nav, () => { if (PROFIT_PLOTS.get(b.id) !== rec) return;
      profitSlot.replaceChildren(rec.widget.el); rec.widget.draw();
      if (profitFocus && rec.widget.el.contains(profitFocus)) profitFocus.focus({ preventScroll: true }); });
  }
  const runCharts = chartsView(charts, b, v, nav);
  const run = () => { runCharts(); runProfit(); };
  if (folded === chartGroup || folded.open) { run(); return; }
  let done = false;
  folded.addEventListener("toggle", () => { if (folded.open && !done) { done = true; run(); } });
}

function stepsTrack(steps, W) {
  return h("div", { class: "cy-steps lb-steps", role: "list", "aria-label": W.steps_aria || null }, steps.map(s =>
    h("div", { class: `cy-step ${s.track} lb-st-${s.state} lb-pos-${s.position || "before"}`, role: "listitem", "data-step": s.key,
      "aria-current": s.position === "current" ? "step" : null, title: `${s.title} — ${s.goal}` },
      h("div", { class: "n" }, s.step_label, s.now_label ? h("span", { class: "lb-now" }, s.now_label) : null),
      h("div", { class: "t" }, s.title),
      s.label ? h("div", { class: "l" }, s.label) : null,
      s.line ? h("div", { class: "lx" }, s.line) : null)));
}

function shareView(sh) {
  return h("div", { class: "lb-share" },
    h("div", { class: "row spread lb-sharehead" }, h("b", { class: "small", tip: sh.tip || null }, sh.title), h("span", { class: "tiny muted" }, sh.source_label)),
    shareBar(sh.parts || [], { label: sh.aria, cls: "lb-bar" }),
    h("div", { class: "lb-legend" }, colourBy(sh.colour_by), (sh.legend || []).map(p => h("span", { "data-part": p.id, tip: p.tip },
      h("i", { style: { background: `var(${p.var})` }, "aria-hidden": "true" }), `${p.label} `, h("b", null, p.text)))),
    sh.empty ? h("div", { class: "small muted lb-sharelabel" }, sh.empty) : null,
    unsettledLine(sh.unsettled_line, "small muted lb-shareunsettled"));
}

function unsettledLine(u, cls) {
  if (!u || !u.label) return null;
  return h("div", { class: cls, "data-unsettled": "1", tip: u.tip || null }, hatchKey("lb-hatch"), u.label);
}

function reportView(b, v) {
  const r = v.report;
  if (!r) return h("div", { class: "lb-report" }, h("p", { class: "small muted" }, v.report_empty));
  return h("div", { class: "lb-report" },
    h("div", { class: "row spread lb-rhead" }, h("h4", { style: { margin: 0 } }, r.title), h("span", { class: "tiny muted" }, r.head)),
    r.summary ? h("p", { class: "small lb-summary" }, r.summary) : null,
    (r.methods || []).length ? h("ul", { class: "lb-methods" }, r.methods.map(m => h("li", { "data-method": m.id, class: m.attention ? "attn-plan" : null },
      h("div", { class: "lb-mhead" }, h("span", { class: `lb-chip c-${m.group}`, style: { borderColor: `var(${m.var})`, color: `var(${m.var})` } }, m.class_label),
        m.exit_label ? h("span", { class: "lb-chip lb-exit", "data-exit": m.exit_evidence, tip: m.exit_tip, style: { borderColor: `var(${m.exit_var})`, color: `var(${m.exit_var})` } }, m.exit_label) : null,
        h("b", { class: "mono small" }, m.id), h("span", { class: "small", tip: m.rows_tip || null }, m.rows_label),
        m.confidence_label ? h("span", { class: "tiny muted" }, m.confidence_label) : null),
      m.how ? h("div", { class: "small lb-how" }, m.how) : null,
      m.where_label ? h("div", { class: "tiny muted mono lb-where" }, m.where_label) : null,
      m.evidence_label ? h("div", { class: "tiny dim" + (m.evidence_measured ? " lb-measured" : ""), "data-check": m.check_status || null, tip: m.evidence_tip || null }, m.evidence_label) : null,
      m.no_rule_label ? h("div", { class: "tiny dim lb-norule" }, m.no_rule_label) : null,
      m.wins_label ? h("div", { class: "small lb-wins", "data-wins": m.id }, m.wins_label) : null,
      m.wins_app_label ? h("div", { class: "tiny dim lb-wins-app" }, m.wins_app_label) : null,
      m.revisit_label ? h("div", { class: "tiny " + (m.attention ? "gold" : "muted") }, m.revisit_label) : null))) :
      h("p", { class: "small muted lb-mempty" }, r.methods_empty),
    (r.notes || []).map(n => h("p", { class: "tiny lb-note" }, h("span", { class: "muted" }, `${n.label}: `), n.text)),
    (r.assumptions || []).length ? h("div", { class: "lb-assumptions" }, h("div", { class: "small muted" }, r.assumptions_head),
      h("ul", { class: "lb-alist" }, r.assumptions.map(a => h("li", { class: "small" + (a.attention ? " lb-alean" : ""), "data-assumption": a.id || null },
        a.text, a.detail ? h("span", { class: "tiny muted" }, ` — ${a.detail}`) : null,
        a.lean_label ? h("div", { class: "tiny gold lb-aleanl" }, a.lean_label) : null)))) : null,
    r.delta_label ? h("p", { class: "tiny dim" }, r.delta_label) : null,
    r.file_route ? h("p", { class: "small lb-filep" }, r.file_lead || "", h("a", { href: "#", class: "lb-file mono", "data-fk": "file", role: "button",
      tip: r.file_tip, onclick: busy(async e => {
        if (e && e.preventDefault) e.preventDefault();
        const f = await api(r.file_route);
        const m = await import("./menus.js");
        m.fileModal(f);
      }) }, r.file_label)) : h("p", { class: "tiny muted" }, r.file_label));
}

function issuesView(box, b, v, nav) {
  const I = v.issues;
  if (!I || !(I.items || []).length) return null;
  return h("div", { class: "lb-issues" },
    h("div", { class: "row spread lb-ihead" }, h("h4", { style: { margin: 0 } }, I.title)),
    h("p", { class: "tiny dim lb-itext" }, I.text),
    h("ul", { class: "lb-ilist" }, I.items.map(it => h("li", { "data-issue": it.seq, "data-kind": it.kind, class: it.open ? "lb-iopen" : "lb-iclosed" },
      h("div", { class: "lb-imhead" }, h("b", { class: "small lb-ilabel" }, it.label),
        h("span", { class: "tiny " + (it.open ? "gold" : "muted") }, it.status_label)),
      h("div", { class: "tiny muted lb-isrc" }, [it.source_label, it.ago].filter(Boolean).join(" · ")),
      it.text ? h("div", { class: "tiny dim lb-itxt" }, it.text) : null,
      it.again_label ? h("div", { class: "tiny dim lb-iagain" }, it.again_label) : null,
      it.answer_label ? h("div", { class: "tiny lb-ians" }, it.answer_label) : null,
      (it.actions || []).length ? h("div", { class: "row lb-iacts" }, it.actions.map(a => h("button", { class: "btn sm",
        "data-fk": `issue-${it.seq}-${a.action}`, disabled: a.disabled || null, tip: a.why || a.tip, onclick: busy(async () => {
          const ok = await confirmAction({ title: a.confirm.title, text: a.confirm.text, okText: a.confirm.ok, okTip: a.tip, steer: false });
          if (!ok) return;
          await api(a.route, { body: {} });
          toast(a.done, "success");
          await redraw(box, b, nav);
        }) }, a.label))) : null))),
    I.more ? h("p", { class: "tiny muted" }, I.more) : null);
}

function auditView(box, b, v, nav) {
  const A = v.audit;
  if (!A) return null;
  const H = A.heads || {};
  const sp = A.split;
  return h("div", { class: "lb-audit", "data-audit": A.state },
    h("div", { class: "row spread lb-ahead" }, h("h4", { style: { margin: 0 } }, A.title),
      A.when ? h("span", { class: "tiny muted" }, A.when) : null),
    A.text ? h("p", { class: "tiny dim lb-atext" }, A.text) : null,
    h("p", { class: "small lb-aline" }, A.line),
    A.older ? h("p", { class: "tiny gold lb-aolder" }, A.older) : null,
    A.review ? h("p", { class: "tiny gold lb-areview" }, A.review) : null,
    (A.methods || []).length ? [h("div", { class: "tiny muted lb-asub" }, H.methods),
      h("ul", { class: "lb-alist" }, A.methods.map(m => h("li", { "data-amethod": m.id },
        h("div", { class: "lb-amhead" }, h("b", { class: "mono small lb-aid" }, m.label), h("span", { class: "small" }, m.deals_label)),
        h("div", { class: "tiny dim lb-aval" }, m.line))))] : null,
    sp ? [h("div", { class: "tiny muted lb-asub" }, H.split),
      h("p", { class: "small lb-asplit" }, sp.line, sp.menus ? h("span", { class: "tiny muted" }, ` (${sp.menus})`) : null)] : null,
    ownView(A.own),
    A.state === "measured" ? [h("div", { class: "tiny muted lb-asub" }, H.findings),
      (A.findings || []).length ? h("ul", { class: "lb-afind" }, A.findings.map(f => h("li", { "data-finding": f.id,
        class: [f.serious ? "lb-aserious" : "", f.choice_label ? "lb-achosen" : ""].filter(Boolean).join(" ") || null },
        h("span", { class: "tiny " + (f.serious ? "gold" : "muted") + " lb-atag" }, f.tag), h("div", { class: "tiny lb-atxt" }, f.text),
        f.choice_label ? h("div", { class: "tiny dim lb-achoice" }, f.choice_label) : null)))
        : h("p", { class: "tiny dim" }, A.findings_none)] : null,
    choiceView(A.choice),
    testView(A.test),
    watchView(box, b, A.watch, nav),
    h("p", { class: "tiny muted mono lb-afile" }, A.file_label));
}

function ownView(O) {
  if (!O) return null;
  return h("div", { class: "lb-aown" },
    h("div", { class: "tiny muted lb-asub" }, O.head),
    h("p", { class: "tiny lb-atxt lb-aownline" }, O.line),
    (O.methods || []).length ? h("ul", { class: "lb-alist" }, O.methods.map(m => h("li", { "data-own": m.id },
      h("div", { class: "lb-amhead" }, h("b", { class: "mono small lb-aid" }, m.id)),
      h("div", { class: "tiny dim lb-aval" }, m.line)))) : null,
    (O.assumptions || []).length ? [h("div", { class: "tiny muted lb-asub" }, O.assumptions_head),
      h("ul", { class: "lb-afind" }, O.assumptions.map(a => h("li", { "data-assumption": a.id },
        h("div", { class: "tiny lb-atxt" }, a.line))))] : null);
}

function choiceView(C) {
  if (!C) return null;
  const U = C.words || {};
  const o = C.open;
  return h("div", { class: "lb-choice" },
    h("div", { class: "tiny muted lb-asub" }, C.head),
    h("p", { class: "tiny dim lb-atext" }, C.text),
    o ? h("div", { class: "lb-copen", "data-choice-task": o.task_id },
      h("div", { class: "lb-amhead" }, h("a", { href: o.link, class: "small gold", tip: o.tip }, o.label),
        h("span", { class: "tiny muted" }, o.asked)),
      h("ul", { class: "lb-cfind" }, (o.findings || []).map(f => h("li", { class: "tiny lb-atxt" }, f))),
      o.recommended ? h("div", { class: "tiny lb-atxt lb-crec" }, o.recommended) : null) : null,
    (C.history || []).length ? h("ul", { class: "lb-alist lb-clist" }, C.history.map(c => h("li", { "data-choice": c.id },
      h("div", { class: "tiny dim lb-atxt" }, c.finding),
      h("div", { class: "small lb-cans" }, c.answer),
      h("div", { class: "tiny lb-atxt" }, c.result),
      (c.rereviews || []).length ? [h("div", { class: "tiny muted lb-asub" }, U.rereviews),
        ...c.rereviews.map(l => h("div", { class: "tiny dim lb-wtxt" }, l))] : null,
      (c.triggers || []).length ? [h("div", { class: "tiny muted lb-asub" }, U.triggers),
        ...c.triggers.map(t => h("div", { class: "tiny dim lb-wtxt", "data-trigger": t.id, "data-status": t.status },
          `#${t.id} · ${t.line}`, t.status === "open" ? ` — ${t.backstop_label}` : ` — ${t.state_label || ""}`))] : null)))
      : (!o ? h("p", { class: "tiny dim" }, U.none) : null));
}

function testView(T) {
  if (!T) return null;
  const open = T.open ? [T.open, ...(T.more_open || [])] : [];
  return h("div", { class: "lb-choice lb-test" },
    h("div", { class: "tiny muted lb-asub" }, T.head),
    h("p", { class: "tiny dim lb-atext" }, T.text),
    open.map(o => h("div", { class: "lb-copen", "data-test-task": o.task_id },
      h("div", { class: "lb-amhead" }, h("a", { href: o.link, class: "small gold" }, o.label),
        h("span", { class: "tiny muted" }, o.asked)))),
    (T.lines || []).length ? h("ul", { class: "lb-alist lb-clist" }, T.lines.map(l => h("li", { "data-test": l.id, "data-status": l.status },
      h("div", { class: "tiny lb-atxt" }, l.line)))) : null);
}

function watchView(box, b, W, nav) {
  if (!W) return null;
  const U = W.words || {};
  const item = t => h("li", { "data-trigger": t.id, "data-status": t.status, class: t.status === "open" ? "lb-wopen" : "lb-wdone" },
    h("div", { class: "lb-amhead" }, h("b", { class: "small lb-wline" }, `#${t.id} · `, t.line),
      h("span", { class: "tiny gold" }, `→ ${t.action_short}`)),
    h("div", { class: "tiny dim lb-wtxt" }, t.set_label),
    t.status === "open" ? [
      t.held_label ? h("div", { class: "tiny gold lb-wtxt lb-wheld" }, t.held_label) : null,
      t.projected_label ? h("div", { class: "tiny muted lb-wtxt" }, t.projected_label) : null,
      h("div", { class: "tiny muted lb-wtxt" }, t.backstop_label),
      t.remove ? h("div", { class: "row lb-iacts" }, h("button", { class: "btn sm", "data-fk": `trigger-${t.id}-remove`, tip: t.remove.tip,
        onclick: busy(async () => {
          const ok = await confirmAction({ title: t.remove.title, text: t.remove.text, okText: t.remove.label, okTip: t.remove.tip, steer: false });
          if (!ok) return;
          const r = await api(`${W.route}/${t.id}`, { method: "DELETE" });
          toast(r.said, "success");
          await redraw(box, b, nav);
        }) }, t.remove.label)) : null]
      : h("div", { class: "tiny muted lb-wtxt" }, t.state_label));
  return h("div", { class: "lb-watch" },
    h("div", { class: "tiny muted lb-asub" }, W.head),
    h("p", { class: "tiny dim lb-atext" }, W.text),
    (W.open || []).length ? h("ul", { class: "lb-alist lb-wlist" }, W.open.map(item)) : h("p", { class: "tiny dim" }, W.none),
    (W.recent || []).length ? [h("div", { class: "tiny muted lb-asub" }, U.fired_head),
      h("ul", { class: "lb-alist lb-wlist" }, W.recent.map(item))] : null,
    watchForm(box, b, W, nav));
}

function watchForm(box, b, W, nav) {
  const U = W.words || {};
  const ms = W.measures || [];
  if (!ms.length) return null;
  const f = WATCH.get(b.id) || { measure: ms[0].id, scope: "", when: "", action: (W.actions[0] || {}).id, why: "", backstop: String(W.backstop_days) };
  const keep = () => WATCH.set(b.id, f);
  const m = () => ms.find(x => x.id === f.measure) || ms[0];
  const scopeSel = h("select", { "data-fk": "watch-scope", "aria-label": U.f_scope, onchange: e => { f.scope = e.target.value; keep(); } });
  const fillScopes = () => {
    const cur = m();
    scopeSel.replaceChildren(...(cur.scopes || []).map(s => h("option", { value: s.id, selected: s.id === f.scope || null }, `${s.id} (${s.value_label})`)));
    if (!(cur.scopes || []).some(s => s.id === f.scope)) f.scope = ((cur.scopes || [])[0] || {}).id || "";
    scopeSel.value = f.scope;
    scopeRow.hidden = !cur.scope;
  };
  const field = (label, el, tip) => h("label", { class: "lb-wfield", tip: tip || null }, h("span", { class: "tiny muted" }, label), el);
  const scopeRow = field(U.f_scope, scopeSel);
  const measureSel = h("select", { "data-fk": "watch-measure", "aria-label": U.f_measure, onchange: e => { f.measure = e.target.value; keep(); fillScopes(); } },
    ms.map(x => h("option", { value: x.id, selected: x.id === f.measure || null }, x.value_label ? `${x.label} (${x.value_label})` : x.label)));
  const input = (key, attrs) => h("input", { ...attrs, value: f[key], oninput: e => { f[key] = e.target.value; keep(); } });
  const actionSel = h("select", { "data-fk": "watch-action", "aria-label": U.f_do, onchange: e => { f.action = e.target.value; keep(); } },
    (W.actions || []).map(a => h("option", { value: a.id, selected: a.id === f.action || null, title: a.label }, a.short)));
  const go = h("button", { class: "btn sm primary", "data-fk": "watch-add", onclick: busy(async () => {
    const r = await api(W.route, { body: { measure: f.measure, scope: m().scope ? f.scope : "", when: f.when, action: f.action, why: f.why,
      backstop_days: f.backstop === "" ? null : Number(f.backstop) } });
    WATCH.delete(b.id);
    toast(r.said, "success");
    await redraw(box, b, nav);
  }) }, U.f_add);
  const form = h("div", { class: "lb-wform" },
    field(U.f_measure, measureSel), scopeRow,
    field(U.f_when, input("when", { "data-fk": "watch-when", placeholder: U.f_when_ph, "aria-label": U.f_when }), U.f_when_tip),
    field(U.f_do, actionSel),
    field(U.f_why, input("why", { "data-fk": "watch-why", placeholder: U.f_why_ph, "aria-label": U.f_why, maxlength: 300 })),
    field(U.f_backstop, input("backstop", { "data-fk": "watch-backstop", type: "number", min: 0, max: 365, step: 1, "aria-label": U.f_backstop }), U.f_backstop_tip),
    h("div", { class: "row lb-blankrow" }, go));
  fillScopes();
  return kept(b.id, "watch-form", h("details", { class: "lb-blank lb-wdet", open: WATCH.has(b.id) || null },
    h("summary", { "data-fk": "watch-form" }, U.form), form));
}

function actionsView(box, b, v, nav) {
  const acts = v.actions || [];
  const now = acts.find(a => a.action === "label_revision");
  const deeper = acts.filter(a => a.member_only);
  const D = v.deeper || {};
  const out = [];
  if (now) {
    const s = now.steer ? steerBox(undefined, (v.words || {}).steer_key || "label_revision") : null;
    if (s) kept(b.id, "steer", s.el);
    out.push(h("div", { class: "lb-act" }, h("div", { class: "row" },
      h("button", { class: "btn sm primary", "data-fk": "revise", disabled: now.disabled || null, tip: now.why || now.tip, onclick: busy(async () => {
        const r = await api(now.route, { body: { ...now.body, steer: s ? s.value() : "" } });
        if (r && r.ok === false) { toast(r.detail || now.why || "Not started", "error"); return; }
        if (s) s.clear();
        toast(now.done, "success");
        if (r && r.run_id) openRun(r.run_id);
        await redraw(box, b, nav);
      }) }, now.label)),
      now.disabled && now.why ? h("div", { class: "tiny muted" }, now.why) : null, s ? s.el : null));
  }
  if (deeper.length) {
    out.push(kept(b.id, "deeper", h("details", { class: "lb-deeper" }, h("summary", { tip: D.tip, "data-fk": "deeper" }, D.label),
      h("p", { class: "tiny dim" }, D.text),
      deeper.map(a => h("div", { class: "lb-dchoice" },
        h("button", { class: "btn sm", "data-choice": a.body.choice, "data-fk": `deeper-${a.body.choice}`, disabled: a.disabled || null, tip: a.why || a.tip, onclick: busy(async () => {
          const ok = await confirmAction({ title: a.confirm.title, text: a.confirm.text, okText: a.confirm.ok, okTip: a.tip, steer: false });
          if (!ok) return;
          await api(a.route, { body: a.body });
          toast(a.done, "success");
          await redraw(box, b, nav);
        }) }, a.label),
        a.disabled && a.why ? h("div", { class: "tiny muted" }, a.why) : null)))));
  }
  if (D.open) out.push(h("p", { class: "small lb-asked" }, h("a", { href: D.open.route }, D.open.label)));
  if (D.last && D.last.label) out.push(h("p", { class: "tiny muted" }, D.last.label));
  return h("div", { class: "lb-acts" }, out);
}

function scheduleView(box, b, v, nav) {
  const sc = v.schedule;
  if (!sc) return null;
  const id = `lb-sched-${b.id}`;
  let saving = false;
  const sel = h("select", { id, "data-fk": "sched", tip: sc.disabled ? sc.why : sc.tip, disabled: sc.disabled || null, onchange: async e => {
    const el = e.target;
    el._typed = false;
    if (saving) { el.value = String(sc.days); return; }
    saving = true;
    el.setAttribute("aria-busy", "true");
    try {
      const r = await api(sc.route, { method: "PUT", body: { days: +el.value } });
      toast(r.said, "success");
      await redraw(box, b, nav);
    } catch (err) { el.value = String(sc.days); failed(err); }
    finally { saving = false; el.removeAttribute("aria-busy"); el._typed = false; }
  } }, (sc.choices || []).map(c => h("option", { value: c.days, selected: c.days === sc.days || null }, c.label)));
  return h("div", { class: "lb-sched" },
    h("div", { class: "row" }, h("label", { for: id, class: "small" }, sc.select_label), sel),
    sc.disabled && sc.why ? h("div", { class: "tiny muted" }, sc.why) : null,
    sc.line || sc.by_label ? h("div", { class: "tiny dim" }, sc.line || "", sc.by_label ? h("span", { class: "muted" }, `${sc.line ? " · " : ""}${sc.by_label}`) : null) : null,
    sc.held ? h("div", { class: "tiny gold" }, sc.held) : null,
    sc.last_error ? h("div", { class: "tiny neg" }, sc.last_error) : null);
}

function policyView(box, b, p, nav) {
  if (!p) return null;
  const opts = p.options || [];
  const saved = opts.find(o => o.selected) || opts[0];
  let want = POLICY.get(b.id);
  if (want && (!opts.some(o => o.id === want) || (saved && saved.id === want))) { POLICY.delete(b.id); want = null; }
  const id = `lb-policy-${b.id}`;
  const sub = h("div", { class: "tiny muted lb-policysub", "aria-live": "polite" });
  const go = h("button", { class: "btn sm primary", "data-fk": "policy-go", tip: p.action.tip, onclick: busy(async () => {
    const o = opts.find(x => x.id === sel.value);
    if (!o || o.selected) return;
    const r = await api(`businesses/${b.id}/data/label-policy`, { method: "PUT", body: o.body });
    POLICY.delete(b.id);
    toast(r.said, "success");
    await redraw(box, b, nav);
  }) }, p.action.label);
  const update = () => {
    const o = opts.find(x => x.id === sel.value);
    sub.textContent = o ? o.sub : "";
    go.disabled = !o || o.selected;
  };
  const sel = h("select", { id, "data-fk": "policy", "aria-label": p.title, tip: p.select_tip, onchange: () => {
    const o = opts.find(x => x.id === sel.value);
    if (o && !o.selected) POLICY.set(b.id, o.id); else POLICY.delete(b.id);
    update();
  } }, opts.map(o => h("option", { value: o.id, selected: o.id === (want || (saved && saved.id)) || null }, o.label)));
  update();
  const pick = [h("div", { class: "row lb-policyrow" }, sel, go), sub];
  const text = h("p", { class: "tiny dim lb-policytext" }, p.text);
  const win = p.window ? h("div", { class: "tiny dim lb-policywin" }, p.window) : null;
  const late = unsettledLine(p.unsettled_note, "tiny dim lb-policyunsettled");
  const body = p.short
    ? [p.line ? h("div", { class: "small lb-policylabel" }, p.line) : null, win, late,
      kept(b.id, "policy-change", h("details", { class: "lb-pdet", open: want ? true : null }, h("summary", { "data-fk": "policy-change" }, p.change), text, pick))]
    : [win, p.warning ? h("div", { class: "banner warn small lb-policywarn" }, p.warning) : null,
      pick, late, kept(b.id, "policy-why", h("details", { class: "lb-pdet" }, h("summary", { "data-fk": "policy-why" }, p.why), text))];
  return h("div", { class: "lb-policy" + (p.short ? " lb-short" : "") },
    h("h4", { style: { margin: 0 }, tip: p.tip || null }, p.title), body,
    p.set_by ? h("p", { class: "tiny muted" }, p.set_by.label, p.set_by.at ? [" · ", liveAgo(p.set_by.at, { fine: false })] : null) : null,
    blankView(box, b, p.blank, nav),
    p.last_request && !POLICY_SLOTS.get(box) ? h("p", { class: "tiny muted lb-lastreq" }, p.last_request.label, p.last_request.at ? [" · ", liveAgo(p.last_request.at, { fine: false })] : null) : null);
}

function blankView(box, b, k, nav) {
  if (!k || !(k.methods || []).length) return null;
  const saved = new Set(k.setting || []);
  let want = BLANK.get(b.id);
  const same = s => s.size === saved.size && [...s].every(x => saved.has(x));
  if (want && same(want)) { BLANK.delete(b.id); want = null; }
  const on = new Set(want || saved);
  const go = h("button", { class: "btn sm primary", "data-fk": "blank-go", tip: k.action.tip, onclick: busy(async () => {
    if (same(on)) return;
    const r = await api(`businesses/${b.id}/data/label-policy`, { method: "PUT", body: { blank: [...on].sort() } });
    BLANK.delete(b.id);
    toast(r.said, "success");
    await redraw(box, b, nav);
  }) }, k.action.label);
  const update = () => { go.disabled = same(on); };
  const list = h("ul", { class: "lb-blanklist" }, k.methods.map(m => h("li", { "data-method": m.id },
    h("label", { class: "lb-blankm" },
      h("input", { type: "checkbox", checked: on.has(m.id) || null, "data-fk": `blank-${m.id}`, onchange: e => {
        if (e.target.checked) on.add(m.id); else on.delete(m.id);
        if (same(on)) BLANK.delete(b.id); else BLANK.set(b.id, new Set(on));
        update();
      } }),
      h("b", { class: "mono small" }, m.id), h("span", { class: "tiny muted" }, m.sub)))));
  update();
  return kept(b.id, "policy-blank", h("details", { class: "lb-blank", open: k.open || want ? true : null },
    h("summary", { "data-fk": "policy-blank" }, k.title, " — ", h("span", { class: "muted" }, k.label)),
    h("p", { class: "tiny dim lb-blanktext" }, k.text), unsettledLine(k.unsettled_note, "tiny dim lb-blankunsettled"),
    list, h("div", { class: "row lb-blankrow" }, go),
    k.set_by ? h("p", { class: "tiny muted" }, k.set_by.label, k.set_by.at ? [" · ", liveAgo(k.set_by.at, { fine: false })] : null) : null));
}

function colorOf(v) {
  const c = typeof getComputedStyle === "function" ? getComputedStyle(document.documentElement).getPropertyValue(v).trim() : "";
  return c || palette().muted;
}

function axisNum(v) {
  if (!isFinite(v)) return "—";
  const a = Math.abs(v);
  if (a < 1000) return String(Math.round(v));
  for (const [d, x] of [[1e9, "B"], [1e6, "M"], [1e3, "k"]]) {
    if (a >= d) { const q = v / d; return (Math.abs(q) < 9.95 ? q.toFixed(1) : q.toFixed(0)).replace(/\.0$/, "") + x; }
  }
  return String(v);
}
const moneyAxis = u => v => `${(u && u.prefix) || ""}${axisNum(v)}${(u && u.suffix) || ""}`;

function tipOf(lines) {
  const [head, ...rest] = lines || [];
  return h("div", null, h("div", { class: "xc-th" }, h("b", null, head || "")),
    h("div", { class: "xc-kv" }, rest.map(l => { const k = l.indexOf(": "); return k > 0 ? [h("span", null, l.slice(0, k)), h("b", null, l.slice(k + 2))] : [h("span", null, l), h("b", null, "")]; })));
}

function colourBy(c) {
  return c && c.label ? h("span", { class: "lb-colourby", tip: c.tip || null }, c.label) : null;
}

function legend(parts, lines = [], by = null) {
  return h("div", { class: "hx-legend lb-clegend" }, colourBy(by), parts.map(p => h("span", { tip: p.tip, "data-part": p.id }, h("i", { style: { background: `var(${p.var})` } }), p.label)), lines);
}

function plotSlot(b, id, data, draw, nav) {
  const k = `${b.id}:${id}`, sig = JSON.stringify(data);
  const had = PLOTS.get(k);
  const slot = h("div", { class: "lb-plotslot" });
  if (had && had.sig === sig) {
    const want = had.right, focused = had.el.contains(document.activeElement);
    return { slot, after: () => whenAttached(slot, nav, () => {
      if (PLOTS.get(k) !== had) return;
      slot.replaceChildren(had.el);
      scrollTo(had, want);
      const sc = had.el.querySelector(".xc-scroll");
      if (focused && sc && document.activeElement !== sc) sc.focus({ preventScroll: true });
    }) };
  }
  const el = h("div", { class: "lb-plot" });
  const rec = { sig, el, right: had ? had.right : 0 };
  el.addEventListener("scroll", e => {
    const t = e.target;
    if (t && t.classList && t.classList.contains("xc-scroll") && t.isConnected && t.clientWidth) rec.right = Math.max(0, t.scrollWidth - t.clientWidth - t.scrollLeft);
  }, true);
  PLOTS.set(k, rec);
  slot.appendChild(el);
  const want = rec.right;
  return { slot, after: () => whenAttached(slot, nav, () => {
    draw(el);
    if (want > 0) requestAnimationFrame(() => scrollTo(rec, want));
  }) };
}

function scrollTo(rec, right) {
  const sc = rec.el.querySelector(".xc-scroll");
  if (!sc) return;
  sc.scrollLeft = Math.max(0, sc.scrollWidth - sc.clientWidth - (right || 0));
  rec.right = right || 0;
}

const HPANES = { rows: 196, value: 64, x: 34 };
const HEIGHT = new Map();

function outcomesSection(b, v, nav) {
  const lc = (v.charts || {}).labels;
  if (!lc) return null;
  const W = v.words || {}, d = (v.charts || {}).days || {};
  const hint = TOUCH ? W.hint_touch : W.hint_mouse;
  const pts = lc.points || [];
  let sec;
  const chips = (d.choices || []).map(x => h("button", { class: "chip" + (x.days === d.value ? " on" : ""), "data-fk": `days-${x.days}`, "aria-pressed": x.days === d.value ? "true" : "false", tip: d.tip,
    onclick: busy(async () => {
      DAYS.set(b.id, x.days);
      const nv = await api(`businesses/${b.id}/labels${query(b.id)}`);
      if (stale(nav) || !sec || !sec.el.isConnected) return;
      const fk = focusKey(sec.el);
      const next = outcomesSection(b, nv, nav);
      if (!next) return;
      sec.el.replaceWith(next.el);
      next.after();
      refocus(next.el, fk);
    }) }, x.label));
  const tall = isWide() && HEIGHT.get(b.id) ? HEIGHT.get(b.id) : 200;
  const sl = lc.settled_line, C = palette();
  const series = [{ type: "stack", w: 0.7, parts: (lc.parts || []).map(p => ({ y: pts.map(x => x[p.id]), color: colorOf(p.var) })) }];
  if (sl) series.push({ type: "line", y: pts.map(x => x.settled_deals), color: C.ink2, width: 1.4, dash: "4 3", connect: true,
    dots: true, dotR: 2.4 });
  const plot = pts.length ? plotSlot(b, lc.id, { lc, tall }, el => chart(el, { n: pts.length, label: lc.aria, minSlot: 6, snug: true, axisLine: true,
    panes: [{ h: tall, floor0: true, zero: true, ticks: tall >= 240 ? 4 : 3, yfmt: axisNum, series }],
    xlab: i => [pts[i].xlab, ""], tip: i => tipOf(pts[i].tip) }), nav) : null;
  const slKey = sl ? [h("span", { tip: sl.tip, "data-settled-line": "1" }, h("i", { class: "dash", style: { background: C.ink2 } }), sl.label)] : [];
  const el = h("section", { class: "lb-chart", "data-chart": lc.id, "aria-label": lc.title },
    h("div", { class: "lb-chead" },
      h("div", { class: "hx-ch-head" }, h("h4", { class: "hx-ch-title", tip: lc.tip }, lc.title),
        chips.length ? h("div", { class: "row lb-days", role: "group", "aria-label": d.label || null }, chips) : null),
      lc.change ? h("div", { class: "small dim lb-change" }, lc.change) : null),
    plot ? plot.slot : h("p", { class: "small dim lb-empty" }, lc.empty),
    h("div", { class: "lb-cfoot" }, plot ? [legend(lc.legend || [], slKey, lc.colour_by), h("div", { class: "tiny muted" }, hint)] : null));
  sec = { el, after: () => { if (plot) plot.after(); } };
  return sec;
}

function historySection(b, v, nav) {
  const hc = (v.charts || {}).history;
  if (!hc) return null;
  const W = v.words || {};
  const C = palette();
  const hint = TOUCH ? W.hint_touch : W.hint_mouse;
  const pts = hc.points || [];
  const has = k => pts.some(x => x[k] !== null && x[k] !== undefined && isFinite(x[k]));
  const panes = [{ h: HPANES.rows, floor0: true, zero: true, ticks: 3, yfmt: axisNum,
    series: [{ type: "stack", w: sw => (sw < 3 ? 1 : 0.72), parts: (hc.parts || []).map(p => ({ y: pts.map(x => x[p.id]), color: colorOf(p.var) })) }] }];
  const late = pts.map(x => (x.unsettled ? x.deals : null));
  if (late.some(x => x !== null)) panes[0].series.push({ type: "bar", y: late, color: hatchFill(), w: 0.72, opacity: 1 });
  const lines = [];
  const ul = late.some(x => x !== null) ? xBands(hc.unsettled)[0] : null;
  if (ul) lines.push(h("span", { tip: ul.tip, "data-unsettled": "1" }, hatchKey(), ul.label));
  for (const [id, color] of [["value", C.cyan]]) {
    const pane = (hc.panes || []).find(p => p.id === id);
    if (!pane || !has(id)) continue;
    panes.push({ h: HPANES[id], floor0: true, zero: true, ticks: 2, yfmt: moneyAxis(pane.unit),
      series: [{ type: "line", y: pts.map(x => x[id]), color, width: 1.6, dots: true, connect: true }] });
    lines.push(h("span", { tip: pane.tip }, h("i", { class: "thin", style: { background: color } }), pane.label));
  }
  panes[panes.length - 1].h += HPANES.x;
  HEIGHT.set(b.id, panes.reduce((t, p) => t + p.h, 0));
  const shown = h("span", { class: "tiny muted lb-shown", "aria-live": "polite" }, hc.shown_label || "");
  const sc = hc.scroll;
  const vk = `${b.id}:${hc.id}`;
  const vs = VIEWS.get(vk) || {};
  VIEWS.set(vk, vs);
  vs.say = w => {
    shown.textContent = !sc || !w.scrolls ? (hc.shown_label || "") :
      `${sc.words.replace("{a}", (sc.first + w.i0).toLocaleString("en-US")).replace("{b}", (sc.first + w.i1).toLocaleString("en-US"))} — ${w.atEnd ? sc.older : w.atStart ? sc.newer : sc.more}`;
  };
  if (vs.w) vs.say(vs.w);
  const onView = w => { vs.w = w; if (vs.say) vs.say(w); };
  const ex = hc.explore;
  const onPick = ex && ex.href ? i => { if (pts[i]) location.hash = `${ex.href}${ex.href.includes("?") ? "&" : "?"}hmenu=${encodeURIComponent(pts[i].menu)}`; } : null;
  const marks = hc.split ? [{ i: hc.split.i, title: hc.split.tip, cls: "lb-split" }] : [];
  const plot = pts.length ? plotSlot(b, hc.id, hc, el => chart(el, { n: pts.length, label: hc.aria, minSlot: 1.5, snug: true, axisLine: true, panes,
    onView, onPick, marks, xlab: i => pts[i].xlab, tip: i => tipOf(pts[i].tip) }), nav) : null;
  const el = h("section", { class: "lb-chart", "data-chart": hc.id, "aria-label": hc.title },
    h("div", { class: "lb-chead" },
      h("div", { class: "hx-ch-head" }, h("h4", { class: "hx-ch-title", tip: hc.tip }, hc.title), shown),
      hc.latest ? h("div", { class: "small dim lb-latest" }, hc.latest.label) : null,
      hc.split ? h("div", { class: "tiny lb-splitnote", tip: hc.split.tip }, h("i", { class: "lb-splitkey", "aria-hidden": "true" }), hc.split.label) : null),
    plot ? plot.slot : h("p", { class: "small dim lb-empty" }, hc.empty),
    h("div", { class: "lb-cfoot" }, plot ? [legend(hc.legend || [], lines, hc.colour_by), h("div", { class: "tiny muted" }, hint,
      onPick ? ` · ${TOUCH ? ex.hint_touch : ex.hint_mouse}` : "")] : null,
      ex && ex.href ? h("a", { class: "lb-explore small", href: ex.href, tip: ex.tip }, ex.label, " →") : null));
  return { el, after: () => { if (plot) plot.after(); } };
}

function chartsView(el, b, v, nav) {
  const hist = historySection(b, v, nav);
  const secs = [outcomesSection(b, v, nav), hist].filter(Boolean);
  el.replaceChildren(...secs.map(x => x.el));
  return () => { for (const x of secs) x.after(); };
}
