import { api, h, md, toast, modal, liveAgo, onBus, debounce, onLeave, confirmAction } from "./core.js";
import { confirmed } from "./confirmed.js";

const MODE_WORDS = {
  off: "Off",
  check: "Check only — nothing held",
  gate: "Hold the first portfolio and after any significant change; then a check once a week, later once a month",
};
const MODE_CHIP = { off: ["off", "Off"], check: ["ok", "Check only"], gate: ["ok", "Gate"] };
const VERDICT = { ok: "ok", concerns: "run", critical: "bad" };
const ACTION = {
  reviewing: "before Execute — its verdict is not acted on yet",
  released: "released to Execute",
  released_unreviewed: "released to Execute (the app's checks alone)",
  held: "HELD — nothing is bought",
  released_by_member: "released by you against a critical review",
  released_by_member_waiting: "released by you before the review model judged it",
  superseded: "its menu moved on while it was held",
  expired: "its menu expired while it was held",
  superseded_unheld: "its menu moved on before its verdict acted",
  expired_unheld: "its menu expired before its verdict acted",
};
const LOWERED_ACTION = { check: "released: you switched the review to check", off: "released: you switched the review off" };
const LATE = "the review model found it critical after the review had ended — no robot pays it";
const CADENCE_CHIP = { first: ["run", "first"], again: ["bad", "again"], weekly: ["ok", "weekly"], monthly: ["ok", "monthly"] };
const RELEASE = {
  label: "Release anyway",
  tip: "Send this portfolio to Execute although the review found it critical — you place it yourself; no robot pays it",
  confirm: "Release a portfolio the review found critical? No robot will pay it — you place it yourself.",
  tip_waiting: "Send this portfolio to Execute without the review model's verdict (the app's own checks did not find it critical)",
  confirm_waiting: "Release a portfolio the review model has not judged yet? It goes to Execute on the app's own checks alone.",
};
const NEXT = {
  loop: "Critical again after the robot's fix: it waits for your answer.",
  stalled: "The robot's fix ended without a corrected menu: it waits for your answer (let it try again) — or release it.",
  asked: "The robot's fix stopped on a question to you: answer it — or release it.",
  run_off: "RUN is off: the robot is asked to fix it once RUN is on.",
  run_off_member: "RUN is off and the business waits for you: the robot's fix is asked once RUN is on and you resume it — or release it.",
  member_waits: "The business waits for you: the robot's fix waits until you resume it — or release it.",
};
const VERDICT_IN = { critical: "critical — held (the hold acts once the business can move on)",
  ok: "passed: it moves on to Execute when the business can",
  concerns: "concerns: it moves on to Execute when the business can",
  not_reviewed: "the app's checks only (the model did not judge it): it moves on to Execute when the business can",
  lowered: "critical after the review was lowered from gate — not held: it moves on to Execute when the business can" };
const holding = x => x.state === "held" || x.verdict_in === "critical";
const holdsNow = list => (list || []).filter(holding).length;
const LOWERED_HOLD = " A portfolio the gate held, or found critical, before the review was lowered stays held (below) until the robot's fix or your Release anyway.";
const LOWERED_RUNNING = m => `being reviewed — you switched the review ${m === "off" ? "off" : "to check"}: its verdict releases it to Execute, a critical one too`;

export function portfolioReviewCard() {
  const el = h("div", { class: "card agsenior agpreview" }, h("p", { class: "small muted" }, "Loading the portfolio review…"));
  const load = async () => {
    try { draw(el, await api("portfolio-review"), load); }
    catch (e) { el.replaceChildren(h("h3", null, "Portfolio review"), h("p", { class: "small neg" }, String(e.message || e))); }
  };
  load();
  const refresh = debounce(() => { if (el.isConnected && !el._dirty) load(); }, 700);
  onLeave(onBus("state", ev => {
    if (ev.text === "portfolio_review" || ((ev.text === "business" || ev.text === "businesses") && el.querySelector("[data-release-waits]"))) refresh();
  }));
  return el;
}

function draw(el, d, load) {
  const s = d.settings, words = (d.words && d.words.modes) || {};
  const gate = s.portfolio_review === "gate";
  el._dirty = false;
  const dirty = () => { el._dirty = true; save.disabled = false; };
  const modes = (Array.isArray(d.modes) && d.modes.length ? d.modes : Object.keys(MODE_WORDS)).map(v => [v, words[v] || MODE_WORDS[v] || v]);
  const modeSel = h("select", { "aria-label": "Portfolio review", onchange: dirty,
    tip: "Gate: a portfolio due a review (the business's first, after a significant change, then weekly, later monthly) is reviewed before Execute — a critical one is held. " +
      "Check only: every portfolio is reviewed after it goes to Execute — nothing is held. Off: no review" },
  modes.map(([v, t]) => h("option", { value: v, selected: s.portfolio_review === v || null }, t)));
  const effortSel = h("select", { "aria-label": "Thinking effort", onchange: dirty,
    tip: "How hard the review model thinks; a level the model does not offer runs at its nearest (xhigh runs as max on DeepSeek V4.1 Flash)" },
  d.efforts.map(v => h("option", { value: v, selected: s.portfolio_review_effort === v || null }, v)));
  const dayIn = h("input", { type: "number", value: s.portfolio_review_daily_credits, min: d.daily_range[0], max: d.daily_range[1], step: 0.5,
    "aria-label": "Daily review credits per business", oninput: dirty,
    tip: "Check mode: the most the reviews of one business may spend in 24 hours; past it the app's own checks run without the model. A gate review always asks the model" });
  const save = h("button", { class: "btn sm primary", disabled: true, onclick: async () => {
    const body = {};
    if (modeSel.value !== s.portfolio_review) body.portfolio_review = modeSel.value;
    if (effortSel.value !== s.portfolio_review_effort) body.portfolio_review_effort = effortSel.value;
    if (Number(dayIn.value) !== Number(s.portfolio_review_daily_credits)) body.portfolio_review_daily_credits = Number(dayIn.value);
    if (gate && body.portfolio_review && body.portfolio_review !== "gate") {
      const ok = await confirmAction({ title: "Stop holding critical portfolios?", danger: true, steer: false, okText: "Lower the review",
        okTip: "Save the lower mode: no portfolio is held before Execute any more",
        text: "From now on a critical portfolio is no longer held before Execute" +
          (body.portfolio_review === "off" ? " — and no portfolio is reviewed." : ": each one is reviewed beside Execute and nothing is held.") +
          " A portfolio the gate holds now stays held until the robot's fix or your Release anyway." });
      if (!ok) return;
      body.lower_gate = true;
    }
    save.disabled = true;
    try {
      draw(el, await api("portfolio-review/settings", { body }), load);
      toast("Portfolio review settings saved", "success");
    } catch (e) { save.disabled = false; toast(e.message, "error"); }
  } }, "Save");
  const t = d.today || {}, held = d.held || [];
  const [chipCls, chipText] = MODE_CHIP[s.portfolio_review] || ["off", s.portfolio_review || "Off"];
  const nHeld = holdsNow(held);
  const heldChip = h("span", { class: "agchip bad", style: nHeld ? null : { display: "none" }, tip: "Portfolios the gate holds now, or holds once the business can move on (never one still reviewed before Execute)" }, `${nHeld} held`);
  el.replaceChildren(...[
    h("div", { class: "aghead" }, h("div", { class: "agicon senior", "aria-hidden": "true" }, "✓"),
      h("div", { class: "grow" }, h("h3", null, gate ? "Portfolio review — a check before Execute" : "Portfolio review — a check of every P34 portfolio"),
        h("div", { class: "tiny muted" }, gate ? "Who pays: the robot allowance (a DeepSeek call per review — a gate review always asks the model)" :
          "Who pays: the robot allowance (a DeepSeek call per portfolio), within its daily credits per business")),
      h("div", { class: "agchips" }, h("span", { class: "agchip " + chipCls }, chipText), heldChip)),
    h("p", { class: "small dim agabout" }, "The app checks each portfolio's forecast against the most its lines can earn at the business's own asking " +
      "price, and the labels and sales P34 learned from; then a DeepSeek model reads those numbers and judges. ",
    gate ? ["In gate mode a business's first portfolio, the next after a review that did not pass and the next after any significant change " +
      "(the labels, what P34 is sent or reads, the P34 model, a looser confidence, the instrument, the costs, the competition rule, a business " +
      "change, a Rework) are reviewed before they are offered; after a pass, a check once a week for four weeks, later once a month. A critical " +
      "one is held: nothing is bought, the robot is asked to fix it, and you may still release it (Release anyway — you place it; no robot pays it). " +
      "Each review is written to ", h("code", null, "research/reviews/"), "."] :
      s.portfolio_review === "off" ? (nHeld ? "The review is off: no new portfolio is reviewed or held." + LOWERED_HOLD : "The review is off: no portfolio is reviewed.") :
        [nHeld ? "In check mode nothing new is held: each review is written to " : "In check mode nothing is held: each review is written to ",
          h("code", null, "research/reviews/"), " and listed here with what a gate would have done.", nHeld ? LOWERED_HOLD : null]),
    heldRows(held, el, load, heldChip),
    h("div", { class: "srgrid" },
      h("div", { class: "field" }, h("label", null, "Review"), modeSel),
      h("div", { class: "field" }, h("label", null, "Thinking"), effortSel),
      h("div", { class: "field" }, h("label", null, "Daily credits"), h("div", { class: "srnum" }, dayIn, h("span", { class: "small muted" }, "per business")))),
    h("div", { class: "srfoot" }, h("p", { class: "tiny muted" },
      `Last 24 hours: ${t.reviews || 0} review${t.reviews === 1 ? "" : "s"}, ${(t.cost || 0).toFixed(3)} credits, ` +
      (gate ? `${t.held || 0} held by the gate.` : `${t.would_hold || 0} the gate would have held` +
        (t.held ? `, ${t.held} held by the gate.` : "."))), save),
    gate ? cadenceRows(d.cadence) : null,
    rows(d.reviews)].filter(k => k !== null && k !== undefined && k !== false));
}

function heldRows(list, el, load, chip) {
  if (!list || !list.length) return null;
  const box = h("div", { class: "srrecent" }, h("h4", null, "Held or reviewed before Execute"));
  const gone = row => {
    row.remove();
    const left = box.querySelectorAll(":scope > .banner").length, n = box.querySelectorAll(":scope > .banner[data-held]").length;
    if (chip) { chip.textContent = `${n} held`; chip.style.display = n ? "" : "none"; }
    if (!left) box.remove();
  };
  const again = async () => {
    const d = await api("portfolio-review");
    const fresh = heldRows(d.held, el, load, chip), n = holdsNow(d.held);
    if (chip) { chip.textContent = `${n} held`; chip.style.display = n ? "" : "none"; }
    if (fresh) box.replaceWith(fresh); else box.remove();
  };
  for (const x of list) {
    const held = x.state === "held", may = (held || x.waiting) && x.review;
    const btn = may ? h("button", { class: "btn sm danger", type: "button", disabled: x.can_release ? null : true,
      "data-release-waits": x.can_release ? null : "1",
      tip: x.can_release ? (x.waiting ? RELEASE.tip_waiting : RELEASE.tip) : (x.release_why || RELEASE.tip),
      onclick: confirmed({ title: RELEASE.label, text: x.waiting ? RELEASE.confirm_waiting : RELEASE.confirm, okText: RELEASE.label,
        okTip: x.waiting ? RELEASE.tip_waiting : RELEASE.tip, danger: true, steer: false }, async () => {
        const said = await release(x.review, held ? "held" : "waiting");
        if (!el._dirty) return load();
        if (said === "kept") return again();
        btn._done = true;
        gone(row);
      }) }, RELEASE.label) : null;
    const next = held ? (x.loop ? NEXT.loop : x.stalled || x.waits ? NEXT.stalled : x.asked ? NEXT.asked :
      x.run_off ? (x.member_waits ? NEXT.run_off_member : NEXT.run_off) : x.member_waits ? NEXT.member_waits : null) : null;
    const row = h("div", { class: "banner " + (held || x.verdict_in === "critical" ? "error" : x.waiting ? "warn" : "info"), style: { margin: ".3rem 0" },
      "data-held": holding(x) ? "1" : null },
      h("div", { class: "grow small" },
        h("b", null, x.business_name || x.business_id), ` · Menu #${x.menu_seq ?? "?"} · `,
        held ? h("b", null, "critical — held") : x.waiting ? h("b", null, x.waiting) :
          x.verdict_in ? h("b", null, VERDICT_IN[x.verdict_in] || x.verdict_in) :
            x.lowered_mode ? LOWERED_RUNNING(x.lowered_mode) : "being reviewed before Execute",
        x.summary ? [" — ", x.summary] : null,
        next ? h("div", { class: "tiny" }, next) : null,
        h("div", { class: "row", style: { marginTop: ".35rem" } },
          x.review ? h("button", { class: "btn sm ghost", type: "button", tip: "Open this review's report", onclick: () => open(x.review) }, "Read the review") : null,
          h("a", { class: "btn sm ghost", href: `#/b/${encodeURIComponent(x.business_id)}/portfolios`, tip: "Open the business's Portfolios tab" }, "Portfolios →"),
          btn,
          (may || x.verdict_in) && !x.can_release && x.release_why ? h("span", { class: "tiny muted" }, x.release_why) : null)));
    box.appendChild(row);
  }
  return box;
}

async function release(rid, expect) {
  try {
    const r = await api(`portfolio-review/${rid}/release`, { body: { expect } });
    toast(r && r.words ? r.words : "Released", "success");
    return "done";
  } catch (e) {
    if (!(e && e.status === 409)) throw e;
    toast(String(e.message || e), "error", 8000);
    return e.body && e.body.holds ? "kept" : "gone";
  }
}

function cadenceRows(list) {
  if (!list || !list.length) return null;
  return h("div", { class: "srrecent" }, h("h4", null, "Review cadence"),
    list.map(c => {
      const [cls, word] = CADENCE_CHIP[c.state] || ["off", c.state || "—"];
      return h("a", { class: "srrow", href: `#/b/${encodeURIComponent(c.business_id)}/portfolios`, style: { textDecoration: "none" },
        tip: "Open the business's Portfolios tab" },
        h("span", { class: `agchip ${cls}` }, word),
        h("span", { class: "grow srwhat", title: c.words || null }, h("b", null, c.business_name || c.business_id), c.words ? ` · ${c.words}` : ""),
        c.last_review_at ? h("span", { class: "tiny muted" }, liveAgo(c.last_review_at, { fine: false })) : null);
    }));
}

function rows(list) {
  if (!list || !list.length) return null;
  return h("div", { class: "srrecent" }, h("h4", null, "Recent portfolio reviews"),
    list.map(r => {
      const late = r.late_verdict === "critical" && r.verdict !== "critical";
      const act = r.action === "released_by_member" && r.verdict !== "critical" && !late ? "released_by_member_waiting" :
        (r.action === "superseded" || r.action === "expired") && !r.held_at ? `${r.action}_unheld` : r.action;
      return h("button", { class: "srrow", type: "button", onclick: () => open(r.id),
        tip: r.late_verdict ? `Open the review model's report (its ${r.late_verdict} answer came after the review had ended)` :
          r.why && !r.model_verdict ? `Not reviewed by the model: ${r.why}` : "Open this review's report" },
        h("span", { class: `agchip ${r.status === "running" ? "run" : late ? "bad" : VERDICT[r.verdict] || "off"}` },
          r.status === "running" ? "running" : late ? "critical" : r.verdict || r.status),
        h("span", { class: "grow srwhat" }, h("b", null, r.business_name || "—"), ` · Menu #${r.menu_seq ?? "?"}` +
          ` · floor ${r.floor || "—"} · model ${r.model_verdict || (late ? "critical, late" : "not reviewed")}` +
          (r.mode === "gate" ? (r.lowered && r.verdict === "critical" ? ` · ${LOWERED_ACTION[r.lowered] || LOWERED_ACTION.check}` :
            ACTION[act] ? ` · ${ACTION[act]}` : "") + (late ? ` · ${LATE}` : "")
            : r.would === "held" ? " · the gate would have held it" : "")),
        h("span", { class: "small" }, r.cost ? `${Number(r.cost).toFixed(3)} credits` : "—"),
        h("span", { class: "tiny muted" }, liveAgo(r.started_at, { fine: false })));
    }));
}

async function open(id) {
  try {
    const r = await api(`portfolio-review/${id}`);
    modal(h("div", { class: "mdbody", html: md(r.report || `_${r.why || "No report yet."}_`) }), { wide: true });
  } catch (e) { toast(e.message, "error"); }
}
