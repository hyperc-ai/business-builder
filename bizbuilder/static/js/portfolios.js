import { h, api, busy, toast, confirmAction, PAGE, stale, liveAgo, liveUntil, isNum, num, usd, safeUrl, md, modal, bus, lifecycle, meterBar, workBar } from "./core.js";
import * as core from "./core.js";
import { confidenceAttrs, confidenceLabel, confidenceTone } from "./confidence.js";
import { taskItem } from "./business.js";
import { estimateBlock, unplacedCard } from "./shadow.js";
import { sizeBlock } from "./sizing.js";
import { confirmed } from "./confirmed.js";
import { sheet } from "./sheet.js";

const linkQ = el => (core.linkQuestions ? core.linkQuestions(el) : el);
const predictionNote = (n, bid) => typeof core.predictionNotice === "function" ? core.predictionNotice(n, bid) : null;

const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
const GROUPS = [["needs_you", "Needs you"], ["live", "Live"], ["history", "History"]];
const BLOCK_OPS = ["monitoring", "manual", "report", "close", "size", "size_cart"];
const REPORT = [["", "—"], ["open", "Open"], ["closed", "Sold or closed"], ["cancelled", "Not filled"]];
const stChip = (state, text) => h("span", { class: `cy-st s-${state || "idle"}` }, text);
const money = v => isNum(v) ? usd(v) : "—";
let scrolledNav = -1;
const histOpen = new Map();
const placeOpen = new Map();
const exOpen = new Map();
const EX_OPEN_MAX = 8;
const HELD = {
  title: "Held by the portfolio review — Menu #{seq}",
  title_passed: "Reviewed before Execute — Menu #{seq}",
  title_lowered: "Being reviewed before Execute — Menu #{seq}",
  reviewing: "The portfolio review checks this portfolio before Execute: its verdict comes within minutes. Nothing is " +
    "proposed or bought before it — a critical one stays held.",
  reviewing_lowered: m => `The portfolio review checks this portfolio: its verdict comes within minutes. You switched the review ${m === "off" ? "off" : "to check"}, ` +
    "so its verdict releases it to Execute — a critical one too (nothing is held). Nothing is proposed or bought before it.",
  waiting: "The review runs as soon as its model may be asked (until the menu expires). Nothing is proposed or " +
    "bought before its verdict — or release it without the model's verdict.",
  waiting_chip: "waiting for the model",
  capital_unknown: "not known",
  critical: "The portfolio review found a critical problem — nothing will be bought",
  more: n => `…and ${n} more finding${n === 1 ? "" : "s"} in the review`,
  why: "Reviewed before Execute: ",
  fix: "The robot was asked to fix it in the business's own code and data; the corrected menu is fitted again and its " +
    "portfolio is reviewed before it is offered.",
  fix_waits: "The robot is asked to fix it as soon as it is free.",
  loop: "It is critical again after the robot's fix: the robot is not asked again by itself — answer " +
    "its question (let it try again, or pause), Rework the business, or release it yourself.",
  stalled: "The robot's fix ended without a corrected menu — it waits for you: answer its question (let the robot " +
    "try again — say what to change — or pause), or release it yourself.",
  asked: "The robot's fix stopped on a question to you: answer it (the robot goes on with your answer), or release " +
    "it yourself.",
  run_off: "RUN is off: the robot is asked to fix it once you switch RUN on.",
  run_off_member: "RUN is off and the business waits for you: the robot is asked to fix it once you switch RUN on " +
    "and resume it (answer its open question, or Resume) — or release it yourself.",
  member_waits: "The business waits for you: the robot's fix waits until you resume it (answer its open question, or " +
    "Resume) — or release it yourself.",
  verdict_chip: "verdict in",
  verdict_in: {
    critical: "The portfolio review found a critical problem — it is held as soon as the business can move on; " +
      "nothing will be bought",
    ok: "The portfolio review passed it: it moves on to Execute when the business can",
    concerns: "The portfolio review found concerns: it moves on to Execute when the business can",
    not_reviewed: "The app's checks only (the model did not judge it): it moves on to Execute when the business can",
    lowered: "The portfolio review found it critical after the review was lowered from gate: it is not held — it " +
      "moves on to Execute when the business can",
  },
  expires: ["Menu #{seq} expires ", " — after that there is nothing to release", " — after that it does not go to Execute"],
  read: "Read the review", read_tip: "Open the portfolio review's report",
  release: "Release anyway",
  release_tip: "Send this portfolio to Execute although the review found it critical — you place it yourself; no robot pays it",
  confirm: "Release a portfolio the review found critical? No robot will pay it — you place it yourself.",
  release_tip_waiting: "Send this portfolio to Execute without the review model's verdict (the app's own checks did not find it critical)",
  confirm_waiting: "Release a portfolio the review model has not judged yet? It goes to Execute on the app's own checks alone.",
};

function lazyDetails(attrs, summary, build) {
  const det = h("details", attrs, summary);
  let built = false;
  const fill = () => {
    if (built || !det.open) return;
    built = true;
    const body = build();
    if (body) det.appendChild(body);
  };
  det.addEventListener("toggle", fill);
  fill();
  return det;
}

const CSS_V = "3";
function stylesheet() {
  if (typeof document === "undefined") return;
  sheet("cycle", CSS_V);
  if (!document.querySelector('link[href$="css/placing.css"]'))
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/placing.css" }));
  if (!document.querySelector('link[href$="css/autopilot.css"]'))
    document.head.appendChild(h("link", { rel: "stylesheet", href: "static/css/autopilot.css" }));
}

function progressEl(p, el = null) {
  const known = isNum(p.frac), kind = known ? "share" : "open";
  if (!el) el = h("div", { class: "cy-prog" }, h("div", { class: "cy-prog-bar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }),
    h("ol", { class: "cy-prog-steps" }), h("div", { class: "cy-prog-sub tiny dim" }));
  const [box, steps, sub] = el.children;
  const bar = known ? meterBar({ label: p.label, frac: p.frac, right: p.right, live: true, cls: "lg" }) :
    h("div", { class: "mtr lg" }, h("div", { class: "mtr-top" }, h("span", { class: "mtr-l" }, p.label), p.right ? h("span", { class: "mtr-r" }, p.right) : null), workBar(null));
  const old = box.dataset.kind === kind ? box.firstElementChild : null;
  if (!old) box.replaceChildren(bar);
  else {
    old.querySelector(".mtr-top").replaceWith(bar.querySelector(".mtr-top"));
    if (known) old.querySelector(".mtr-bar > i").style.width = bar.querySelector(".mtr-bar > i").style.width;
  }
  box.dataset.kind = kind;
  box.setAttribute("aria-label", p.label);
  box.setAttribute("aria-valuetext", p.right || p.label);
  if (known) box.setAttribute("aria-valuenow", String(Math.round(p.frac * 100)));
  else box.removeAttribute("aria-valuenow");
  const sig = JSON.stringify(p.steps || []);
  if (steps.dataset.sig !== sig) {
    steps.dataset.sig = sig;
    steps.replaceChildren(...(p.steps || []).map(s => h("li", { class: `cy-prog-${s.state}`, "aria-current": s.state === "now" ? "step" : null },
      s.label, h("span", { class: "cy-prog-sr" }, ` (${s.state})`))));
  }
  const at = `${p.since || ""}|${p.since_label || ""}|${p.message || ""}`;
  if (sub.dataset.sig !== at || !p.since) {
    sub.dataset.sig = at;
    put(sub, p.since && p.since_label ? h("span", null, `${p.since_label} `, liveAgo(p.since, { fine: false })) : p.sub, p.message ? ` · ${p.message}` : null);
  }
  return el;
}

function syncUrl(bid, V) {
  const q = V && V.params ? V.params.toString() : "";
  const hash = `#/b/${bid}/portfolios${q ? "?" + q : ""}`;
  if (location.hash !== hash) window.history.replaceState(null, "", hash);
}

export async function renderPortfolios(box, b, V) {
  const nav = PAGE.nav;
  stylesheet();
  box.classList.add("cy", "cy-pfs");
  const params = (V && V.params) || new URLSearchParams();
  if (box._cartLife) box._cartLife.dispose();
  const life = box._cartLife = lifecycle(box);
  const cartProgress = (tid, p) => {
    const el = box.querySelector(`#pf-${Number(tid)}[data-ready]`);
    if (!el) return;
    const now = el.querySelector(":scope > .cy-prog");
    if (!p) { if (now) now.remove(); }
    else if (now) progressEl(p, now);
    else (el.querySelector(":scope > .cy-pnext") || el.querySelector(":scope > p")).after(progressEl(p));
  };
  let again = null;
  const onCart = e => {
    const ev = e.detail || {}, d = ev.data || {};
    if (ev.business_id !== b.id || !life.alive()) return;
    if (ev.text === "cart_progress") cartProgress(d.portfolio, d.progress);
    else if (ev.text === "runs" && !again && box.querySelector(".cy-prog")) again = setTimeout(async () => {
      again = null;
      if (!life.alive()) return;
      const fresh = await api(`businesses/${b.id}/portfolios`).catch(() => null);
      if (fresh && life.alive()) (fresh.portfolios || []).forEach(t => cartProgress(t.id, t.cart_progress));
    }, 600);
  };
  bus.addEventListener("state", onCart);
  life.on(() => bus.removeEventListener("state", onCart));
  let data = await api(`businesses/${b.id}/portfolios`);
  if (stale(nav)) return;
  let sel = Number(params.get("p")) || null;

  async function reload() {
    const d = await api(`businesses/${b.id}/portfolios`);
    if (stale(nav) || !box.isConnected) return;
    data = d;
    draw();
  }
  const pick = tid => { if (sel !== tid) params.delete("size"); sel = tid; params.set("p", String(tid)); syncUrl(b.id, V); box.querySelectorAll(".cy-pf").forEach(c => c.classList.toggle("sel", c.dataset.id === String(tid))); };

  async function run(t, a) {
    const body = a.body ? { ...a.body } : {};
    let checks = null;
    if (a.op === "commit" && (a.lines || []).length) {
      checks = a.lines.map(l => ({ l, cb: h("input", { type: "checkbox", checked: a.sized ? !!l.ticked : true, "aria-label": `Placed ${l.key}`, tip: "Ticked: you placed this line. Unticked: its item can go into the next cart" }),
        q: a.sized ? h("input", { type: "number", class: "cy-pq", min: "0", step: "any", max: isNum(l.max) ? String(l.max) : null, value: isNum(l.qty) ? String(l.qty) : "",
          "aria-label": `${a.qty_label} — ${l.key}`, tip: a.qty_tip, "data-draft": `commit:${t.id}:${l.key}` }) : null }));
      const all = on => () => checks.forEach(c => { c.cb.checked = on; if (on && c.q && isNum(c.l.max)) c.q.value = String(c.l.max); });
      a = { ...a, extra: h("div", { class: "cy-placed" }, h("div", { class: "row spread" }, h("b", { class: "small" }, "Which lines did you place?"),
        h("span", { class: "cy-checkall" }, h("button", { class: "btn sm ghost", type: "button", tip: a.all_tip || "Tick every line", onclick: all(true) }, "All"),
          h("button", { class: "btn sm ghost", type: "button", tip: "Untick every line", onclick: all(false) }, "None"))),
        h("div", { class: "cy-checks" }, checks.map(c => h("label", null, c.cb, h("span", { class: "k" }, c.l.key), h("span", { class: "grow" }, c.l.title || ""),
          c.q ? c.q : isNum(c.l.qty) ? h("span", { class: "muted small" }, `× ${num(c.l.qty)}`) : null)))) };
    }
    if (a.confirm || checks) {
      const ok = await confirmAction({ title: a.label, text: a.confirm || "", okText: a.label, okTip: a.tip, danger: !!a.danger,
        steer: a.op === "cancel_request", extra: a.extra || null });
      if (!ok) return;
      if (ok.steer) body.note = ok.steer;
    }
    if (checks && a.sized) {
      body.placed = checks.filter(c => c.cb.checked && c.q && c.q.value.trim() !== "" && Number(c.q.value) > 0)
        .map(c => ({ key: c.l.key, qty: Number(c.q.value) }));
    } else if (checks) {
      const keys = checks.filter(c => c.cb.checked).map(c => c.l.key);
      if (keys.length !== checks.length) body.placed_keys = keys;
    }
    const r = await api(`portfolios/${t.id}/${a.op}`, { body });
    toast(r && r.said ? r.said : r && r.label ? r.label : "Recorded", "success");
    await reload();
  }
  const button = (t, a, cls = "btn sm") => h("button", { class: cls + (a.danger ? " danger" : ""), tip: a.tip, onclick: busy(() => run(t, a)) }, a.label);

  function card(t) {
    const acts = t.actions || [], main = acts.filter(a => !BLOCK_OPS.includes(a.op)), op = k => acts.find(a => a.op === k);
    const cart = safeUrl(t.cart_url), checkout = safeUrl(t.checkout_url), ready = t.group === "needs_you" && ["proposed", "cart_ready"].includes(t.status);
    const holds = new Set(t.held_by || []), qs = t.questions || [];
    const heldQs = qs.filter(q => holds.has(q.id)), otherQs = qs.filter(q => !holds.has(q.id));
    const [name, word] = (() => { const i = t.label.indexOf(" · "); return i < 0 ? [t.label, ""] : [t.label.slice(0, i), t.label.slice(i + 3)]; })();
    const go = (core.cartHref && core.cartHref(t)) || checkout || cart;
    const payer = t.pay_myself || t.pay_robot;
    const notSync = !!(t.size && t.size.cart && !t.size.cart.in_sync);
    const bp = ready && !notSync && t.browser_pay && safeUrl(t.browser_pay.href, { hash: true }) ? t.browser_pay : null;
    return h("div", { class: `cy-pf s-${t.state}` + (t.id === sel ? " sel" : ""), "data-id": String(t.id), "data-ready": ready || null, id: `pf-${t.id}` },
      h("div", { class: "row spread" },
        h("div", { class: "grow" }, h("a", { class: "ttl", href: `#/b/${b.id}/portfolios?p=${t.id}`, tip: "A link to this portfolio", onclick: e => { e.preventDefault(); pick(t.id); } }, name),
          " ", stChip(t.state, word),
          t.confidence ? confidenceLabel(t.confidence.label, t.confidence.selected, "Model confidence for this portfolio’s fit") : null,
          t.title ? h("div", { class: "sub" }, t.title) : null),
        h("div", { class: "cy-pcost" }, t.cost ? [h("div", { class: "small" }, t.cost.label, " ", h("b", null, t.cost.text)),
          t.cost.sub ? h("div", { class: "tiny dim" }, t.cost.sub) : null, t.cost.warn ? h("div", { class: "tiny sz-warn" }, t.cost.warn) : null] : null,
          h("div", { class: "small dim" }, t.status_label))),
      predictionNote(t.prediction_notice, b.id),
      t.conflict ? h("div", { class: "banner warn cy-conflict" }, h("div", { class: "grow" }, h("b", null, t.conflict.label), h("div", { class: "small" }, t.conflict.text),
        (t.conflict.actions || []).length ? h("div", { class: "row", style: { marginTop: ".45rem" } }, t.conflict.actions.map(a => button(t, a))) : null)) : null,
      t.overlap ? h("div", { class: "banner warn cy-overlap" }, h("div", { class: "grow small" }, t.overlap)) : null,
      h("p", { class: "small dim", style: { margin: ".5rem 0 0" } }, t.text),
      t.next_step ? linkQ(h("div", { class: "cy-pnext" }, t.next_step)) : null,
      ready && t.cart_progress ? progressEl(t.cart_progress) : null,
      t.autopilot_line ? h("div", { class: "apo-line small", "data-k": t.autopilot_line.kind || "" }, h("span", null, t.autopilot_line.text),
        t.autopilot_line.button ? h("button", { class: "btn sm", tip: t.autopilot_line.button.tip, onclick: busy(async () => {
          const ap = await import("./autopilot.js");
          if (await ap.autopilotDialog(b.id)) await reload();
        }) }, t.autopilot_line.button.label) : null) : null,
      t.paid ? h("div", { class: "small cy-paid" }, t.paid.label,
        t.paid.shot && /^api\/screenshots\/\d+$/.test(t.paid.shot.url) ? [" · ", h("a", { href: t.paid.shot.url, target: "_blank", rel: "noopener noreferrer" }, t.paid.shot.label, " ↗")] : null) : null,
      heldQs.length ? h("div", { class: "cy-pqs" }, heldQs.map(q => taskItem(q, () => reload()))) : null,
      t.cart_choice ? h("div", { class: `banner ${t.cart_choice.level === "warn" ? "warn" : "info"} cy-conflict cy-choice` }, h("div", { class: "grow" },
        h("b", null, t.cart_choice.label), t.cart_choice.text ? h("div", { class: "small" }, t.cart_choice.text) : null)) : null,
      h("div", { class: "cy-pacts" },
        ready && (checkout || cart) && notSync ? h("a", { class: "btn sm ghost", href: go, target: "_blank", rel: "noopener noreferrer", tip: t.size.cart.link_tip }, t.size.cart.link_label) : null,
        bp ? h("a", { class: (t.robot_pays ? "btn sm ghost" : "btn sm primary") + " pl-pay", href: safeUrl(bp.href, { hash: true }), tip: bp.tip }, bp.label) : null,
        bp && (checkout || cart) ? h("a", { class: "btn sm ghost", href: go, target: "_blank", rel: "noopener noreferrer", tip: bp.ext_tip }, bp.ext_label) : null,
        ready && checkout && !notSync && !bp ? h("a", { class: t.robot_pays ? "btn sm ghost" : "btn sm primary", href: go, target: "_blank", rel: "noopener noreferrer", tip: t.checkout_tip || "Open the market's checkout in a new tab — pay there yourself, then come back and press “I placed this order”" }, t.robot_pays && t.checkout_label ? t.checkout_label : "Open checkout ↗") : null,
        ready && payer ? h("button", { class: "btn sm", tip: payer.tip, onclick: confirmed({ title: payer.label, text: payer.confirm || "", okText: payer.label, okTip: payer.tip, steer: false }, async () => {
          const r = await api(`portfolios/${t.id}/size_cart`, { body: payer.body || {} });
          toast(r && r.said ? r.said : "", "success");
          await reload();
        }) }, payer.label) : null,
        ready && cart && !checkout && !notSync && !bp ? h("a", { class: "btn sm primary", href: go, target: "_blank", rel: "noopener noreferrer", tip: "Open the cart on the market in a new tab" }, "Open cart ↗") : null,
        !ready && (checkout || cart) && t.group !== "history" ? h("a", { class: "btn sm ghost", href: checkout || cart, target: "_blank", rel: "noopener noreferrer", tip: "Open this order's page on the market in a new tab" }, "Market page ↗") : null,
        main.map(a => button(t, a, a.op === "commit" && a.primary !== false ? "btn sm primary" : "btn sm")),
        t.menu ? h("a", { class: "btn sm ghost", href: `#/b/${b.id}/menus?menu=${encodeURIComponent(t.menu.id)}`, tip: "Open the menu this portfolio came from" + (t.attempt ? ` (fit attempt ${t.attempt.label})` : "") },
          t.menu.label, t.attempt ? ` · attempt ${t.attempt.label}` : "", " →") : null),
      placeBlock(t),
      t.size ? sizeBlock(t, b, { reload, selected: sel === t.id, params, syncUrl: () => syncUrl(b.id, V) }) : null,
      linesBlock(t),
      t.estimate ? estimateBlock(t, { bid: b.id, reload }) : null,
      monitorBlock(t, op("monitoring"), op("manual"), otherQs),
      reportBlock(t, op("report"), op("close")),
      (t.positions || []).length ? positionsBlock(t) : null);
  }

  function heldCard(x) {
    const held = x.state === "held", seq = x.menu_seq ?? "?", waiting = !held && !!x.waiting;
    const verdictIn = !held && !waiting && x.verdict_in ? x.verdict_in : null;
    const tip = waiting ? HELD.release_tip_waiting : HELD.release_tip;
    const all = x.findings || [], crit = all.filter(f => f.severity === "critical");
    const more = (isNum(x.findings_total) ? x.findings_total : all.length) - crit.length;
    const n = isNum(x.lines) ? x.lines : 0;
    const read = x.review && x.report ? h("button", { class: "btn sm ghost", type: "button", tip: HELD.read_tip, onclick: busy(async () => {
      const r = await api(`portfolio-review/${x.review}`);
      modal(h("div", { class: "mdbody", html: md(r.report || `_${r.why || "No report yet."}_`) }), { wide: true });
    }) }, HELD.read) : null;
    const release = x.review && !(verdictIn && verdictIn !== "critical") ? h("button", { class: "btn sm danger", type: "button",
      disabled: x.can_release ? null : true,
      tip: x.can_release ? tip : (x.release_why || tip),
      onclick: confirmed({ title: HELD.release, text: waiting ? HELD.confirm_waiting : HELD.confirm, okText: HELD.release, okTip: tip, danger: true, steer: false }, async () => {
        try {
          const r = await api(`portfolio-review/${x.review}/release`, { body: { expect: held ? "held" : "waiting" } });
          toast(r && r.words ? r.words : HELD.release, "success");
        } catch (e) {
          if (!(e && e.status === 409)) throw e;
          toast(String(e.message || e), "error", 8000);
        }
        await reload();
      }) }, HELD.release) : null;
    const found = () => [
      x.summary ? h("div", { class: "small" }, x.summary) : null,
      crit.length ? h("ul", { class: "cy-changes small" }, crit.map(f => h("li", null, h("b", null, f.area || "—"),
        (f.checks || []).length ? [" · ", h("span", { class: "mono" }, f.checks.join(", "))] : null,
        f.evidence ? [" · ", f.evidence] : null, f.fix ? [" · ", h("i", null, "fix: "), f.fix] : null))) : null,
      more > 0 ? h("div", { class: "tiny muted" }, HELD.more(more)) : null];
    const next = x.loop ? HELD.loop : x.stalled || x.waits ? HELD.stalled : x.asked ? HELD.asked :
      x.run_off ? (x.member_waits ? HELD.run_off_member : HELD.run_off) : x.member_waits ? HELD.member_waits : x.fix_run ? HELD.fix : HELD.fix_waits;
    return h("div", { class: "cy-pf s-attention", "data-review": String(x.review ?? "") },
      h("div", { class: "row spread" },
        h("div", { class: "grow" }, h("span", { class: "ttl" }, (x.lowered_mode ? HELD.title_lowered :
          verdictIn && verdictIn !== "critical" ? HELD.title_passed : HELD.title).replace("{seq}", seq)), " ",
          stChip(held || verdictIn === "critical" ? "bad" : "working",
            held || verdictIn === "critical" ? "critical — held" : waiting ? HELD.waiting_chip : verdictIn ? HELD.verdict_chip : "reviewing"))),
      h("div", { class: "small muted", style: { marginTop: ".2rem" } },
        `${n} line${n === 1 ? "" : "s"} · capital ${isNum(x.capital) ? money(x.capital) : HELD.capital_unknown} · P34's forecast ${money(x.forecast)}`),
      x.due_words ? h("div", { class: "small dim" }, HELD.why, x.due_words) : null,
      held ? h("div", { class: "banner error cy-conflict" }, h("div", { class: "grow" }, h("b", null, HELD.critical), found())) :
        waiting ? h("div", { class: "banner warn cy-conflict" }, h("div", { class: "grow" },
          h("b", null, x.waiting), h("div", { class: "small" }, HELD.waiting))) :
        verdictIn ? h("div", { class: `banner ${verdictIn === "critical" ? "error" : "info"} cy-conflict` }, h("div", { class: "grow" },
          h("b", null, HELD.verdict_in[verdictIn] || HELD.verdict_in.not_reviewed), found())) :
        h("p", { class: "small dim", style: { margin: ".5rem 0 0" } }, x.lowered_mode ? HELD.reviewing_lowered(x.lowered_mode) : HELD.reviewing),
      held ? h("div", { class: "cy-pnext" }, next) : null,
      x.expires_at ? h("div", { class: "tiny muted", style: { marginTop: ".35rem" } }, HELD.expires[0].replace("{seq}", seq),
        liveUntil(x.expires_at, { prefix: "in ", done: "now", precision: "m" }),
        HELD.expires[verdictIn && verdictIn !== "critical" ? 2 : 1]) : null,
      h("div", { class: "cy-pacts" }, read, release,
        !x.can_release && x.release_why ? h("span", { class: "tiny muted", style: { alignSelf: "center" } }, x.release_why) : null));
  }

  function placeBlock(t) {
    const p = t.place;
    if (!p) return null;
    const ext = (l, cls) => {
      const u = safeUrl(l.url);
      return u ? h("a", { class: cls, href: u, target: "_blank", rel: "noopener noreferrer", tip: l.tip || null }, l.label) : h("span", { class: cls }, l.label);
    };
    const dot = () => h("span", { class: "pl-sep", "aria-hidden": "true" }, " · ");
    const links = (p.links || []).length ? h("div", { class: "pl-links" }, p.links.map(l => ext(l, "pl-link"))) : null;
    if (!(p.steps || []).length) return links ? h("div", { class: "cy-pblock pl-place pl-live" }, h("h4", null, p.title), links) : null;
    const key = `${b.id}:${t.id}`;
    const anyLink = (l, cls) => {
      const inApp = safeUrl(l.url, { hash: true });
      if (inApp && inApp.startsWith("#/")) return h("a", { class: cls, href: inApp, tip: l.tip || null }, l.label);
      return ext(l, cls + " pl-ext");
    };
    const cartBtn = (a, cls) => h("button", { class: cls, tip: a.tip, onclick: busy(async () => {
      const ok = await confirmAction({ title: a.label, text: a.confirm || "", okText: a.label, okTip: a.tip, steer: false });
      if (!ok) return;
      const r = await api(`portfolios/${t.id}/size_cart`, { body: a.body || { how: a.how } });
      toast(r && r.said ? r.said : a.label, "success");
      await reload();
    }) }, a.label);
    const acts = h("div", { class: "pl-acts" },
      p.build ? cartBtn(p.build, "btn sm primary") : null,
      p.browser ? cartBtn(p.browser, "btn sm") : null,
      (p.files || []).map(f => h("a", { class: "btn sm ghost", href: f.url, download: "", tip: f.tip }, f.label)),
      p.research ? h("button", { class: "btn sm ghost", tip: p.research.tip, onclick: busy(async () => {
        const f = await api(p.research.route);
        const m = await import("./menus.js");
        m.fileModal(f);
      }) }, p.research.label) : null);
    const det = h("details", { class: "cy-pblock pl-place", "data-tid": String(t.id), open: (placeOpen.has(key) ? placeOpen.get(key) : true) || null },
      h("summary", null, h("span", { class: "pl-title" }, p.title), p.kind_label ? h("span", { class: "pl-kind" }, p.kind_label) : null),
      h("div", { class: "pl-body" },
        p.deadline_label ? h("div", { class: "pl-deadline" }, p.deadline_label) : null,
        p.where ? h("div", { class: "pl-where" }, h("div", { class: "pl-lbl" }, p.where.label),
          h("ul", null, p.where.steps.map(w => h("li", null, h("b", null, w.party), w.what ? [" — ", w.what] : null, w.link ? [" ", ext(w.link, "pl-slink")] : null)))) : null,
        h("div", { class: "pl-stepbox" }, p.steps_label ? h("div", { class: "pl-lbl" }, p.steps_label) : null,
          h("ol", { class: "pl-steps" }, p.steps.map(st => h("li", { value: String(st.n) }, h("span", null, st.text), st.link ? [" ", ext(st.link, "pl-slink")] : null)))),
        p.login ? h("div", { class: "pl-login " + (p.login.ok ? "ok" : "warn") }, h("span", null, p.login.label),
          p.login.add && safeUrl(p.login.add.href, { hash: true }) ? [dot(), h("a", { href: safeUrl(p.login.add.href, { hash: true }), tip: p.login.add.tip }, p.login.add.label)] : null) : null,
        p.asked ? h("div", { class: "pl-asked" }, h("div", { class: "pl-lbl" }, p.asked.label),
          h("ul", null, p.asked.items.map(it => h("li", null, h("span", null, it.title), (it.links || []).map(l => [dot(), anyLink(l, "pl-slink")]))))) : null,
        links, acts));
    det.addEventListener("toggle", () => placeOpen.set(key, det.open));
    return det;
  }

  function confidenceMeter(c) {
    if (!c || !isNum(c.selected)) return null;
    const fmt = x => (x > 0 ? "+" : "") + x.toFixed(2).replace("-", "−");
    const pos = x => ({ left: ((x + 1) * 50) + "%" });
    const different = isNum(c.current) && c.current !== c.selected;
    const same = c.current === c.selected;
    const risk = different ? "Risk now " + fmt(c.current) : same ? "Same as Risk" : "Risk unavailable";
    const sweep = different && isNum(c.sweep_count) ?
      " · Sweep at " + fmt(c.current) + " → " + c.sweep_count + (c.sweep_count === 1 ? " pick" : " picks") : "";
    return h("div", { class: "cy-confidence small" },
      h("div", { class: "cy-cc-key" },
        h("b", confidenceAttrs(c.selected), h("i", { class: "cy-cc-fit", "aria-hidden": "true" }), c.origin + " " + fmt(c.selected)),
        h("span", confidenceAttrs(c.current), different ? h("i", { class: "cy-cc-risk", "aria-hidden": "true" }) : null, risk)),
      h("div", { class: "cy-cc-track", role: "meter", "aria-label": "Model confidence for this fit",
        "aria-valuemin": "-1", "aria-valuemax": "1", "aria-valuenow": String(c.selected),
        "aria-valuetext": fmt(c.selected) + " · " + risk },
        h("i", { class: "cy-cc-fit", "data-cc": confidenceTone(c.selected), style: pos(c.selected) }),
        different ? h("i", { class: "cy-cc-risk", "data-cc": confidenceTone(c.current), style: pos(c.current) }) : null),
      h("div", { class: "cy-cc-scale tiny" }, h("span", null, "−1 Less selective"), h("span", null, "0"), h("span", null, "More selective +1")),
      h("div", { class: "tiny" }, c.detail, sweep),
      c.review ? h("div", { class: "tiny gold" }, "Review required · automatic placement held") : null);
  }

  function linesBlock(t) {
    const steps = new Map(((t.confidence && t.confidence.steps) || []).map(x => [x.key, x]));

    const n = t.lines.length, W = t.lines_words || {};
    const col = t.lines.some(l => (l.size_qty !== null && l.size_qty !== undefined) || (l.placed_qty !== null && l.placed_qty !== undefined)) && W.size_col;
    const itemsOf = l => {
      const it = l.items;
      if (!it || !Array.isArray(it.list) || !it.list.length) return null;
      return h("details", { class: "pl-items" }, h("summary", { class: "small muted", tip: "Show or hide the items this order buys" }, it.words || ""),
        h("ul", { class: "cy-changes" }, it.list.map(x => {
          const u = safeUrl(x.url), name = x.title || x.venue_item_id;
          return h("li", null, u ? h("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, name, " ↗") : name,
            x.title ? [" ", h("span", { class: "mono muted" }, x.venue_item_id)] : null,
            isNum(x.units) && x.units !== 1 ? ` × ${num(x.units)}` : null, isNum(x.unit_cost) ? [" — ", money(x.unit_cost)] : null);
        }), it.more ? h("li", { class: "muted" }, it.more) : null),
        it.note ? h("div", { class: "small muted" }, it.note) : null);
    };
    const rows = () => t.lines.slice(0, 300).map(l => {
      const url = safeUrl(l.url), step = steps.get(String(l.key));
      return h("tr", { class: l.placed === false || l.size_qty === 0 ? "np" : "" },
        h("td", { class: "k" }, l.key),
        h("td", { class: "small" }, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", tip: "Open this item on the market in a new tab" }, l.title || "link", " ↗") : (l.title || ""), itemsOf(l),
          step ? h("div", { class: "tiny dim" }, step.update ? "Update " + step.update + " · " : "", step.status) : null),
        h("td", { class: "num" }, num(l.qty)), col ? h("td", { class: "small sz-qcol" }, l.qty_label || "") : null,
        h("td", { class: "num" }, money(l.unit_cost)), h("td", { class: "num" }, money(l.expected_profit)),
        h("td", { class: "small" }, l.placed === false ? h("span", { class: "badge s-grey", title: "You did not place this line" }, "not placed") : null,
          l.held_elsewhere ? [h("span", { class: "badge s-gold" }, "held"), " ", h("span", { class: "muted" }, l.held_label)] : null,
          l.held_net ? [h("span", { class: "badge s-gold", title: l.held_net }, "netted"), " ", h("span", { class: "muted" }, l.held_net)] : null));
    });
    return h("div", { class: "cy-pblock" },
      lazyDetails({ open: t.group === "needs_you" || t.id === sel || null },
        h("summary", { class: "small", tip: "Show or hide the lines of this portfolio" }, `Lines (${n})`, t.held_net ? h("span", { class: "muted" }, ` · ${t.held_net}`) : null),
        () => h("div", null, confidenceMeter(t.confidence),
          h("div", { class: "tablewrap", style: { maxHeight: "360px", marginTop: ".45rem" } }, h("table", { class: "t cy-lines" },
          h("thead", null, h("tr", null, h("th", null, "Key"), h("th", null, "Title"), h("th", { class: "num" }, "Qty"), col ? h("th", null, W.size_col) : null, h("th", { class: "num" }, "Unit cost"),
            h("th", { class: "num" }, "Expected profit"), h("th", null, ""))), h("tbody", null, rows()),
          W.total ? h("tfoot", null, h("tr", null, h("td", { colspan: col ? 7 : 6, class: "small" }, W.total))) : null)))),
      excludedBlock(t));
  }

  function excludedBlock(t) {
    const ex = t.excluded || [];
    if (!ex.length) return null;
    const key = `${b.id}:${t.id}`, head = t.excluded_label;
    const det = lazyDetails({ class: "cy-excl small", style: { marginTop: ".55rem" }, open: (exOpen.has(key) ? exOpen.get(key) : ex.length <= EX_OPEN_MAX) || null },
      h("summary", { tip: "Show or hide what was left out of this portfolio" }, h("b", null, t.excluded_label), ` (${ex.length})`),
      () => {
        const groups = new Map();
        for (const e of ex) { const g = groups.get(e.label); if (g) g.push(e.key); else groups.set(e.label, [e.key]); }
        const same = groups.get(head) || [];
        groups.delete(head);
        return h("div", { class: "cy-exbox", style: { maxHeight: "220px", overflowY: "auto", overflowWrap: "anywhere" } },
          same.length ? h("div", { class: "cy-exkeys mono" }, same.join(", ")) : null,
          groups.size ? h("ul", { class: "cy-changes" }, [...groups].map(([label, keys]) => keys.length === 1 ?
            h("li", null, h("span", { class: "mono" }, keys[0]), " — ", label) :
            h("li", null, label, ` (${keys.length}): `, h("span", { class: "mono" }, keys.join(", "))))) : null);
      });
    det.addEventListener("toggle", () => exOpen.set(key, det.open));
    return det;
  }

  function monitorBlock(t, save, manual, qs) {
    const m = t.monitor || {};
    const ta = save ? h("textarea", { rows: 2, "data-draft": `mon:${t.id}`, maxlength: 4000, tip: "How the robot can see these positions: a page, a report, an e-mail, a login in the vault",
      placeholder: "How can the robot see these positions? (a page, a report, an e-mail, a login in the vault)" }, m.instructions || "") : null;
    const out = m.last_output_excerpt ? h("details", null, h("summary", { class: "small muted", tip: "Show what the monitor printed at its last run" }, "last output"), h("pre", null, m.last_output_excerpt)) : null;
    return h("div", { class: "cy-pblock cy-mon" }, h("h4", null, "Monitoring"),
      h("div", { class: "lbl" }, m.label), m.text ? h("div", { class: "small dim" }, m.text) : null,
      qs.length ? h("div", { class: "cy-pqs" }, qs.map(q => taskItem(q, () => reload()))) : null,
      m.monitor_name ? h("div", { class: "small muted", style: { marginTop: ".25rem" } }, `Monitor ${m.monitor_name}`,
        m.last_at ? [" · last run ", liveAgo(m.last_at, { fine: false })] : null, isNum(m.last_exit) ? ` · exit ${m.last_exit}` : null) : null,
      out, ta,
      save || manual ? h("div", { class: "row", style: { marginTop: ".45rem" } },
        save ? h("button", { class: "btn sm", tip: save.tip, onclick: busy(async () => {
          const r = await api(`portfolios/${t.id}/monitoring`, { body: { instructions: ta.value.trim() } });
          ta._typed = false;
          toast(r && r.monitor ? r.monitor.label : "Saved", "success");
          await reload();
        }) }, save.label) : null,
        manual ? button(t, manual, "btn sm ghost") : null) : null);
  }

  function reportBlock(t, rep, close) {
    if (!rep) return null;
    const rows = (rep.lines || []).map(l => {
      const st = h("select", { "data-draft": `rep:${t.id}:${l.key}:st`, "aria-label": `What happened to ${l.key}`, tip: "What happened to this line at the market" },
        REPORT.map(([v, label]) => h("option", { value: v }, label)));
      const qty = h("input", { type: "number", step: "any", placeholder: isNum(l.qty) ? String(l.qty) : "", "data-draft": `rep:${t.id}:${l.key}:qty`, "aria-label": `Quantity of ${l.key}`, tip: rep.qty_tip || "How many were filled (empty: as proposed)" });
      const pnl = h("input", { type: "number", step: "any", placeholder: "—", "data-draft": `rep:${t.id}:${l.key}:pnl`, "aria-label": `Realized P&L of ${l.key}`, tip: "The realized profit or loss of this line, in the market's money (when you know it)" });
      return { l, st, qty, pnl, el: [h("span", { class: "k", title: l.title || l.key }, h("span", { class: "mono" }, l.key), l.title ? h("span", { class: "muted" }, ` ${l.title}`) : null), st, qty, pnl] };
    });
    const save = busy(async () => {
      const lines = rows.filter(r => r.st.value).map(r => ({ key: r.l.key, status: r.st.value,
        ...(r.qty.value.trim() !== "" ? { qty: Number(r.qty.value) } : {}), ...(r.pnl.value.trim() !== "" ? { realized_pnl: Number(r.pnl.value) } : {}) }));
      if (!lines.length) { toast("Pick what happened to at least one line", "error"); return; }
      await api(`portfolios/${t.id}/report`, { body: { lines } });
      rows.forEach(r => { for (const f of [r.st, r.qty, r.pnl]) f._typed = false; });
      toast(`Reported ${lines.length} line${lines.length === 1 ? "" : "s"}`, "success");
      await reload();
    });
    return h("div", { class: "cy-pblock" },
      h("details", { open: (t.monitor && t.monitor.mode === "manual") || null },
        h("summary", { class: "small", tip: rep.tip }, rep.label),
        h("div", { class: "cy-rep", style: { marginTop: ".5rem" } }, h("span", { class: "h l" }, "Line"), h("span", { class: "h" }, "Status"), h("span", { class: "h q" }, "Qty"),
          h("span", { class: "h p" }, "Realized P&L"), rows.map(r => r.el)),
        h("div", { class: "row", style: { marginTop: ".55rem" } },
          h("button", { class: "btn sm primary", tip: rep.tip, onclick: save }, "Save"),
          close ? button(t, close) : null)));
  }

  function positionsBlock(t) {
    return h("div", { class: "cy-pblock" }, h("h4", null, "Positions"),
      h("div", { class: "tablewrap", style: { maxHeight: "300px" } }, h("table", { class: "t" },
        h("thead", null, h("tr", null, ["Position", "Key", "Status", "Qty", "Cost basis", "P&L", "Source", "Seen"].map(x =>
          h("th", { class: ["Qty", "Cost basis", "P&L"].includes(x) ? "num" : "" }, x)))),
        h("tbody", null, t.positions.map(p => {
          const pnl = isNum(p.realized_pnl) ? p.realized_pnl : p.pnl_so_far;
          return h("tr", { title: p.hold_label || null },
            h("td", { class: "mono small" }, p.market_id || p.id), h("td", { class: "mono small" }, p.key || "—"),
            h("td", { class: "small" }, p.status_label, p.held ? h("span", { class: "badge s-gold", title: p.hold_label, style: { marginLeft: ".3rem" } }, "held") : null),
            h("td", { class: "num" }, num(p.qty)), h("td", { class: "num" }, money(p.cost_basis)),
            h("td", { class: "num " + (isNum(pnl) ? (pnl >= 0 ? "pos" : "neg") : "") }, money(pnl)),
            h("td", { class: "small" }, p.source), h("td", { class: "small muted" }, p.last_seen_label || ""));
        })))));
  }

  function draw() {
    const s = data.summary || {}, list = data.portfolios || [];
    const groups = GROUPS.map(([g, title]) => {
      const items = list.filter(t => t.group === g);
      if (!items.length) return null;
      if (g === "history") {
        const mine = items.some(t => t.id === sel);
        const open = (mine && scrolledNav !== nav) || (histOpen.has(b.id) ? histOpen.get(b.id) : mine);
        const det = h("details", { open: open || null },
          h("summary", { tip: "Placed portfolios that are done, and the ones never placed" }, `${title} (${items.length})`), items.map(card));
        det.addEventListener("toggle", () => histOpen.set(b.id, det.open));
        return h("div", { class: "cy-grp" }, det);
      }
      return h("div", { class: "cy-grp" }, h("h3", null, title, h("span", { class: "count" }, items.length)), items.map(card));
    });
    const held = (data.held || []).length ? h("div", { class: "cy-grp" }, data.held.map(heldCard)) : null;
    put(box,
      data.empty ? h("div", { class: "card cy-empty" }, h("h3", null, data.empty.label), h("p", { class: "dim" }, data.empty.text), budgetControl(data.budget)) :
        h("div", { class: "card cy-sumcard" }, h("div", { class: "cy-next" }, s.label), budgetControl(data.budget),
          h("div", { class: "cy-sum" }, stat("Ready to place", String(Math.max(0, (s.ready ?? 0) - (s.held ?? 0)))),
            s.held ? stat(s.held_label, String(s.held)) : null, stat("Live", String(s.live ?? 0)), stat("Done", String(s.closed ?? 0)),
            stat("Capital at work", money(s.capital_at_work)), stat("Expected profit", s.expected_text || money(s.expected)), stat("Realized", money(s.realized), s.realized ? (s.realized >= 0 ? "pos" : "neg") : ""),
            s.no_money ? stat(s.no_money_label, String(s.no_money)) : null)),
      held,
      !data.empty && data.unplaced ? unplacedCard(data.unplaced, { bid: b.id, reload }) : null,
      groups);
  }
  const stat = (l, v, cls = "") => h("div", { class: "stat" }, h("div", { class: "l" }, l), h("div", { class: "v " + cls }, v));

  function budgetControl(bv) {
    if (!bv) return null;
    const inp = h("input", { type: "number", min: "0", step: "any", class: "sz-budin", "data-draft": `budget:${b.id}`, placeholder: bv.placeholder,
      "aria-label": bv.label, tip: bv.text, value: isNum(bv.value) ? String(bv.value) : "" });
    const save = async v => {
      const r = await api(bv.url, { body: { budget: v } });
      inp._typed = false;
      toast(r && r.said ? r.said : "", "success");
      await reload();
    };
    return h("div", { class: "sz-budget" },
      h("label", { class: "small" }, h("b", null, bv.label), " ", inp),
      h("button", { class: "btn sm", tip: bv.save.tip, onclick: busy(() => {
        const raw = inp.value.trim(), bad = (inp.validity && inp.validity.badInput) || (raw !== "" && !Number.isFinite(Number(raw)));
        if (bad) { inp.setAttribute("aria-invalid", "true"); inp.focus(); toast(bv.invalid || "", "error"); return; }
        inp.removeAttribute("aria-invalid");
        return save(raw === "" ? null : Number(raw));
      }) }, bv.save.label),
      bv.clear ? h("button", { class: "btn sm ghost", tip: bv.clear.tip, onclick: busy(() => save(null)) }, bv.clear.label) : null,
      bv.suggest ? h("button", { class: "btn sm ghost", tip: bv.suggest.tip, onclick: () => { inp.value = String(bv.suggest.value); inp._typed = true; inp.focus(); } }, bv.suggest.button) : null,
      bv.suggest ? h("span", { class: "tiny dim" }, bv.suggest.text) : null,
      bv.set_label ? h("span", { class: "tiny muted" }, bv.set_label) : null,
      h("div", { class: "tiny dim sz-budtext" }, bv.text),
      bv.described ? h("div", { class: "tiny sz-warn" }, bv.described) : null);
  }

  draw();
  if (sel && scrolledNav !== nav) requestAnimationFrame(() => {
    const el = box.querySelector(`#pf-${sel}`);
    if (el && el.isConnected && !stale(nav)) { scrolledNav = nav; el.scrollIntoView({ block: "start" }); }
  });
}
