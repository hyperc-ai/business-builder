import { api, h, md, toast, modal, confirmAction, credits, num, liveAgo, onBus, debounce, meterBar, pctText, llmCost, busy, onLeave, sw, applyTip, setText } from "./core.js";
import { openRun } from "./console.js";

export const isSenior = r => /^senior_/.test((r && r.runtime) || "");
export const runCost = (r, d = 3) => isSenior(r) ? credits(r.cost_usd || 0, d) : llmCost(r.cost_usd || 0, d);

const M = { mode: null, review: false, why: "", wait: null, sol: true, words: null, loading: null, timer: null };

function loadMode() {
  M.loading ||= api("senior/state").then(s => { M.mode = s.mode; M.review = !!s.review; M.why = s.review_why || ""; M.wait = s.review_wait_s ?? null; M.sol = !!s.sol; M.words = s.words || null; })
    .catch(() => { M.mode = "ask"; M.wait = null; })
    .finally(() => {
      M.loading = null;
      for (const el of document.querySelectorAll(".seniorbtn")) el.hidden = M.mode === "off";
      for (const el of document.querySelectorAll(".reviewbtn")) labelReview(el);
      for (const el of document.querySelectorAll(".rerunbtn")) labelRerun(el);
      clearTimeout(M.timer);
      if (M.wait !== null) M.timer = setTimeout(loadMode, Math.max(1000, M.wait * 1000 + 1500));
    });
  return M.loading;
}
onBus("state", ev => { if (ev.text === "senior") loadMode(); });

export function seniorButton(b, { cls = "btn sm" } = {}) {
  if (M.mode === null) loadMode();
  return h("button", { class: `${cls} seniorbtn`, hidden: M.mode === "off" || null, onclick: busy(() => callSenior(b)),
    tip: "Call in a bigger model (the senior robot) to find and fix what the robot is stuck on — you see the model, its price and the cap before anything starts" },
    "Call in the senior robot");
}

function labelReview(el) {
  const w = M.words;
  el.hidden = !M.review || !w;
  el.disabled = !!M.why;
  if (w) { setText(el, w.review_button); el.removeAttribute("title"); applyTip(el, M.why || w.review_button_tip); }
}

export function reviewButton(b, { cls = "btn sm" } = {}) {
  if (M.mode === null) loadMode();
  const el = h("button", { class: `${cls} reviewbtn`, onclick: busy(() => callReview(b)) });
  labelReview(el);
  return el;
}

function labelRerun(el) {
  el.hidden = !M.review;
  el.disabled = !!M.why;
  el.removeAttribute("title");
  applyTip(el, M.why || el._tip);
}

export function rerunButton(b, v, { cls = "btn sm", before = null } = {}) {
  if (!v || !v.rerun) return null;
  if (M.mode === null) loadMode();
  const el = h("button", { class: `${cls} rerunbtn`, onclick: busy(() => { if (before) before(); return callReview(b); }) }, v.rerun.label);
  el._tip = v.rerun.tip;
  labelRerun(el);
  return el;
}

export function seniorBar(b) {
  return h("div", { class: "seniorbar" },
    h("span", { class: "srbadge", "aria-hidden": "true" }, "✦"),
    h("div", { class: "grow small dim" }, h("b", { class: "srname" }, "Stuck? "),
      "A bigger model can look for the root cause, fix it and hand the stage back to this robot — charged in credits, with a cap (",
      h("a", { href: "#/settings?s=agents", tip: "Open Settings → Agents → Senior robot: when it is called in, the model, the caps" }, "settings"), ")."),
    reviewButton(b), seniorButton(b));
}

const PRICE_NAMES = { in: "input", cached_in: "cached input", cache_read: "cache reads", cache_write: "cache writes", cache_write_1h: "1-hour cache writes", out: "output" };
const PRICE_ORDER = ["in", "cache_read", "cached_in", "cache_write", "cache_write_1h", "out"];

const pr = v => Number(v).toLocaleString("en-US", { maximumFractionDigits: 3 });

function priceLine(prices) {
  return PRICE_ORDER.filter(k => prices && k in prices).map(k => `${PRICE_NAMES[k]} ${pr(prices[k])}`).join(" · ");
}

function todayMeter(t, cls = "", label = "Senior fixes today") {
  const f = t.cap > 0 ? t.spent / t.cap : 0;
  return meterBar({ label, right: t.cap > 0 ? pctText(f) : "", frac: f, cls,
    state: f >= 1 ? "crit" : f >= .9 ? "low" : f >= .75 ? "warn" : "ok", sub: `${num(t.spent, 2)} of ${num(t.cap, 0)} credits` });
}

function quoteBox(q, w = {}) {
  if (!q.charged) return h("dl", { class: "kv srquote" }, h("dt", null, "Runs on"), h("dd", null, h("b", null, q.agent), " — your own account"),
    h("dt", null, "Cost"), h("dd", null, "no HyperC credits (your own plan or key pays)"));
  return h("div", { class: "srquote" },
    h("dl", { class: "kv" },
      h("dt", null, "Model"), h("dd", null, h("b", null, q.label), h("span", { class: "muted" }, ` · ${q.model} · runs in ${q.agent} through HyperC`)),
      h("dt", null, "Price"), h("dd", null, priceLine(q.prices), h("div", { class: "tiny muted" }, "credits per 1M tokens" +
        (q.long_context ? ` (a call above ${num(q.long_context.above, 0)} input tokens: ${priceLine(q.long_context)})` : ""))),
      h("dt", null, w.this_label || "This fix"), h("dd", null, "stops at ", h("b", null, credits(q.cap)), q.cap < q.cap_setting ? " — what is left of today's senior limit" : "")),
    todayMeter(q.today, "srmeter", w.today_label));
}

function refusal(q, title = "The senior robot cannot start") {
  const close = modal(h("div", null, h("h2", null, title),
    h("p", null, q.why),
    q.label ? h("p", { class: "small muted" }, `Chosen model: ${q.label}${q.charged ? " (charged in credits)" : ""}.`) : null,
    h("div", { class: "mfoot" },
      h("a", { class: "btn", href: "#/settings?s=agents", tip: "Open Settings → Agents → Senior robot: when it is called in, the model and the caps", onclick: () => close() }, "Open Agents"),
      h("button", { class: "btn primary", tip: "Close this message", onclick: () => close() }, "Close"))));
}

export async function callSenior(b, { steer = "", review = "" } = {}) {
  let q;
  try { q = await api(`senior/quote?business_id=${encodeURIComponent(b.id)}`); }
  catch (e) { toast(e.message, "error"); return; }
  if (!q.ok) return refusal(q);
  const text = `**${q.label}** looks for the root cause of what the robot is stuck on in “${q.stage}”, fixes it and writes what it ` +
    "found and changed to `research/SENIOR_FIX.md`. Then your regular robot continues in a fresh conversation that reads it first." +
    (q.running ? `\n\nThe running step (“${q.running}”) stops first.` : "") +
    (q.charged ? "\n\nCharged to your P34 wallet in credits and stopped at its cap. A fix you start yourself is not held back by the robots' daily limits."
      : `\n\nIt runs on your own ${q.agent} account — HyperC charges nothing for it.`);
  const ok = await confirmAction({ title: "Call in the senior robot?", text, extra: quoteBox(q),
    okText: q.charged ? `Call it in — up to ${credits(q.cap)}` : "Call it in",
    okTip: q.charged ? `Start the senior fix now; it stops at ${credits(q.cap)}, charged to your P34 wallet` : `Start the senior fix now on your own ${q.agent} — no HyperC credits` });
  if (!ok) return;
  try {
    const r = await api(`businesses/${b.id}/action`, { body: { action: "senior_fix", steer: [steer, ok.steer].filter(Boolean).join("\n\n"), ...(review ? { review } : {}) } });
    if (r.ok === false) { toast(r.detail || "The senior robot could not start", "error"); return; }
    toast(`Senior robot called in (${q.label}) — watch it in the thinking console.`, "success");
    if (r.run_id) openRun(r.run_id);
  } catch (e) { toast(e.message, "error"); }
}

export async function callReview(b) {
  let q;
  try { q = await api(`senior/quote?business_id=${encodeURIComponent(b.id)}&kind=review`); }
  catch (e) { toast(e.message, "error"); return; }
  const w = q.words || {};
  if (!q.ok) return refusal(q, w.refused_title);
  let hand = true;
  const ok = await confirmAction({ title: w.title, text: w.text, okText: w.ok_text, okTip: w.ok_tip,
    extra: h("div", null, quoteBox(q, w), h("div", { class: "srhand" }, sw(w.hand, true, v => { hand = v; }, w.hand_tip))) });
  if (!ok) return;
  try {
    const r = await api("senior/reviews", { body: { business_id: b.id, steer: ok.steer, hand_to_robot: hand } });
    toast(w.started, "success");
    if (r.run_id) openRun(r.run_id);
  } catch (e) { toast(e.message, "error"); }
}

export function reviewsCard(b) {
  const el = h("div", { class: "card srreviews" });
  const load = async () => {
    let d;
    try { d = await api(`senior/reviews?business_id=${encodeURIComponent(b.id)}&limit=12`); }
    catch (e) { el.replaceChildren(h("p", { class: "small neg" }, String(e.message || e))); return; }
    const w = d.words || {};
    if (!d.reviews.length && !d.offered) { el.hidden = true; return; }
    el.hidden = false;
    el.replaceChildren(h("h3", null, w.reviews_title),
      h("p", { class: "small dim" }, w.reviews_about),
      d.reviews.length ? reviewRows(d.reviews, w, b) : h("p", { class: "small muted" }, w.reviews_empty));
  };
  load();
  return el;
}

function reviewRows(rows, w, b = null) {
  return h("div", { class: "srrecent" }, rows.map(r => h("button", { class: "srrow" + (r.unseen ? " unseen" : ""), type: "button",
    onclick: () => openReview(r.id, b), tip: `${w.open_tip || ""}${r.why ? " — " + r.why : ""}` },
    h("span", { class: `agchip ${r.state}` }, r.status_label),
    h("span", { class: "grow srwhat" }, r.business_name && !b ? h("b", null, r.business_name, " · ") : null,
      `${r.label} · ${r.trigger_label}`, r.verdict_label && r.status === "done" ? h("span", { class: "muted" }, ` — ${r.verdict_label}`) : null),
    r.cost_label ? h("span", { class: "small" }, r.cost_label) : null,
    h("span", { class: "tiny muted" }, liveAgo(r.created_at, { fine: false })))));
}

export async function openReview(id, b = null) {
  let d;
  try { d = await api(`senior/reviews/${encodeURIComponent(id)}`); }
  catch (e) { toast(e.message, "error"); return; }
  const v = d.review, w = d.words || {};
  if (v.unseen) api(`senior/reviews/${encodeURIComponent(id)}/seen`, { body: {} }).catch(() => {  });
  const biz = b || { id: v.business_id };
  const handed = h("p", { class: "small" }, v.handed ? v.handed.label : "");
  const close = modal(h("div", null,
    h("h2", null, v.label),
    h("p", { class: "small dim" }, h("span", { class: `agchip ${v.state}` }, v.status_label), ` ${v.trigger_label}`,
      v.cost_label ? ` · ${v.cost_label}` : "", v.verdict_label && v.status === "done" ? ` · ${v.verdict_label}` : ""),
    v.handed && v.handed.summary ? h("p", { class: "small dim" }, v.handed.summary) : null, handed,
    v.rerun ? h("p", { class: "small srnow" }, h("b", null, v.headline), v.text) : null,
    d.report ? h("div", { class: "md srreport", html: md(d.report) }) : v.rerun ? null : h("p", { class: "muted" }, v.text),
    h("div", { class: "mfoot" },
      v.run_id ? h("button", { class: "btn ghost", tip: w.console_tip, onclick: () => { close(); openRun(v.run_id); } }, w.console) : null,
      rerunButton(biz, v, { cls: "btn", before: () => close() }),
      v.can_hand ? h("button", { class: "btn", tip: w.hand_tip, onclick: busy(async () => {
        const r = await api(`senior/reviews/${encodeURIComponent(id)}/hand`, { body: {} });
        toast(r.detail, "success");
        if (r.review && r.review.handed) handed.textContent = r.review.handed.label;
        if (r.run_id) { close(); openRun(r.run_id); }
      }) }, w.hand) : null,
      v.can_hand ? h("button", { class: "btn", tip: w.fix_tip, onclick: () => { close(); callSenior(biz, { steer: d.fix_steer, review: id }); } }, w.fix) : null,
      h("button", { class: "btn primary", tip: w.close_tip, onclick: () => close() }, w.close))), { wide: true });
}

export function reviewLink(b) {
  const v = b.senior_review;
  if (!v || v.active) return null;
  return [h("button", { class: "btn sm", tip: v.open_tip, onclick: () => openReview(v.id, b) }, v.open_label), rerunButton(b, v)];
}

export function reviewBanner(b) {
  const v = b.senior_review;
  if (!v) return null;
  return h("div", { class: `banner ${v.active || v.rerun ? "info" : v.status === "done" ? "success" : "warn"}` },
    h("div", { class: "grow" }, h("b", null, v.headline), v.text), reviewLink(b));
}

export function solSetting() {
  const el = h("div", { class: "srsol" });
  api("senior/state").then(s => {
    const w = (s.words || {}).sol_switch || {};
    const box = sw(w.label, !!s.sol, async v => {
      try { await api("senior/settings", { body: { senior_sol: v } }); toast(v ? w.saved_on : w.saved_off, "success"); }
      catch (e) { box.querySelector("input").checked = !v; toast(e.message, "error"); }
    }, w.tip);
    el.replaceChildren(box);
  }).catch(e => el.replaceChildren(h("p", { class: "small neg" }, String(e.message || e))));
  return el;
}

const MODES = [["off", "Off"], ["ask", "Ask me"], ["auto", "Automatic"]];
const MODE_HINT = {
  off: "Never: the robot's questions do not offer it and the buttons are hidden.",
  ask: "Its question to you offers “Call in the senior robot (up to the cap)”.",
  auto: "It is called in by itself — once per stage per day, within the caps and the robots' daily limits; if it fails too, you are asked.",
};
const OUTCOME = { done: "ok", running: "run", queued: "run", "stopped at its cap": "bad", blocked: "bad", failed: "bad", stopped: "off", interrupted: "off" };

export function seniorCard() {
  const el = h("div", { class: "card agsenior" }, h("p", { class: "small muted" }, "Loading the senior robot…"));
  const load = async force => {
    try { draw(el, await api("senior" + (force ? "?force=true" : ""))); }
    catch (e) { el.replaceChildren(h("h3", null, "Senior robot"), h("p", { class: "small neg" }, String(e.message || e))); }
  };
  el._load = load;
  load(false);
  const refresh = debounce(() => { if (el.isConnected && !el._dirty) load(false); }, 700);
  onLeave(onBus("state", ev => { if (["senior", "agents", "usage"].includes(ev.text)) refresh(); }));
  return el;
}

function chip(state, text, tip) { return h("span", { class: `agchip ${state}`, tip }, text); }

function modelOptions(d) {
  const s = d.settings;
  const hub = d.models.map(m => h("option", { value: m.id, selected: s.senior_model === m.id || null, disabled: !m.available || null },
    `${m.label} — ${pr(m.prices.in)} in / ${pr(m.prices.out)} out per 1M · ${m.agent}` + (m.note ? ` (${m.note})` : m.available ? (m.runnable ? "" : " (needs Claude Code)") : " (not offered now)")));
  const own = d.own_agents.map(a => h("option", { value: a.id, selected: s.senior_model === a.id || null, disabled: !a.ready || null },
    `Your own ${a.name} — no HyperC credits` + (a.ready ? "" : " (not ready)")));
  const auto = h("option", { value: "", selected: !s.senior_model || null }, d.auto_label || "HyperC's recommended model");
  if (s.senior_model && !d.models.some(m => m.id === s.senior_model) && !d.own_agents.some(a => a.id === s.senior_model))
    hub.push(h("option", { value: s.senior_model, selected: true }, `${s.senior_model} (not offered now)`));
  return [auto, hub.length ? h("optgroup", { label: "HyperC's big models (charged in credits)" }, hub) : null,
    own.length ? h("optgroup", { label: "Your own agent (no HyperC credits)" }, own) : null];
}

function choiceHint(d, value) {
  if (value.startsWith("own:")) {
    const a = d.own_agents.find(x => x.id === value);
    return a ? `${a.name} on your own account: nothing is charged by HyperC, the caps below do not apply.${a.ready ? "" : " Not ready: " + a.reason}` : "";
  }
  const m = value ? d.models.find(x => x.id === value) : d.models.find(x => x.id === (d.plan || {}).model);
  if (!m) return d.models_error || "";
  return `${m.label}: ${priceLine(m.prices)} credits per 1M tokens. Runs in ${m.agent}` +
    (m.provider === "anthropic" ? " (installed from the Claude Code card above — your own Claude sign-in is not used)" : "") + "." +
    (m.available && !m.runnable ? ` ${m.why}` : "");
}

function draw(el, d) {
  const s = d.settings, p = d.plan || {};
  el._dirty = false;
  el._drawn = true;
  const dirty = () => { el._dirty = true; save.disabled = false; };
  const modeHint = h("div", { class: "hint" }, MODE_HINT[s.senior_mode] || "");
  const modeSel = h("select", { "aria-label": "When the senior robot is called in", onchange: () => { dirty(); modeHint.textContent = MODE_HINT[modeSel.value]; },
    tip: "When the robot is stuck — it failed repeatedly, did not finish a stage after 6 runs, or says it cannot continue: Off never calls the senior robot in; Ask me offers it in the robot's question; Automatic calls it in by itself (once per stage per day, within the caps) and asks you if it fails too" },
  MODES.map(([v, t]) => h("option", { value: v, selected: s.senior_mode === v || null }, t)));
  const hint = h("div", { class: "hint" });
  const modelSel = h("select", { "aria-label": "Senior robot model", onchange: () => { dirty(); hint.textContent = choiceHint(d, modelSel.value); },
    tip: "The big model a senior fix runs on, with HyperC's price per 1M tokens in credits — or your own agent (then HyperC charges nothing)" }, modelOptions(d));
  hint.textContent = choiceHint(d, modelSel.value);
  const amount = (v, lo, hi, step, label, tip) => h("input", { type: "number", value: v, min: lo, max: hi, step, "aria-label": label, oninput: dirty, tip });
  const capIn = amount(s.senior_cap_credits, d.limits.cap[0], d.limits.cap[1], 0.5, "Cap per fix in credits",
    "The most one senior fix may spend: it stops when its next step would pass this");
  const dayIn = amount(s.senior_daily_cap_credits, d.limits.daily[0], d.limits.daily[1], 1, "Daily senior limit in credits",
    "The most all senior fixes together may spend in 24 hours; none starts once it is used up");
  const words = d.words || {}, solw = words.sol_switch || {};
  let solOn = (d.sol || {}).on !== false;
  const solSw = sw(solw.label, solOn, v => { solOn = v; dirty(); }, solw.tip);
  const save = h("button", { class: "btn sm primary", disabled: true, tip: "Save the senior robot settings — used from the next fix", onclick: async () => {
    save.disabled = true;
    try {
      const d2 = await api("senior/settings", { body: { senior_mode: modeSel.value, senior_model: modelSel.value,
        senior_cap_credits: Number(capIn.value), senior_daily_cap_credits: Number(dayIn.value), senior_sol: solOn } });
      draw(el, d2); toast("Senior robot settings saved", "success");
    } catch (e) { save.disabled = false; toast(e.message, "error"); }
  } }, "Save");
  const own = String(s.senior_model || "").startsWith("own:");
  const status = d.mode === "off" ? chip("off", "Switched off", "Senior fixes are switched off: the robot's questions do not offer one")
    : p.ok ? chip("ok", `Ready · ${p.label}`, p.charged ? `Senior fixes run on ${p.label} through HyperC, charged in credits` : "Senior fixes run on your own agent")
      : chip("bad", "Not available", p.why);
  const why = !p.ok && d.mode !== "off" ? h("div", { class: "srwhy small" }, p.why,
    d.key === "free" ? h("span", null, " ", h("a", { href: d.register_url, target: "_blank", rel: "noopener", tip: "Register for full P34 in a new tab: your key gets a wallet" }, "Register ↗")) : null) : null;
  el.replaceChildren(...[
    h("div", { class: "aghead" }, h("div", { class: "agicon senior", "aria-hidden": "true" }, "✦"),
      h("div", { class: "grow" }, h("h3", null, "Senior robot — a bigger model when the robot is stuck"),
        h("div", { class: "tiny muted" }, "Who pays: ", h("b", { class: "dim" }, own ? "your own agent's account — no HyperC credits" : "P34 credits — HyperC's big models (charged), with a cap per fix and per day"))),
      h("div", { class: "agchips" }, status)),
    h("p", { class: "small dim agabout" }, "When a business's robot is stuck — it failed repeatedly, did not finish a stage after 6 runs, or says it cannot " +
      "continue — a bigger model (Claude in Claude Code, or an OpenAI model in Codex, run by HyperC) can be called in. It looks for the root cause, " +
      "fixes it and writes what was wrong, what it changed and what to do next to ", h("code", null, "research/SENIOR_FIX.md"),
      "; then the business's own robot continues in a fresh conversation that reads it first."),
    why,
    h("div", { class: "srgrid" },
      h("div", { class: "field" }, h("label", null, "When the robot is stuck"), modeSel, modeHint),
      h("div", { class: "field wide" }, h("label", null, "Model"), modelSel, hint),
      h("div", { class: "field" }, h("label", null, "Cap per fix"), h("div", { class: "srnum" }, capIn, h("span", { class: "small muted" }, "credits"))),
      h("div", { class: "field" }, h("label", null, "Daily limit"), h("div", { class: "srnum" }, dayIn, h("span", { class: "small muted" }, "credits")))),
    h("div", { class: "srsol" }, solSw, (d.sol || {}).on && (d.sol || {}).why ? h("div", { class: "hint" }, d.sol.why) : null),
    h("div", { class: "srfoot" }, todayMeter(d.today, "srmeter"),
      h("p", { class: "tiny muted" }, "Senior fixes have their own daily limit: they do not use the robots' daily limits, and a fix you start yourself is not held " +
        "back by them (an automatic one is). Each answer of the model is priced from HyperC's member prices as it arrives; the fix stops when its next " +
        "step would pass its cap. Not available on a free key or in local testing — unless you choose your own agent."), save),
    recent(d.recent),
    d.reviews && d.reviews.length ? h("div", null, h("h4", null, words.agents_recent), reviewRows(d.reviews, words)) : null].filter(Boolean));
}

function recent(rows) {
  if (!rows || !rows.length) return null;
  return h("div", { class: "srrecent" }, h("h4", null, "Recent senior fixes"),
    rows.map(r => h("button", { class: "srrow", type: "button", onclick: () => openRun(r.run_id),
      tip: `Open this senior fix's thinking in the console${r.summary ? " — " + r.summary : ""}` },
      h("span", { class: `agchip ${OUTCOME[r.outcome] || "off"}` }, r.outcome),
      h("span", { class: "grow srwhat" }, h("b", null, r.business_name || "—"), ` · ${r.label || r.title}${r.auto ? " · automatic" : ""}`),
      h("span", { class: "small" }, !r.charged ? "own account" : r.cap ? `${num(r.cost, 2)} of ${pr(r.cap)} credits` : credits(r.cost, 2)),
      h("span", { class: "tiny muted" }, liveAgo(r.at, { fine: false })))));
}
