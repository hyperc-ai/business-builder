// Which P34 works out what is worth doing: its part of the first-run page (section), its card on Settings (card), and what it puts right on
// the app's own pages (RULES and PARTS, as in fixes.js). Null: nothing to show.
import { api, h, onLeave } from "../../static/js/core.js";
import { S, fact, loadState, press, put, restart, sayAfterReload, setState, whileHere } from "./shared.js";

const said = () => (S.state && S.state.engine) || {};
const here = () => said().in_force === "local";
/** A source checkout without the model's files works as the app did before there was a model: nothing to choose, nothing to say. */
const nothing = () => !said().local || (!here() && said().local.state === "missing");

/** The app says "computed by P34" of outcomes that the engine here learns as they stand. */
const COMPUTED = /([\d,.kM]+ outcomes?) on (?:an option|options) P34 computes from the sales tape/;
const LEARNED = "$1 on other sizes of deals you took";

export const RULES = [
  [/^Submit the current tables to P34 now \(charged to your wallet; never refused by the P34 fit allowance, but a full fit uses it( — a reuse of the kept context does not)?\)$/,
    "Submit the current tables to the engine on this computer now. It costs nothing. It counts as one of the day's fits, but is never refused for that.", here],
  [/^P34 (is|was) sent (?=all|the |only|your|\d)/, "The engine on this computer $1 given ", here],
  [/^Stop this fit at P34 — the grounding work done so far is still charged; asks to confirm$/, "Stop this fit. You are asked first.", here],
  [/^Grounding work done so far is still charged\.$/, "The work done so far is lost. For a fit at HyperC it is still charged.", here],
  [/^P34 fits, scrapers and data sources are always charged through your P34 key\. BYOK covers robot tokens only\.$/,
    "Fits run on this computer and cost nothing. HyperC's scrapers and data sources are charged to your account. A DeepSeek key pays for the robots' tokens only.", here],
  [/ is a failure on P34's side: it counts toward an escalation to the HyperC team \((\d+ of \d+) in a row\)/, " is a failure of the engine, not of your tables ($1 in a row)", here],
  [/ — but the escalation could not be delivered to the HyperC team: email support@hyperc\.com about it \(the count stays, so the next P34-side failure tries again\)\.$/,
    ". Open Settings to see whether the engine on this computer works.", here],
  [new RegExp(`^Not learned: ${COMPUTED.source}`), `Learned too, as they stand in your tables: ${LEARNED}`, here],
  [COMPUTED, `learned too: ${LEARNED}`, here],
  [/P34 computes this option from the sales tape/, "the engine on this computer uses only the outcome in your table", here],
  [/ — P34 answers from 10 menus, but its deeper analysis needs about \d+ (?:settled )?menus with outcomes: .*? only P34's simpler model answers\. /,
    ". The engine on this computer needs 12 or more past offers with a known outcome, and refuses with fewer. More make it better. ", here],
  // (true for either engine: this text does not say which one made the fit)
  [/^P34 chose it\. It waits for you to buy it\.$/, "It waits for you to buy it. Check it before you pay.", () => !!said().local],
];

export const PARTS = [
  ['svg[aria-label*="P34 computes from the sales tape"]', el => {
    if (here()) el.setAttribute("aria-label", el.getAttribute("aria-label").replace(COMPUTED, `learned too: ${LEARNED}`)); }],
  ['.mv-mini[title*="P34 computes from the sales tape"]', el => { if (here()) el.title = el.title.replace(COMPUTED, `learned too: ${LEARNED}`); }],
  // (the app shows the first letters of a key it has: the engine here has one that is nobody's)
  [".kv dd", el => { if (el.textContent === "local-… ✓") el.textContent = "none"; }],
  // which of HyperC's versions and models: the engine here has one
  ['select[aria-label="P34 API mode"]', el => { if (here()) el.closest(".grid").classList.add("hcbc-gone"); }],
  // fixes.js hides the number of fits a day without an account, where only the simple model scored. Here it counts
  [".field", el => { const l = el.querySelector(":scope > label"); if (here() && l && l.textContent === "Full P34 fits / business / day") el.classList.remove("hcbc-gone"); }],
];

const AT = "hcbc.at";                                // the member was at this card when the page was loaded again

const HERE = "It is free, and a fit sends no table to anyone. The model is new: it was tested on simulated markets, never on real trades, and its forecasts can "
  + "be wrong. The only outcomes it knows are those in your tables: it works out none that are missing. It knows no spending limit. Check what it proposes before you pay.";
const HYPERC = "Each check and each fit sends HyperC the business's description, its past offers with their outcomes, today's menu and the sales. "
  + "Each fit is charged to your account. HyperC also works out outcomes that your tables do not have.";

function option(value, title, words, off) {
  const e = said(), id = `hcbc-engine-${value}`;
  const pick = h("input", { type: "radio", name: "hcbc-engine", value, checked: e.in_force === value || null, disabled: off || null, "aria-describedby": id,
    onchange: press(async ev => {
      const box = ev && ev.target && ev.target.closest("fieldset");
      if (box) box.disabled = true;
      try { setState(await api("community/engine", { body: { choice: value } })); }
      catch (err) { draws.forEach(fn => fn(true)); throw err; }
      sayAfterReload(value === "local" ? "Saved. The next fit runs on this computer." : "Saved. The next fit runs at HyperC and is charged to your account.");
      try { sessionStorage.setItem(AT, "engine"); } catch { /* no storage */ }
      restart(location.hash);                       // (the app read what it can do when it started)
    }) });
  return h("div", { class: "hcbc-choice" }, h("label", { class: "row" }, pick, h("b", { style: { fontSize: ".95rem", color: "var(--ink)" } }, title)),
    h("div", { class: "small dim", id, style: { marginLeft: "1.6rem" } }, words));
}

const draws = new Set();

/** After a choice the page starts anew: back to the choice, as if nothing had moved. */
function back(inner) {
  try {
    if (sessionStorage.getItem(AT) !== "engine") return;
    sessionStorage.removeItem(AT);
  } catch { return; }
  requestAnimationFrame(() => {
    const el = inner.querySelector("input:checked");
    if (el) { el.scrollIntoView({ block: "center" }); el.focus({ preventScroll: true }); }
  });
}

function state() {
  const e = said(), l = e.local, n = l.waiting;
  const again = h("div", { class: "row" }, h("button", { class: "btn sm", tip: "Start the model again with the next fit",
    onclick: press(async () => setState(await api("community/engine/retry", { body: {} }))) }, "Try again"));
  if (l.state === "missing") return fact("bad", "The engine on this computer is not there", l.words);
  if (l.state === "failed") return fact("bad", "The engine on this computer does not work", l.words, again);
  if (l.state === "working") return fact("wait", "The engine on this computer is working", n > 0 ? `One fit runs, and ${n} ${n === 1 ? "waits" : "wait"}.` : "One fit runs. It can take a while.");
  return here() ? fact("good", "The engine on this computer is ready", "Fits run one at a time.") : null;
}

function box(title) {
  if (nothing()) return null;
  const inner = h("div", { "aria-live": "polite" });
  let sig = "", timer = 0;
  const draw = force => {
    const e = said();
    if (!e.local) return;
    clearTimeout(timer);
    if (e.local.state === "working") timer = setTimeout(() => { if (inner.isConnected) loadState(); }, 5000);
    const now = JSON.stringify(e);
    if (now === sig && force !== true) return;
    sig = now;
    put(inner, h("fieldset", { style: { border: "0", padding: "0", margin: "0", minWidth: "0" } }, h("legend", { class: "small dim" }, "The engine learns from your past offers and picks what to buy and how much."),
      option("local", `On this computer (${e.local.model})`, HERE, e.local.state === "missing"),
      option("hyperc", "At HyperC (P34)", (e.hyperc_available ? "" : "Sign in to HyperC to use it. ") + HYPERC, !e.hyperc_available)),
    state(), h("p", { class: "tiny muted" }, "A fit that already runs stays with the engine that has it."));
  };
  draw();
  draws.add(draw);
  whileHere(draw);
  onLeave(() => { clearTimeout(timer); draws.delete(draw); });
  back(inner);
  return h("section", { class: "card", "aria-label": "Engine" }, title, inner);
}

export const section = () => box(h("h2", null, "What to buy, and how much"));
export const card = () => box(h("h3", null, "What to buy, and how much"));
