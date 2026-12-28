import { api, h, toast, failed, busy, PAGE, stale, lifecycle, liveAgo, liveUntil, isNum, sw, editing, drafts,
  restoreDrafts, md, safeUrl, usd, when, syncPhase, copyText } from "./core.js";
import { sheet } from "./sheet.js";
import { actBtn, dialog, field, said } from "./taskact.js";

const CSS_V = "3";
const DOT_MS = 2400;
const FOLLOW_MS = 30000;
const LIST_MAX = 5;
const OPEN = new Map();

export function stylesheet() { sheet("execute", CSS_V); }

export const dot = (kind, cls = "") =>
  syncPhase(h("i", { class: "pdot" + (cls ? ` ${cls}` : ""), "data-dot": kind || "gray", "aria-hidden": "true" }), DOT_MS);

const fill = (tpl, vals) => String(tpl ?? "").replace(/\{(\w+)\}/g, (m, k) =>
  vals && vals[k] !== undefined && vals[k] !== null ? String(vals[k]) : m);
const qty = v => isNum(v) ? v.toLocaleString("en-US", { maximumFractionDigits: Math.abs(v) < 10 ? 2 : Math.abs(v) < 100 ? 1 : 0 }) : "—";
const count = (pair, n) => n === 1 ? pair[0] : fill(pair[1], { n: qty(n) });
const money = (v, cur = "USD") => !isNum(v) ? "—" : cur === "USD" ? usd(v)
  : `${v < 0 ? "−" : ""}${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${cur}`;
const day = ts => isNum(ts) ? new Date(ts * 1000).toISOString().slice(0, 10) : "—";
const list = v => Array.isArray(v) ? v : [];
const path = (ctx, rest) => `businesses/${ctx.b.id}/process${rest ? `/${rest}` : ""}`;

const own = ctx => (ctx.v.partners || {}).currency || "USD";

function fold(ctx, key, summary, body, cls = "") {
  const k = `${ctx.b.id}:${key}`;
  const d = h("details", { class: "exc-fold" + (cls ? ` ${cls}` : ""), "data-part": key }, h("summary", null, summary), body);
  if (OPEN.get(k)) d.open = true;
  d.addEventListener("toggle", () => { if (d.open) OPEN.set(k, true); else OPEN.delete(k); });
  return d;
}

function spots(root) {
  const n = {};
  return [...root.querySelectorAll("a, button, input, summary")].map(el => {
    const sec = el.closest("[data-sec]"), k = el.dataset.fk || `${sec ? sec.dataset.sec : ""}|${el.textContent}`;
    n[k] = (n[k] || 0) + 1;
    return [el, `${k}#${n[k]}`];
  });
}

function cut(ctx, key, rows, draw, { max = LIST_MAX, cls = "exc-list" } = {}) {
  const k = `${ctx.b.id}:${key}:all`, M = ctx.W.more;
  const ul = h("ul", { class: cls, id: `exc-${key}` });
  const paint = () => ul.replaceChildren(...(OPEN.get(k) ? rows : rows.slice(0, max)).map(r => h("li", null, draw(r))));
  paint();
  if (rows.length <= max) return ul;
  const btn = h("button", { class: "exc-more", type: "button", "aria-controls": `exc-${key}` });
  const label = () => {
    btn.textContent = OPEN.get(k) ? M.less : fill(M.all, { n: qty(rows.length) });
    btn.setAttribute("aria-expanded", OPEN.get(k) ? "true" : "false");
  };
  btn.addEventListener("click", () => { if (OPEN.get(k)) OPEN.delete(k); else OPEN.set(k, true); paint(); label(); });
  label();
  return h("div", { class: "exc-cut" }, ul, btn);
}

function section(ctx, id, extra, ...body) {
  const kids = body.flat(Infinity).filter(Boolean), title = ctx.W.sections[id];
  if (!kids.length) {
    return h("section", { class: "exc-none", "data-sec": id }, h("h3", null, title), h("p", null, ctx.W.empty[id]), extra);
  }
  return h("section", { class: "card exc-sec", "data-sec": id }, h("div", { class: "exc-sh" }, h("h3", null, title), extra), ...kids);
}

async function send(ctx, rest, body = {}) {
  try {
    const r = await api(path(ctx, rest), { body });
    said(r, ctx.W.said);
    await ctx.reload();
    return true;
  } catch (e) {
    failed(e);
    if (e && e.status === 409) await ctx.reload();
    return false;
  }
}
const button = ([label, tip], fn, cls = "") =>
  h("button", { class: "btn sm" + (cls ? ` ${cls}` : ""), type: "button", tip, onclick: busy(fn) }, label);

const form = (ctx, { rest, ...more }) => dialog({ ...more, url: path(ctx, rest), cancel: ctx.W.dialog.cancel, after: ctx.reload, fallback: ctx.W.said });
function askText(ctx, D, vals, rest, name, more = {}) {
  const ta = h("textarea", { rows: 4, maxlength: "8000" });
  return form(ctx, { title: fill(D.title, vals), fields: [field(D.label, ta, D.hint)], ok: D.ok, bad: D.missing, rest,
    read: () => ta.value.trim() ? { ...more, [name]: ta.value.trim() } : D.missing ? null : { ...more } });
}

export async function renderExecute(box, b, V) {
  stylesheet();
  const nav = PAGE.nav;
  const sell = h("div", { class: "exc-sell" });
  let bad = null;
  const [v] = await Promise.all([api(`businesses/${b.id}/process`).catch(e => { bad = e; }),
    import("./exit.js").then(m => m.renderExit(sell, b, V)).catch(() => { sell.dataset.failed = "1"; })]);
  if (stale(nav)) return;
  const root = h("div", { class: "exc-tab", "data-bid": b.id });
  box.appendChild(root);
  if (!v) { root.append(sell); throw bad || new Error(""); }
  const ctx = { b, root, sell, seen: "" };
  ctx.reload = async () => {
    let nv;
    try { nv = await api(`businesses/${b.id}/process`); } catch { return; }
    if (stale(nav) || !root.isConnected) return;
    const now = JSON.stringify(nv);
    if (now === ctx.seen) return;
    const saved = drafts(root), at = (spots(root).find(([el]) => el === document.activeElement) || [])[1];
    draw(ctx, nv, now);
    restoreDrafts(root, saved);
    const back = at && spots(root).find(([, k]) => k === at);
    if (back) back[0].focus({ preventScroll: true });
  };
  draw(ctx, v, JSON.stringify(v));
  const life = lifecycle(root);
  life.every(FOLLOW_MS, () => { if (ctx.v.process && !document.hidden && !editing(root)) ctx.reload(); });
  showSection(root, V);
}

let shown = "";
function showSection(root, V) {
  const want = V && V.params ? V.params.get("show") : "";
  const here = `${PAGE.nav}:${want}`;
  if (!want || shown === here) return;
  shown = here;
  const go = (n = 40) => requestAnimationFrame(() => {
    const el = root.isConnected && sectionOf(root, want);
    if (el) into(el);
    else if (n > 0) go(n - 1);
  });
  go();
}
function into(el) {
  let sc = el.parentElement;
  while (sc && sc !== document.body && !/(auto|scroll)/.test(getComputedStyle(sc).overflowY)) sc = sc.parentElement;
  if (sc && sc !== document.body) sc.scrollTop += el.getBoundingClientRect().top - sc.getBoundingClientRect().top - 12;
  else el.scrollIntoView({ block: "start" });
}
const sectionOf = (root, key) => root.querySelector(`:scope > [data-sec="${CSS.escape(key)}"]`);

function draw(ctx, v, seen) {
  ctx.v = v; ctx.W = v.words; ctx.seen = seen;
  const failedSell = ctx.sell.dataset.failed;
  ctx.root.replaceChildren(statusSec(ctx), processSec(ctx), portfoliosSec(ctx),
    failedSell ? section(ctx, "selling")
      : h("section", { class: "exc-selling", "data-sec": "selling" }, h("h3", null, ctx.W.sections.selling), ctx.sell),
    partnersSec(ctx), moneySec(ctx), mailSec(ctx), syncSec(ctx));
}

function statusSec(ctx) {
  const { v, W } = ctx, s = v.status || {}, S = W.status;
  const robot = s.robot && s.robot.words ? s.robot : null;
  return h("section", { class: "card exc-sec exc-status", "data-sec": "status", "data-state": s.state || "none" },
    h("div", { class: "exc-top" },
      dot(s.dot, "big"),
      h("div", { class: "exc-say" },
        h("h2", null, s.label, " ", isNum(s.since) ? h("span", { class: "exc-since", title: when(s.since) }, fill(S.since, { when: day(s.since) })) : null),
        s.intro ? h("p", { class: "exc-words" }, s.intro) : s.words && s.state !== "none" ? h("p", { class: "exc-words" }, s.words) : null,
        s.reason && s.reason !== s.words ? h("p", { class: "exc-reason" }, s.reason) : null,
        robot ? h("p", { class: "exc-robot small" }, fill(S.robot, { words: robot.words }),
          robot.run_id ? h("button", { class: "exc-more", type: "button",
            onclick: () => import("./console.js").then(m => m.openRun(robot.run_id)).catch(failed) }, S.watch) : null)
          : v.process ? h("p", { class: "exc-robot small muted" }, S.robot_idle,
            s.ask ? h("button", { class: "exc-more exc-ask", type: "button", tip: S.ask[1],
              onclick: () => askText(ctx, W.ask, {}, s.ask, "steer") }, S.ask[0]) : null,
            s.question ? h("a", { class: "exc-more exc-ask", href: safeUrl(s.question.href, { hash: true }) || "#", tip: s.question.tip }, s.question.label) : null,
            s.held ? ` ${s.held}` : null) : null),
      actionBtn(ctx, s.action)),
    todo(ctx),
    h("div", { class: "exc-foot" }, v.process ? scaleBox(ctx) : null, s.note ? h("p", { class: "small exc-note" }, s.note) : null,
      h("p", { class: "small dim exc-warn" }, S.warn_only)));
}

function actionBtn(ctx, a) {
  if (!a || !a.label) return null;
  const cls = "btn primary exc-act", href = safeUrl(a.href, { hash: true });
  if (!a.href) return h("button", { class: cls, type: "button", "data-op": a.op, tip: a.tip, onclick: busy(() => send(ctx, a.op)) }, a.label);
  const at = (/^#\/b\/([^/]+)\/execute\?show=([a-z]+)$/.exec(href || "") || []).slice(1);
  const jump = at[0] === ctx.b.id ? e => {
    const el = e.ctrlKey || e.metaKey || e.shiftKey || e.altKey ? null : sectionOf(ctx.root, at[1]);
    if (!el) return;
    e.preventDefault();
    into(el);
    el.tabIndex = -1;
    el.focus({ preventScroll: true });
  } : null;
  return h("a", { class: cls, href: href || "#", "data-op": a.op, tip: a.tip, onclick: jump }, a.label);
}

function todo(ctx) {
  const { v, W } = ctx, S = W.status, mine = list(v.tasks), robots = list(v.issues).filter(i => i.waits === "robot");
  const steps = Object.fromEntries(list((v.process || {}).steps).map(x => [x.key, x.title]));
  const line = t => h("li", null, h("a", { href: safeUrl(t.href, { hash: true }) || "#", "data-kind": t.kind, "data-level": t.level || null },
    h("span", { class: "exc-tt" }, t.title), h("span", { class: "exc-whose" }, t.waits)));
  const issue = x => h("div", { class: "exc-issue", "data-level": x.level || null },
    h("div", { class: "exc-itext" }, h("b", null, x.title), steps[x.step] && !x.title.includes(steps[x.step]) ? h("span", { class: "dim" }, ` · ${steps[x.step]}`) : null,
      x.body && x.body !== x.title ? h("p", { class: "small dim" }, x.body) : null));
  return [mine.length ? h("div", { class: "exc-todo exc-mine" }, h("h4", null, S.tasks), h("ul", { class: "exc-short" }, mine.slice(0, LIST_MAX).map(line)),
      h("a", { class: "exc-more", href: `#/b/${ctx.b.id}/tasks`, tip: S.tasks_all[1] }, mine.length > LIST_MAX ? `${fill(S.tasks_more, { n: qty(mine.length - LIST_MAX) })} · ${S.tasks_all[0]}` : S.tasks_all[0])) : null,
    robots.length ? h("div", { class: "exc-todo exc-robots" }, h("h4", null, S.robots), cut(ctx, "todo", robots, issue, { max: 3 })) : null];
}

function scaleBox(ctx) {
  const c = ctx.v.scale || {}, W = ctx.W.scale;
  const cur = c.currency || "USD", now = isNum(c.target) ? String(c.target) : "";
  const inp = h("input", { type: "number", min: "1", step: "any", inputmode: "decimal", class: "exc-num", "aria-label": fill(W.aria, { currency: cur }),
    value: now, disabled: !!ctx.b.archived, "data-draft": `process:${ctx.b.id}:scale` });
  const save = h("button", { class: "btn sm", type: "submit", hidden: true }, W.save);
  const changed = () => { save.hidden = inp.value.trim() === now; };
  inp.addEventListener("input", changed);
  const box = h("form", { class: "exc-scale", novalidate: true, onsubmit: async e => {
    e.preventDefault();
    const n = Number(inp.value);
    if (!inp.value.trim() || !(n >= 1)) { toast(W.bad, "error"); inp.focus(); return; }
    inp._typed = false;
    await send(ctx, "scale", { target: n });
  } }, h("label", null, h("span", null, W.before), h("span", { class: "exc-cur" }, cur === "USD" ? "$" : cur), inp, h("span", null, W.after)), save,
  c.own ? h("button", { class: "exc-more", type: "button", tip: W.general[1], disabled: !!ctx.b.archived,
    onclick: busy(() => { inp._typed = false; return send(ctx, "scale", { target: null }); }) }, fill(W.general[0], { amount: c.general_words }))
    : now ? h("a", { class: "exc-more", href: "#/settings?s=scalable", tip: W.is_general_tip }, W.is_general) : null,
  c.words ? h("p", { class: "small dim" }, c.words) : null);
  requestAnimationFrame(changed);
  return box;
}

function processSec(ctx) {
  const P = ctx.v.process;
  if (!P || !list(P.steps).length) return section(ctx, "process");
  const k = `${ctx.b.id}:step`, chain = h("ol", { class: "exc-chain" });
  const paint = focus => {
    const on = OPEN.get(k);
    chain.replaceChildren(...P.steps.flatMap(s => [stepNode(ctx, s, on === s.key, () => {
      if (OPEN.get(k) === s.key) OPEN.delete(k); else OPEN.set(k, s.key);
      paint(s.key);
    }), on === s.key ? h("li", { class: "exc-detail", id: "exc-step-detail" }, stepDetail(ctx, s, () => { OPEN.delete(k); paint(s.key); })) : null])
      .filter(Boolean));
    if (focus) { const el = chain.querySelector(`[data-fk="step:${CSS.escape(focus)}"]`); if (el) el.focus({ preventScroll: true }); }
  };
  paint();
  return section(ctx, "process", null, P.summary ? h("p", { class: "exc-sum" }, P.summary) : null, chain);
}

function days(ctx, d) {
  if (!d || !isNum(d.typical) && !isNum(d.max)) return "";
  const N = ctx.W.n.days, S = ctx.W.step;
  const most = isNum(d.max) ? fill(S.days_max, { n: count(N, d.max) }) : "";
  return isNum(d.typical) ? count(N, d.typical) + (most && d.max !== d.typical ? `, ${most}` : "") : most;
}
const carrier = (ctx, s) => (s.channel || {}).words || ((s.channel || {}).partner || {}).name || ctx.W.step.no_channel;

function stepNode(ctx, s, on, toggle) {
  const { W } = ctx, u = s.units || {};
  return h("li", { class: "exc-step", "data-key": s.key, "data-state": s.state, "data-optional": s.required === false ? "1" : null },
    h("button", { type: "button", "aria-expanded": on ? "true" : "false", "aria-controls": on ? "exc-step-detail" : null,
      "data-fk": `step:${s.key}`, onclick: toggle },
    h("span", { class: "exc-knot" }, dot(s.dot)),
    h("b", { class: "exc-title" }, s.title),
    h("span", { class: "exc-state", "data-working": s.working || null }, s.label),
    h("span", { class: "exc-by" }, carrier(ctx, s)),
    days(ctx, s.days) ? h("span", { class: "exc-days" }, days(ctx, s.days)) : null,
    s.required === false ? h("span", { class: "exc-days" }, W.step.some_units) : null,
    u.here ? h("span", { class: "exc-here" }, count(W.n.units_here, u.here)) : null,
    u.overdue ? h("span", { class: "exc-late" }, count(W.n.overdue, u.overdue)) : null));
}

const every = (ctx, m) => { const u = m % 1440 === 0 ? ["d", m / 1440] : m % 60 === 0 ? ["h", m / 60] : ["m", m]; return fill(ctx.W.minutes[u[0]], { n: qty(u[1]) }); };

function stepDetail(ctx, s, close) {
  const { W } = ctx, S = W.step, c = s.channel || {}, u = s.units || {}, code = s.code, cap = s.capacity;
  const row = (label, ...val) => { const x = val.flat().filter(Boolean); return x.length ? [h("dt", null, label), h("dd", null, ...x)] : []; };
  const dotSep = " · ";
  return h("div", { class: "exc-open", role: "region", "aria-label": s.title },
    h("div", { class: "exc-ohead" }, dot(s.dot), h("h4", null, s.title), h("span", { class: "exc-pill", "data-state": s.state }, s.label),
      h("button", { class: "exc-x", type: "button", "aria-label": S.close, onclick: close }, "×")),
    s.why ? h("p", { class: "exc-why" }, s.why) : null,
    s.working ? h("p", { class: "exc-robot small" }, s.working === "queued" ? S.robot_soon : S.robot_now, " ", s.run_id && s.working !== "queued" ? h("button", { class: "exc-more", type: "button",
      onclick: () => import("./console.js").then(m => m.openRun(s.run_id)).catch(failed) }, S.watch) : null) : null,
    stageList(ctx, s),
    code && code.incident ? incidentBox(ctx, code.incident, code) : null,
    h("dl", { class: "exc-dl" },
      row(S.what, s.what), row(S.done_when, s.done_when),
      row(S.channel, carrier(ctx, s)), row(S.why_channel, c.why),
      row(S.capacity, cap ? cap.words || [isNum(cap.has) ? fill(S.carries, { n: qty(cap.has) }) : "", isNum(cap.need) ? fill(S.need, { n: qty(cap.need) }) : ""].filter(Boolean).join(", ") : ""),
      row(S.days, days(ctx, s.days)),
      row(S.units, u.here || u.passed ? [count(W.n.units_here, u.here || 0), u.overdue ? h("span", { class: "neg" }, `, ${count(W.n.overdue, u.overdue)}`) : null,
        u.passed ? `, ${fill(S.passed, { n: qty(u.passed) })}` : ""] : null),
      code ? row(S.code, code.stopped && code.status !== "paused" ? fill(W.code_status.stopped, { why: code.stopped }) : W.code_status[code.status] || code.status,
        isNum(code.every) ? dotSep + fill(S.every, { every: every(ctx, code.every) }) : null,
        dotSep, isNum(code.last_ok_at) ? h("span", { title: when(code.last_ok_at) }, `${S.last_ok} `, liveAgo(code.last_ok_at, { fine: false })) : S.never_ok,
        isNum(code.next_at) && code.status === "active" && !code.stopped ? [dotSep, liveUntil(code.next_at, { prefix: `${S.next} `, done: S.next_due, precision: "m" })] : null,
        code.waiting ? [dotSep, code.waiting] : null) : []),
    s.design ? fold(ctx, `design:${s.key}`, S.design, h("div", { class: "md exc-md", html: md(s.design) })) : null,
    code && code.output ? fold(ctx, `output:${s.key}`, S.output, h("pre", { class: "exc-pre", tabindex: "0" }, code.output)) : null,
    s.task || s.switch || list(s.can).length ? h("div", { class: "exc-btns" },
      s.task ? h("a", { class: "btn sm primary exc-steptask", href: safeUrl(s.task.href, { hash: true }) || "#", tip: s.task.tip }, s.task.label) : null,
      s.switch ? switchBtn(ctx, s.switch) : null,
      list(s.can).filter(op => W.step_ops[op]).map(op => button(W.step_ops[op === "build" && s.check ? "check" : op],
        () => op === "rework" ? askText(ctx, W.rework, { title: s.title }, `step/${s.key}/rework`, "steer") : send(ctx, `step/${s.key}/${op}`),
        MAIN_OPS.includes(op) && !s.switch && !s.task ? "primary" : ""))) : null);
}

const MAIN_OPS = ["find", "build"];

function stageList(ctx, s) {
  const rows = list(s.stages);
  return rows.length ? h("ol", { class: "exc-stages", "aria-label": ctx.W.step.stages }, rows.map(x =>
    h("li", { "data-st": x.state }, h("b", null, x.label, h("i", null, ctx.W.step.stage[x.state] || "")), x.text ? h("span", null, x.text) : null))) : null;
}

function switchBtn(ctx, x) {
  return button([x.label, x.tip], async () => {
    try {
      const on = x.op === "buy" ? (await import("./autopilot.js")).autopilotDialog : (await import("./exit.js")).exitDialog;
      if (await on(ctx.b.id)) await ctx.reload();
    } catch (e) { failed(e); }
  }, "primary");
}

function incidentBox(ctx, x, code) {
  const { W } = ctx, S = W.step, tries = Array.isArray(x.attempts) ? x.attempts.length : x.attempts;
  const now = x.repairing ? S.incident_robot : code.status === "paused" ? S.incident_paused
    : code.stopped ? fill(S.incident_stopped, { why: code.stopped }) : x.gave_up ? S.incident_gave_up : S.incident_next;
  return h("div", { class: "exc-incident" },
    h("b", null, S.incident), isNum(x.since) ? h("span", { class: "dim" }, ` ${S.incident_since} ${when(x.since)}`) : null,
    x.text ? h("p", null, x.text) : null,
    list(x.attempts).length ? h("ul", { class: "small" }, x.attempts.map(a => h("li", null, `${when(a.at)}: ${a.text || ""}`))) : null,
    h("p", { class: "small dim" }, [tries ? `${count(W.n.tries, tries)}.` : "", now].filter(Boolean).join(" ")));
}

function portfoliosSec(ctx) {
  const { v, W } = ctx, D = v.portfolios || {}, rows = list(D.rows);
  const live = rows.filter(r => !["settled", "expired", "discarded"].includes(r.stage)), over = rows.filter(r => !live.includes(r));
  const buy = D.buy ? buySwitch(ctx, D.buy) : null;
  if (!rows.length && !buy) return section(ctx, "portfolios");
  return section(ctx, "portfolios", null, buy,
    live.length ? cut(ctx, "portfolios", live, r => portfolio(ctx, r), { cls: "exc-list exc-pfs" }) : null,
    rows.length ? null : h("p", { class: "dim exc-line" }, W.empty.portfolios),
    D.more ? h("p", { class: "small dim exc-line" }, fill(W.portfolios.more, { n: qty(D.more) })) : null,
    over.length ? fold(ctx, "over", count(W.n.earlier_ends, over.length), cut(ctx, "over-rows", over, r => portfolio(ctx, r), { cls: "exc-list exc-pfs" })) : null);
}

function buySwitch(ctx, B) {
  const bid = ctx.b.id;
  const s = sw(B.switch || "", !!B.on, async on => {
    const input = s.querySelector("input");
    try {
      if (on) {
        const { autopilotDialog } = await import("./autopilot.js");
        if (!(await autopilotDialog(bid))) { input.checked = false; return; }
      } else {
        const r = await api(`businesses/${bid}`, { method: "PATCH", body: { autopilot: false } });
        toast((r && r.said) || ctx.W.said, "success");
      }
      await ctx.reload();
    } catch (e) { input.checked = !on; failed(e); }
  });
  return h("div", { class: "exc-buy", "data-on": B.on ? "1" : "0" }, h("h4", null, ctx.W.portfolios.buy_title), s,
    B.words ? h("p", { class: "small dim" }, B.words) : null);
}

function portfolio(ctx, r) {
  const { W } = ctx, P = W.portfolios, href = safeUrl(r.href, { hash: true }) || `#/b/${ctx.b.id}/portfolios?p=${r.trade_id}`;
  const facts = [isNum(r.units) ? count(W.n.units, r.units) : "", isNum(r.capital) ? fill(P.capital, { amount: money(r.capital, own(ctx)) }) : "", isNum(r.at) ? day(r.at) : ""].filter(Boolean);
  return h("article", { class: "exc-pf", "data-trade": r.trade_id, "data-stage": r.stage },
    h("div", { class: "exc-pfh" },
      h("a", { class: "exc-pft", href, title: P.open_tip }, `#${r.trade_id} ${r.title || ""}`.trim()),
      h("span", { class: "exc-pill", "data-stage": r.stage }, P.stage[r.stage] || r.stage), r.mark_words ? h("span", { class: "exc-pill" }, r.mark_words) : null,
      r.overdue ? h("span", { class: "exc-pill", "data-late": "1" }, count(W.n.overdue, r.overdue)) : null,
      h("span", { class: "small dim exc-facts" }, facts.join(" · ")),
      h("div", { class: "exc-btns" },
        r.flow && list(r.lines).length ? button([P.move, P.move_tip], () => moveDialog(ctx, r), "ghost") : null,
        r.can_buy ? h("a", { class: "btn sm exc-buybtn", href, title: P.buy_tip }, P.buy) : null)),
    r.words ? h("p", { class: "small dim exc-line" }, r.words) : null,
    track(ctx, r));
}

function track(ctx, r) {
  const P = ctx.W.portfolios, S = P.stage, steps = list(r.track), ends = { sold: 0, ...(r.ends || {}) };
  const buys = new Set(list((ctx.v.process || {}).steps).filter(s => s.kind === "buy").map(s => s.key));
  const waits = ["created", "ready"].includes(r.stage), unbought = waits || !r.flow && r.stage !== "bought";
  const cells = [{ key: "created", title: S.created, qty: waits ? r.units : 0, state: waits ? "here" : "passed" },
    steps.some(c => buys.has(c.key)) ? null : { key: "bought", title: S.bought, qty: r.stage === "bought" ? r.units : 0, state: unbought ? "ahead" : r.stage === "bought" ? "here" : "passed" },
    ...steps, ...Object.keys(P.ends).filter(k => k in ends && (k === "sold" || ends[k] > 0)).map(k => ({ key: k, title: P.ends[k], qty: ends[k], state: ends[k] > 0 ? "end" : "ahead" })),
    { key: "settled", title: S.settled, qty: 0, state: r.stage === "settled" ? "passed" : r.stage === "settling" ? "here" : "ahead" }].filter(Boolean);
  const mark = c => c.qty ? qty(c.qty) : c.state === "here" ? "…" : c.state === "passed" ? h("span", null, h("span", { "aria-hidden": "true" }, "✓"), h("span", { class: "exc-hid" }, P.passed)) : "–";
  return h("ol", { class: "exc-track", "aria-label": P.track_aria },
    cells.map(c => h("li", { "data-state": c.state || "ahead", "data-key": c.key }, h("b", null, mark(c)), h("span", { title: c.title }, c.title))));
}

function moveDialog(ctx, r) {
  const M = ctx.W.move, lines = list(r.lines), ends = Object.entries(ctx.W.portfolios.ends);
  const places = [...list((ctx.v.portfolios || {}).places).map(s => [s.key, s.title]), ...ends];
  const names = Object.fromEntries([...list((ctx.v.process || {}).steps).map(s => [s.key, s.title]), ...places]);
  const opt = ([k, t]) => h("option", { value: k }, t), pick = rows => h("select", null, rows.map(opt));
  const line = pick(lines.map(x => [x.line, x.title || x.line])), from = h("select"), to = h("select");
  const n = h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", class: "exc-num" }), why = h("textarea", { rows: 2, maxlength: "1000" });
  const here = () => (lines.find(l => String(l.line) === line.value) || {}).at || {};
  const other = () => {
    const was = to.value;
    to.replaceChildren(opt(["", M.choose]), ...places.filter(([k]) => k !== from.value).map(opt));
    if ([...to.options].some(o => o.value === was)) to.value = was;
    n.max = String(here()[from.value] || "");
  };
  const at = () => {
    from.replaceChildren(...Object.entries(here()).filter(([, q]) => q > 0).map(([k, q]) => opt([k, `${names[k] || k} (${qty(q)})`])));
    other();
  };
  line.addEventListener("change", at);
  from.addEventListener("change", other);
  at();
  return form(ctx, { title: M.title, intro: M.intro, ok: M.ok, bad: M.missing, rest: `flow/${r.flow}/move`,
    fields: [field(M.line, line), h("div", { class: "exc-two" }, field(M.from, from), field(M.to, to)), field(M.qty, n), field(M.why, why)],
    read: () => {
      const q = Number(n.value), most = here()[from.value] || 0;
      if (!n.value.trim() || !(q > 0 && isFinite(q)) || !why.value.trim() || !from.value || !to.value) return null;
      if (q > most + 1e-9) return fill(M.too_many, { n: qty(most), place: names[from.value] || from.value });
      return { line: line.value, frm: from.value, dst: to.value, qty: q, why: why.value.trim() };
    } });
}

function partnersSec(ctx) {
  const P = ctx.W.partners, rows = list((ctx.v.partners || {}).rows);
  const mine = rows.filter(p => ["chosen", "setup", "checking", "live"].includes(p.status)), rest = rows.filter(p => !mine.includes(p));
  return section(ctx, "partners", null, mine.map(p => partner(ctx, p)),
    rest.length ? fold(ctx, "considered", `${P.considered} (${qty(rest.length)})`, cut(ctx, "considered-rows", rest, p => other(ctx, p))) : null);
}

const stepNames = (ctx, keys) => { const t = Object.fromEntries(list((ctx.v.process || {}).steps).map(s => [s.key, s.title])); return list(keys).map(k => t[k] || k).join(", "); };
const partnerPill = (ctx, p) => h("span", { class: "exc-pill", "data-partner": p.status }, p.label);

function partner(ctx, p) {
  const { W } = ctx, P = W.partners, site = safeUrl(p.site), steps = list(p.carries).map(s => s.title).join(", ");
  const facts = Object.values(p.facts || {});
  return h("article", { class: "exc-partner", "data-partner": p.id },
    h("div", { class: "exc-pfh" }, h("h4", null, p.name), partnerPill(ctx, p),
      h("span", { class: "small dim exc-facts" }, [p.location, steps ? fill(P.for_steps, { steps }) : ""].filter(Boolean).join(" · ")),
      site ? h("a", { class: "small", href: site, target: "_blank", rel: "noopener noreferrer" }, P.site) : null),
    p.why ? h("p", { class: "exc-line" }, h("b", null, `${P.why}: `), p.why) : null,
    p.approved && p.terms_words ? h("p", { class: "small dim exc-line exc-terms" }, p.terms_words) : null,
    facts.length ? h("div", null, h("h5", null, P.facts), h("dl", { class: "exc-factgrid" }, facts.map(f => h("div", null, h("dt", null, f.label),
      h("dd", null, f.words), h("dd", { class: "exc-src", title: f.evidence || null }, [f.source_words, day(f.at), f.stale ? P.stale : ""].filter(Boolean).join(", ")))))) : null,
    ...compare(ctx, p), legs(ctx, p),
    p.brief ? fold(ctx, `brief:${p.id}`, P.task, [h("div", { class: "md exc-md", html: md(p.brief) }),
      p.task_id ? h("a", { class: "small", href: `#/b/${ctx.b.id}/tasks?q=${p.task_id}` }, P.task_link) : null]) : null,
    list(p.can).length ? h("div", { class: "exc-btns" }, p.can.filter(op => op === "approve" ? p.approve : P.ops[op]).map(op => op === "approve"
      ? actBtn(p.approve, ctx.reload, { cls: p.approved ? "ghost" : "", fallback: W.said })
      : button(P.ops[op], () => askText(ctx, op === "drop" ? W.drop : W.confirm, { name: p.short || p.name }, `partner/${p.id}/${op}`, "why"), op === "drop" ? "ghost" : ""))) : null);
}

const table = (heads, rows, cls = "") => h("div", { class: "exc-tw" }, h("table", { class: `t exc-t ${cls}`.trim() },
  h("thead", null, h("tr", null, heads.map(([t, num]) => h("th", { class: num ? "num" : null, scope: "col" }, t)))),
  h("tbody", null, rows.map(cells => h("tr", null, cells.map((c, i) => h("td", { class: heads[i][1] ? "num" : null, "data-l": heads[i][0] }, c)))))));

function compare(ctx, p) {
  const P = ctx.W.partners;
  return Object.entries(p.score || {}).filter(([, s]) => s && list(s.rows).length > 1).map(([key, s]) =>
    fold(ctx, `compare:${p.id}:${key}`, fill(P.compare, { step: stepNames(ctx, [key]) }), table([[P.name], [P.cost_unit, 1], [P.days, 1], [P.verdict]],
      s.rows.map(x => [x.partner === p.id ? h("b", null, x.name) : x.name, money(x.cost_unit, own(ctx)), qty(x.days), x.why]), "exc-cmp")));
}
function legs(ctx, p) {
  const P = ctx.W.partners, rows = list(p.legs);
  if (!rows.length) return null;
  const sum = k => rows.every(x => isNum(x[k])) ? rows.reduce((a, x) => a + x[k], 0) : null;
  const body = rows.map(x => [h("span", { title: x.evidence || null }, x.leg), money(x.cost_unit, own(ctx)), qty(x.days), isNum(x.km) ? `${qty(x.km)} km` : "—"]);
  if (rows.length > 1) body.push([h("b", null, P.total), h("b", null, money(sum("cost_unit"), own(ctx))), h("b", null, qty(sum("days"))), isNum(sum("km")) ? `${qty(sum("km"))} km` : "—"]);
  return fold(ctx, `legs:${p.id}`, P.legs, table([[P.leg], [P.cost, 1], [P.days, 1], [P.km, 1]], body));
}
const other = (ctx, p) => h("div", { class: "exc-other" }, h("b", null, p.name), " ", partnerPill(ctx, p),
  h("p", { class: "small dim" }, [p.location, stepNames(ctx, p.steps)].filter(Boolean).join(" · "), p.why ? h("span", null, h("br"), p.why) : null));

function moneySec(ctx) {
  const { v, W } = ctx, M = W.money, D = v.money || {}, rows = list(D.rows), entries = list(D.entries), st = list(D.statements);
  if (!rows.length && !entries.length && !st.length) return section(ctx, "money");
  const name = x => x && typeof x === "object" ? x.name : x || "—";
  const read = (x, k) => ({ [k]: x[k], currency: x.currency });
  const net = r => h("b", { class: r.net < 0 ? "gold" : r.net > 0 ? "pos" : "dim" }, r.net < 0 ? fill(M.net_owe, { amount: money(-r.net, r.currency) })
    : r.net > 0 ? fill(M.net_owed, { amount: money(r.net, r.currency) }) : M.net_even);
  const entry = x => h("div", { class: "exc-entry" },
    h("span", { class: "exc-eamt" + (x.amount > 0 ? " pos" : "") }, money(x.amount, x.currency)),
    h("div", { class: "exc-itext" }, h("b", null, x.label), ` · ${name(x.partner)} `, h("span", { class: "exc-pill", "data-entry": x.status }, x.words),
      h("p", { class: "small dim" }, [x.why, x.ref, isNum(x.due_at) ? `${M.due} ${day(x.due_at)}` : day(x.at)].filter(Boolean).join(" · "))),
    h("div", { class: "exc-btns" }, list(x.can).filter(op => M.ops[op]).map(op => button(M.ops[op], () => op === "settle" ? send(ctx, `entry/${x.id}/settle`, read(x, "amount"))
      : askText(ctx, { title: M.why_title, label: M.why_label, hint: M.why_hint, ok: M.ops[op][0], missing: M.why_missing },
        { op: M.ops[op][0], amount: money(x.amount, x.currency), name: name(x.partner) }, `entry/${x.id}/${op}`, "why", read(x, "amount")), "ghost"))));
  const statement = x => h("div", { class: "exc-entry" }, h("span", { class: "exc-eamt" }, money(x.stated, x.currency)),
    h("div", { class: "exc-itext" }, h("b", null, name(x.partner)), ` · ${x.ref || ""} `, h("span", { class: "exc-pill", "data-st": x.status }, x.words),
      h("p", { class: "small dim" }, `${fill(M.stated, { amount: money(x.stated, x.currency) })}, ${fill(M.ours, { amount: money(x.ours, x.currency) })}`,
        isNum(x.period_from) && isNum(x.period_to) ? ` · ${day(x.period_from)} – ${day(x.period_to)}` : ""),
      x.found && x.status !== "matched" ? h("p", { class: "small dim" }, x.found) : null),
    h("div", { class: "exc-btns" }, list(x.can).filter(op => M.ops[op]).map(op => button(M.ops[op], () => send(ctx, `statement/${x.id}/${op}`, read(x, "stated")), "ghost"))));
  return section(ctx, "money", null,
    rows.length ? table([[M.partner], [M.owed_to_us, 1], [M.we_owe, 1], [M.expected, 1], [M.due], [M.net, 1]], rows.map(r => [name(r.partner),
      money(r.owed_to_us, r.currency), money(r.we_owe, r.currency), money(r.expected, r.currency),
      [h("span", { class: r.overdue ? "neg" : null }, day(r.due_at)), r.disputed ? h("div", { class: "small neg" }, `${fill(M.disputed, { amount: money(r.disputed, r.currency) })}`) : null], net(r)]), "exc-net") : null,
    h("p", { class: "small dim exc-line" }, M.no_pay),
    entries.length ? fold(ctx, "entries", `${M.entries} (${qty(entries.length)})`, cut(ctx, "entry-rows", entries, entry)) : null,
    st.length ? fold(ctx, "statements", `${M.statements} (${qty(st.length)})`, cut(ctx, "statement-rows", st, statement)) : null);
}

function mailSec(ctx) {
  const { v, W } = ctx, M = W.mail, D = v.mail || {}, waiting = list(D.waiting), recent = list(D.recent), asks = list(v.actions), strange = list(D.unknown);
  const mine = waiting.filter(m => m.waits !== "robot"), robots = waiting.filter(m => m.waits === "robot");
  if (!waiting.length && !recent.length && !asks.length && !strange.length) return section(ctx, "mail");
  const name = x => (x && typeof x === "object" ? x.name : x) || "—";
  const byHand = m => list(m.can).includes("approve") && (m.status === "waiting" ? m.can.includes("sent") : (D.plug || {}).name === "manual");
  const words = (m, op) => op === "dismiss" && m.direction === "in" ? M.put_away : op === "approve" && byHand(m) ? M.ops.approve_by_hand : M.ops[op];
  const ops = m => list(m.can).filter(op => M.ops[op]).map(op => button(words(m, op),
    () => op === "reply" ? askText(ctx, { title: M.reply_title, label: M.reply_label, hint: M.reply_hint, ok: M.reply_ok, missing: M.reply_missing },
      { name: name(m.partner) }, `mail/${m.id}/reply`, "text")
      : send(ctx, `mail/${m.id}/${op}`, op === "approve" ? { sha: m.sha } : {}), op === "dismiss" ? "ghost" : ""));
  const letter = m => h("div", { class: "exc-letter" },
    h("p", { class: "small" }, h("span", { class: "dim" }, `${M.subject}: `), m.subject || "—"),
    h("pre", { class: "exc-pre exc-mailbody", tabindex: "0" }, m.body || ""));
  const wait = m => h("article", { class: "exc-wait", "data-mail": m.id, attn: list(m.can).length ? `process:mail:${m.id}` : null },
    h("div", { class: "exc-pfh" }, h("b", null, fill(M.to, { name: name(m.partner) })), m.to ? h("span", { class: "small dim" }, m.to) : null,
      m.label ? h("span", { class: "exc-pill", "data-mailst": m.status }, m.label) : null),
    m.status === "waiting" && list(m.reasons).length ? h("p", { class: "small exc-line" }, h("span", { class: "gold" }, `${M.approve_why} `), m.reasons.map(r => r.words).join("; ")) : null,
    m.why ? h("p", { class: "small exc-line" }, m.why) : null, letter(m),
    m.note || m.status === "manual" ? h("p", { class: "small exc-line" + (m.status === "manual" ? "" : " dim") }, m.note || M.by_hand) : null,
    h("div", { class: "exc-btns" }, ops(m), h("button", { class: "btn sm ghost", type: "button", tip: M.copy, onclick: async () => {
      if (await copyText(`${m.subject || ""}\n\n${m.body || ""}`)) toast(M.copied, "success");
    } }, M.copy), list(m.can).includes("approve") && !byHand(m) ? h("span", { class: "small dim" }, M.exact) : null));
  const ask1 = a => h("article", { class: "exc-wait", "data-action": a.id, attn: list(a.can).length ? `process:action:${a.id}` : null },
    h("div", { class: "exc-pfh" }, h("b", null, name(a.partner)), h("span", null, a.what),
      h("span", { class: "gold" }, a.amount ? fill(M.request_cost, { amount: money(Math.abs(a.amount), a.currency) }) : M.request_free)),
    a.why ? h("p", { class: "small dim exc-line" }, a.why) : null,
    h("div", { class: "exc-btns" }, list(a.can).filter(op => M.request_ops[op]).map(op => button(M.request_ops[op],
      () => send(ctx, `action/${a.id}/${op}`, op === "approve" ? { sha: a.sha } : {}), op === "refuse" ? "ghost" : ""))));
  const old = m => fold(ctx, `mail:${m.id}`, [h("b", null, fill(m.direction === "in" ? M.in : M.out, { name: m.partner ? m.partner.name : m.sender || "—" })), ` · ${m.subject || "—"} `,
      h("span", { class: "exc-pill", "data-mailst": m.status }, m.label || M.status[m.status] || m.status), h("span", { class: "small dim" }, ` ${when(m.at)}`)],
    [letter(m), [m.note, m.why].filter(Boolean).map(t => h("p", { class: "small dim" }, t)), list(m.can).length ? h("div", { class: "exc-btns" }, ops(m)) : null], "exc-old");
  return section(ctx, "mail", null, D.plug && D.plug.words ? h("p", { class: "small dim exc-line" }, D.plug.words) : null,
    asks.length ? [h("h4", null, M.requests), cut(ctx, "asks", asks, ask1)] : null,
    mine.length ? [h("h4", null, M.waiting), cut(ctx, "waiting", mine, wait)] : null,
    robots.length ? [h("h4", null, M.robot), cut(ctx, "robots", robots, old)] : null,
    recent.length ? [h("h4", null, M.recent), cut(ctx, "recent", recent, old)] : null,
    strange.length ? fold(ctx, "unknown", M.unknown, strange.map(old)) : null);
}

function syncSec(ctx) {
  const { v, W } = ctx, Y = W.sync, D = v.sync || {}, src = list(D.sources), notes = list(v.notes);
  if (!v.process || (!src.length && !notes.length)) return section(ctx, "sync");
  const names = Object.fromEntries(src.map(x => [x.key, x.label]));
  const off = [...list(D.checks).map(x => ({ ...x, label: names[x.source] || "" })), ...src.filter(x => x.state === "changed" && x.what)];
  const href = x => safeUrl(x.link, { hash: true });
  return section(ctx, "sync", ctx.b.archived ? null : button([Y.check, Y.check_tip], () => send(ctx, "check")),
    src.length ? h("p", { class: "exc-line" }, D.in_sync ? Y.in_sync : Y.differs) : null,
    src.length ? h("ul", { class: "exc-chips" }, src.map(x => { const kids = [h("i", { "aria-hidden": "true" }), h("span", null, x.label), h("span", { class: "dim" }, x.unread ? Y.unread : Y.state[x.state] || x.state)];
      return h("li", { "data-sync": x.state }, href(x) ? h("a", { href: href(x) }, kids) : h("span", null, kids)); })) : null,
    off.length ? h("ul", { class: "exc-list exc-diff" }, off.map(x => h("li", null, x.label ? h("b", null, `${x.label}: `) : null, x.what, " ", h("span", { class: "dim" }, Y.who[x.who] || ""),
      href(x) ? [" ", h("a", { href: href(x) }, Y.open)] : null))) : null,
    notes.length ? fold(ctx, "notes", Y.notes, cut(ctx, "note-rows", notes, n => h("div", { class: "small" }, h("span", { class: "dim" }, `${when(n.at)} `), n.text))) : null);
}
