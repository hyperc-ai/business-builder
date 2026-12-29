import { h, liveAgo, liveUntil } from "./core.js";
import * as core from "./core.js";
import { confidenceAttrs } from "./confidence.js";

const SECTIONS = ["needs", "running", "stale", "today", "tomorrow", "week", "later"];

function dayNo(ts) {
  const d = new Date(ts * 1000);
  return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86400000;
}

export function bucket(at, now = Date.now() / 1000) {
  const d = dayNo(at) - dayNo(now);
  return d <= 0 ? "today" : d === 1 ? "tomorrow" : d <= 6 ? "week" : "later";
}

const pad = n => String(n).padStart(2, "0");
const WEEKDAY = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function dayTime(ts, now = Date.now() / 1000) {
  const d = new Date(ts * 1000), hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`, off = dayNo(ts) - dayNo(now);
  if (off === 0) return hm;
  if (Math.abs(off) <= 6) return `${WEEKDAY[d.getDay()]} ${hm}`;
  return `${WEEKDAY[d.getDay()]} ${d.getDate()} ${MONTH[d.getMonth()]} ${hm}`;
}

function whenLine(e, W) {
  const t = W.time || {};
  if (e.section === "running") return [liveAgo(e.at, { prefix: (e.state === "queued" ? t.queued : t.started) || "", fine: false })];
  if (e.section === "stale") return [liveAgo(e.at, { prefix: t.was || "", fine: false }), " · ", dayTime(e.at)];
  return [liveUntil(e.at, { prefix: t.in || "", done: t.now || "", precision: "m" }), " · ", dayTime(e.at)];
}

const MARK = {
  robot: '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><rect x="3" y="5" width="10" height="8" rx="2.2" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M8 2.2V5M6 9h.01M10 9h.01" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
  member: '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" stroke-width="1.4" stroke-dasharray="2.2 1.8"/><path d="M8 5.2V8l1.9 1.3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>',
};

export function planEntry(e, W, { showBiz = false } = {}) {
  const src = e.source || null, member = e.kind === "member";
  const where = !src ? null : showBiz ? src.label : src.ref_label || "";
  const cls = ["wk-item", member ? "k-member" : "k-robot", e.section === "running" ? "running" : "",
    e.state === "queued" ? "queued" : "", e.section === "stale" ? "stale" : "", e.origin === "app" ? "o-app" : "o-robot"];
  const meta = [
    where ? (member && src.href ? h("a", { class: "wk-src", href: src.href, title: src.tip || null }, where)
      : h("span", { class: "wk-src" }, where)) : null,
    h("span", { class: "wk-when" }, whenLine(e, W)),
    e.duration_label ? h("span", { class: "wk-dur" }, e.duration_label) : null,
    e.section !== "planned" ? h("span", { class: "wk-state" }, e.state_label) : null,
    e.repeats_label ? h("span", { class: "wk-rep" }, "↻ ", e.repeats_label) : null,
  ].filter(Boolean);
  return h("div", { class: cls.filter(Boolean).join(" "), role: "listitem", "data-key": e.key,
    title: [e.title, e.why, e.number_label].filter(Boolean).join("\n") },
    h("span", { class: "wk-mark", html: MARK[member ? "member" : "robot"] }),
    h("div", { class: "wk-body" },
      h("div", { class: "wk-top" }, h("span", { class: "wk-title" }, e.title),
        e.number_label ? h("span", { class: "wk-num" }, e.number_label) : null),
      h("div", { class: "wk-meta" }, meta.flatMap((m, i) => i ? [h("span", { class: "wk-sep", "aria-hidden": "true" }, "·"), m] : [m])),
      member && e.why ? h("div", { class: "wk-why" }, e.why) : null),
    h("span", { class: "wk-badge" }, e.badge || ""));
}

export function firstMarketCard(fm) {
  return h("div", { class: "task firstmarket", role: "listitem" },
    h("div", { class: "fm-in" },
      h("div", { class: "grow" }, h("div", { class: "fm-title" }, fm.title), h("p", { class: "small dim" }, fm.text)),
      h("a", { class: "btn primary", href: fm.href, tip: fm.tip }, fm.button)));
}

export function portfolioCard(p, { showBiz = false } = {}) {
  const src = p.source || {};
  const meta = [
    showBiz && src.label ? h("a", { class: "tsrc pf-src", href: src.href || p.href, title: src.tip || null }, src.label) : null,
    p.status_label ? h("span", { class: "pf-st" }, p.status_label) : null,
    p.confidence ? h("span", confidenceAttrs(p.confidence_value, "pf-st"), p.confidence) : null,
    p.until ? h("span", { class: "pf-until", title: p.until_tip || null },
      liveUntil(p.until, { prefix: (p.until_label || "") + " ", done: p.until_done || "", precision: "m" }), " · ", dayTime(p.until)) : null,
  ].filter(Boolean);
  return h("div", { class: "task pfcard pf", role: "listitem", "data-pf": String(p.id), "data-bid": p.business_id || null,
    attn: p.key || `pf:${p.id}`, title: p.tip || null },
    h("div", { class: "pf-in" },
      h("span", { class: "pf-dot", "aria-hidden": "true" }),
      h("div", { class: "grow pf-body" },
        h("div", { class: "pf-top" }, h("span", { class: "pf-title" }, p.title),
          p.badge ? h("span", { class: "pf-badge" }, p.badge) : null),
        meta.length ? h("div", { class: "pf-meta" }, meta.flatMap((m, i) => i ? [h("span", { class: "wk-sep", "aria-hidden": "true" }, "·"), m] : [m])) : null,
        p.why ? h("div", { class: "pf-why" }, p.why) : null,
        p.text ? h("div", { class: "pf-text" }, p.text) : null,
        typeof core.predictionNotice === "function" ? core.predictionNotice(p.prediction_notice, p.business_id, { compact: true }) : null),
      h("a", { class: "btn primary pfgo", href: p.href, tip: p.tip || null }, p.button || "Place it", " →")));
}

export function legend(W) {
  return h("div", { class: "tl-legend", role: "note" }, (W.legend || []).map(x =>
    h("span", { class: `tl-key k-${x.kind}`, title: x.tip || null }, h("i", { "aria-hidden": "true" }), x.label)));
}

export function drawTimeline(box, { cards = [], agent = [], told = 0, plan = null, words = {}, showBiz = false, after = [], failed = false, loading = false }) {
  const W = (plan && plan.words) || words || {};
  const needs = cards.length ? cards : plan && plan.first_market ? [firstMarketCard(plan.first_market)] : [];
  const out = { needs: section("needs", [...needs, ...(needs.length ? [] : [h("div", { class: "tl-empty" }, W.empty_needs || "")]), ...after],
    W, cards.length - told) };
  if (agent.length) out.agent = section("agent", agent, W);
  box.replaceChildren(out.needs, ...(out.agent ? [out.agent] : []), ...planParts({ plan, W, showBiz, failed, loading }, out));
  return out;
}

export function drawPlan(box, { plan = null, words = {}, showBiz = false, failed = false }) {
  const needs = box.querySelector(":scope > .tl-sec.s-needs");
  if (!needs) return;
  const none = plan && plan.first_market ? needs.querySelector(".tl-empty") : null;
  if (none) none.replaceWith(firstMarketCard(plan.first_market));
  const last = box.querySelector(":scope > .tl-sec.s-agent") || needs;
  while (last.nextSibling) last.nextSibling.remove();
  last.after(...planParts({ plan, W: (plan && plan.words) || words || {}, showBiz, failed }));
}

function section(name, kids, W, count = kids.length) {
  return h("section", { class: `tl-sec s-${name}`, "data-sec": name },
    h("h3", { class: "tl-head", title: (W.section_tips || {})[name] || null }, (W.sections || {})[name] || name,
      count ? h("span", { class: "tl-n" }, count) : null),
    h("div", { class: "tl-items", role: "list" }, kids));
}

function planParts({ plan, W, showBiz, failed = false, loading = false }, out = {}) {
  const by = Object.fromEntries(SECTIONS.map(s => [s, []]));
  const now = Date.now() / 1000, parts = [];
  for (const e of (plan && plan.items) || []) by[e.section === "planned" ? bucket(e.at, now) : e.section].push(planEntry(e, W, { showBiz }));
  for (const name of SECTIONS.slice(1)) if (by[name].length) parts.push(out[name] = section(name, by[name], W));
  const said = failed ? W.plan_failed : loading ? W.plan_loading
    : plan && !parts.length && !plan.first_market ? W.empty_plan : null;
  if (said != null) parts.push(h("p", { class: "small muted tl-none", role: loading ? "status" : null }, said));
  return parts;
}

export function urgentFirst(rows) {
  const units = [], at = new Map();
  for (const t of rows) {
    const reg = t.group && t.group.reg;
    if (reg && at.has(reg)) { at.get(reg).push(t); continue; }
    const unit = [t];
    if (reg) at.set(reg, unit);
    units.push(unit);
  }
  for (const u of at.values()) u.sort((a, b) => a.group.n - b.group.n);
  const urgent = u => u.some(t => t.blocking) ? 1 : 0;
  return units.sort((a, b) => urgent(b) - urgent(a)).flat();
}

export const onlySays = t => t.wait === "agent" && !withAgent(t);

export const withAgent = t => t.wait === "agent" && !!t.registration && t.registration.tone !== "you";
