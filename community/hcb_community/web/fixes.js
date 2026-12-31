// What the app's own pages say or offer that is not true on a member's own computer, put right from outside. The app is
// written for a hosted workspace as well; its words come from one place for both. Three kinds of repair:
//   - words: whole sentences the app wrote, found by their exact text. A sentence the app changed is left as it is, and
//     a member's or a robot's own text never matches (RULES are sentences, not words);
//   - what this edition leaves out (state.hidden): community.css hides it by a class on <html> (shared.js mark);
//   - our own lines: the cards on Settings, what is missing on the first pages. What own models cost is costs.js, the
//     pages of one business are business.js.
import { api, h, applyTip, setText } from "../../static/js/core.js";
import { S, browserFact, fact, isolationFact, left_out, noKey, noModel, needsSecond, onState, out, ownOnly } from "./shared.js";
import { card as connectionCard } from "./connection.js";
import * as costs from "./costs.js";
import * as business from "./business.js";
import * as engines from "./engine.js";
import * as plans from "./plans.js";
import * as share from "./share.js";
import * as unrestricted from "./unrestricted.js";
import * as installed from "./window.js";

/** Robots here can read what the member's account can. */
const unlocked = () => !!(S.state && S.state.isolation) && S.state.isolation.mode !== "jail";
const READABLE = "The app does not give it to robots, but on this computer they can read what your user account can read.";

const NO_MODEL = "sign in to HyperC, or add a model of your own on the Models page";

/** [the app's words, ours, only when]. The first rule that matches a piece of text is used. */
const RULES = [
  ...engines.RULES, ...plans.RULES, ...unrestricted.RULES, ...share.RULES, ...installed.RULES,
  [/\b(first payment ties) this workspace's agent to\b/, "$1 this app's agent to"],
  [/The robots never see it\./, READABLE, unlocked],
  [/(vault); robots never see it\./, `$1. ${READABLE}`, unlocked],
  [/A folder is created for this business on your workspace\b/, "A folder is created for this business on this computer"],
  [/Press “[^”]{1,40}” on one: it opens here, ready to add \(paused\)\./, () => (out() ? "Without a HyperC account you can add HyperC's open markets: paste the market's id below."
    : "Open one there, copy its address and paste it below.")],
  // "Run business" on the store's own page opens a hosted Business Builder, never this app
  [/Once it is yours it is in Markets I own; “Run business” adds it to your Business Builder, paused\./, "Once it is yours, add it here with the button below."],
  [/It's yours — it is in Markets I own; “Run business” adds it to your Business Builder, paused\./, "It's yours. Add it here with the button below."],
  [/Open one to read its research — Run business on its card adds it to Business Builder\./, "Open one to read its research. To add it here, copy its address and paste it under “Build a business”."],
  [/ — Run business there adds it to Business Builder\./, ". To add it here, copy its address and paste it under “Build a business”."],
  [/^No login needed — the robot builds the cart with this workspace's agent identity; you pay at the checkout link$/, "No login needed. The robot builds the cart, and you pay at the checkout link."],
  [/this workspace has no certified agent identity — its carts would be purchases, which the robot never pays/, "this app has no certified agent identity, so its carts would be purchases, which the robot never pays"],
  [/^The HyperC Market Store is on HyperC's hub, and this app has no hub address \(local testing\)\. Paste a market's id below to claim it from the catalogue bundled with the app\.$/,
    "This app does not know the Market Store's address. Paste a market's id below."],
  [/^1–2 on a small VM$/, "1–2 on a small computer"],
  [/^DSH is unavailable in this workspace\.$/, "DSH is not on this computer."],
  [/^DSH is unavailable\. Restore it or choose Codex to resume DeepSeek coding\.$/, "DSH is not on this computer. Choose Codex to go on."],
  [/^DeepSeek Harness is unavailable\. Restore DSH or choose Codex in Settings (?:→|->) Agents\.$/, "DSH is not on this computer. Choose Codex in Settings → Agents."],
  [/The chat needs an LLM credential: log in with a P34 key or set your own DeepSeek key in Settings\./, `The chat needs a model: ${NO_MODEL}.`],
  [/No LLM credential: log in with a P34 key or set your own DeepSeek key in Settings\./, `There is no model yet: ${NO_MODEL}.`],
  [/no LLM credential(?:: log in with a P34 key or set a DeepSeek key \(Settings\)| \(log in with a P34 key or set a DeepSeek key in Settings\))/, `there is no model yet: ${NO_MODEL}`],
  [/Nothing runs on another robot model behind your back, and your wallet is not paused: only this business waits\. Choose another robot model \(or upgrade your plan\), then answer/,
    "Only this business waits. Choose another model, then answer", out],
  [/^Robots run on your own DeepSeek key \(Settings → LLM provider\)\.$/, "Robots need a model: add your own on the Models page."],
  [/^Robots run on your own DeepSeek key\.$/, "Robots run on your own models."],
  [/^Local testing — no (?:P34 wallet|HyperC account)(\. |)$/, "No HyperC account$1"],
  [/^community · local testing$/, "community, without an account"],
  [/^Local testing mode$/, "Without a HyperC account"],
  [/^Local testing mode: only the public markets committed to the open-source repo are listed\.$/, "Describe a market of your own, or add one of HyperC's open markets by its id."],
  [/^No P34 access: fits are scored by a naive XGBoost regressor over your labelled trades \(no menu structure, no portfolio sizing\)\. Register to use P34-flash and P34 professional\.$/,
    "HyperC's engine, which picks what to buy and how much, needs an account. Without it a simple model on this computer scores your trades. It does not choose menus or amounts."],
  [/^Register for P34-flash and P34 professional ↗$/, "Create a HyperC account ↗"],
  [/, let P34 choose, execute, learn\.$/, ", choose, execute, learn.", out],
  [/ to see its data, P34 fits, trades and the thinking console\.$/, " to see its data, trades and the thinking console.", out],
  [/not available in local testing/, "not available without a HyperC account"],
  [/Not available on a free key or in local testing\b/, "Not available on a free key or without an account"],
  [/\blog in with your P34 key\b/, "sign in to HyperC"],
  [/^Needs a P34 key or a DeepSeek key$/, "Needs a model"],
  [/Works with your P34 key or your own DeepSeek key in Settings\./, "Works with HyperC's models or your own."],
  [/^The runs use your robot credits\./, "The runs use your robots' model.", out],
  [/^Your plan adds its token grant to the P34 wallet every month; the robots resume by themselves whenever the balance is back above zero\.$/, "", out],
  [/Business Builder runs in your own workspace\./, "Your plan's hosted workspace is separate. This app runs on your computer."],
  [/This keeps agents that follow their guide in line — it is not a lock: whoever holds your workspace link can act as you\./, "Agents that follow their guide keep to this. It is not a lock."],
  [/ — it is not a lock: whoever holds your workspace link can act as you\./, ". It is not a lock."],
  [/\bThe robot needs you: you stopped the robot\b\.?/, "You stopped the robot. What should it do next?"],
  [/\bthe robot needs you: you stopped the robot\b\.?/, "you stopped the robot. What should it do next?"],
  [/on the workspace machine\b/, "on this computer"],
  [/What you save here is stored encrypted in this workspace\b/, "What you save here is stored encrypted on this computer"],
  [/(The file is removed from|the disk of) this workspace\b/, "$1 this computer"],
  [/Other programs that run in your workspace could in principle read the store\./, "Other programs that run on this computer could in principle read the store."],
  [/: this workspace has no disk space left\./, ": this computer has no disk space left."],
  // a bigger plan of HyperC's gives this computer no memory and no disk (BIGGER: the buttons)
  [/ or move to a bigger plan or machine for more markets \(Upgrade\)/, ""],
  [/ with Resolve \(or Upgrade\) in the red banner/, " with Resolve in the red banner"],
  [/ — open Resolve or Upgrade in the banner/, " — open Resolve in the banner"],
  [/^Free up resources or choose a larger plan or machine, then try Run business again\.$/, "Free up resources, then try again."],
  [/this workspace (is over its memory|is stalling on memory)/, "this computer $1"],
  // the app's agents, where one of them cannot be installed (Windows) or nobody pays in credits
  [/^Choose the AI agent that runs your robots\. HyperC's own robot is ready to go and is charged in P34 credits\. .*$/, () =>
    `Choose the AI agent that runs your robots. The built-in robot uses ${ownOnly() ? "your own models" : "HyperC's models, charged to your account, or your own models"}. `
    + `Or sign in to ${left_out("claude") ? "OpenAI Codex or Grok" : "OpenAI Codex, Claude Code or Grok"} with an account of your own there.`],
  [/ — e\.g\. test Claude Code on one market while the others stay on the HyperC robot\./, ".", () => left_out("claude")],
  [/\(Claude in Claude Code, or an OpenAI model in Codex, run by HyperC\)/, "(an OpenAI model in Codex, run by HyperC)", () => left_out("claude")],
  // credits that nobody pays: without an account robots run on the member's own models (costs.js says what those cost)
  [/^(Weekly|Daily) — when something new arrived \(about [\d.,]+ credits? a month\)$/, "$1 — when something new arrived", ownOnly],
  [/^about [\d.,]+ credits?$/, "You pay your model's provider", ownOnly],
  [/^this business's robots used [\d.,]+ of [\d.,]+ credits today$/, "", ownOnly],
  [/^Who pays: the robot allowance \(a DeepSeek call per .*$/, "Who pays: you, to your own model's provider", ownOnly],
  [/spend capped at [\d.,]+ credits? a day, one P34 fit a day, autopilot locked off — the robot stops at a trade proposal and nothing is paid\./,
    "one fit a day, autopilot locked off: the robot stops at a trade proposal and buys nothing. You pay your own models' provider for its work.", ownOnly],
  [/^Robot models from HyperC's hub, .*$/, "", ownOnly],
  [/, 0\.000 credits, (?=\d+ held by the gate)/, ", ", ownOnly],
  [/\bthen a DeepSeek model reads those numbers\b/, "then a model reads those numbers", ownOnly],
  [/^Also first menus where P34 selected nothing$/, "Also first menus where nothing was selected", out],
  [/^As this app counted it \(HyperC's hub does not report it per model yet\)\.$/, "As this app counted it.", out],
];
const ANY = new RegExp(RULES.map(r => `(?:${r[0].source})`).join("|"));
const SKIP = "textarea, pre, code, script, style";
// (native append() and replaceChildren() write a left-out part as the word "null": build.js buyBlock, ugs_used.js)
const NULLS = ".bd-buyblock, .ugs-used";

/** `t` in our words; the same text when it is none of the app's sentences above. */
function said(t) {
  if (t.length < 12 || !ANY.test(t)) return t;
  const rule = RULES.find(r => r[0].test(t) && (!r[2] || r[2]()));
  return rule ? t.replace(rule[0], rule[1]) : t;
}

function words(node) {
  const t = node.data, box = node.parentElement;
  if (/^(?:null)+$/.test(t) && box && box.matches(NULLS)) { node.data = ""; return; }
  if (box && box.matches(".rm-long")) { costs.long(box); return; }
  const ours = said(t);
  if (ours !== t && !(box && box.closest(SKIP))) node.data = ours;
}

function tip(el) {
  const t = said(el.dataset.tip);
  if (t !== el.dataset.tip) el.title = el.dataset.tip = t;
}

const BIGGER = "[data-tip^='A bigger plan or machine'], .capacity-choices button:not(.primary), .opssec[data-part=upgrade], a[href$='ops=upgrade']";

/** What is put right as an element, not as a text: [its selector, how]. */
const PARTS = [
  ["[data-tip]", tip], [BIGGER, el => gone(el)], ['[data-acct="signout"]', signButton], [".meter.pill", pill],
  [".field", field], ['select[aria-label="P34 API mode"]', engine], [".bb-captchas, .bb-card .bb-pick", cloud],
  ...costs.PARTS, ...business.PARTS, ...engines.PARTS, ...plans.PARTS, ...unrestricted.PARTS, ...share.PARTS, ...installed.PARTS,
];

function read(root) {
  if (root.nodeType === Node.TEXT_NODE) { words(root); return; }
  if (!(root instanceof Element)) return;
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), texts = [];
  for (let n = walk.nextNode(); n; n = walk.nextNode()) texts.push(n);         // (all first: some are replaced below)
  texts.forEach(words);
  if (!S.state) return;                                         // (read again once it is known: watch below)
  for (const [where, fix] of PARTS) {
    if (root.matches(where)) fix(root);
    root.querySelectorAll(where).forEach(fix);
  }
}

/** Without an account there is nothing to sign out of: the button is the way in (community.js takes its press). */
function signButton(b) {
  if (!out() || b.tagName !== "BUTTON") return;
  setText(b, "Sign in to HyperC");
  b.title = b.dataset.tip = "Sign in, or paste a P34 key. Your businesses stay.";
}

function pill(p) {
  if (out() && /no P34 key/.test(p.title)) p.title = p.dataset.tip = "You are not signed in, so there is no wallet. Robots run on your own models.";
}

// ---- options that need an account ---------------------------------------------------------------------------------

const gone = el => { if (el) el.classList.add("hcbc-gone"); };

/** Settings: who pays (HyperC or a DeepSeek key), the engine's fits a day (the simple model's do not count), and the
 *  caps in credits, which own models never reach. */
function field(el) {
  const label = el.querySelector(":scope > label"), t = label ? label.textContent : "";
  if (out() && /^(?:LLM provider|Full P34 fits \/ business \/ day)$/.test(t)) gone(el);
  // signed in, a DeepSeek key is added on the Models page as any other; the app's older switch only where it is in use
  if (!out() && /^(?:LLM provider|Own DeepSeek API key)$/.test(t)) {
    const card = el.closest(".card"), select = card.querySelector('option[value="byok"]');
    const has = [...card.querySelectorAll('input[type="password"]')].some(i => /\(set\)/.test(i.placeholder));
    if (!has && !(select && select.selected && !select.parentElement.disabled)) gone(el);
  }
  if (out() && t === "Web search") for (const o of el.querySelectorAll('option[value="hub"], option[value="datagw"]')) o.hidden = !o.selected;
  if (!ownOnly()) return;
  // (a DeepSeek key is added on the Models page now, one saved here before stays in sight)
  if (t === "Daily credits" || (t === "Own DeepSeek API key" && !/set/.test(el.querySelector("input").placeholder))) gone(el);
  if (!/^Robot spend \/ (?:business \/ )?day\b/.test(t)) return;
  gone(el);
  const grid = el.parentElement;
  if (grid && !grid.nextElementSibling?.matches(".hcbc-caps"))
    grid.after(h("p", { class: "small dim hcbc-caps" }, "What your own models may cost a day is set for each provider, on the ", h("a", { href: "#/models" }, "Models page"), "."));
}

/** HyperC's engine: which version and model of it to use, for all businesses (Settings) or for one (its Settings tab). */
function engine(select) {
  if (!out()) return;
  const card = select.closest(".card"), title = card && card.querySelector(":scope > h3");
  gone(title && title.textContent === "P34" ? card : select.closest(".grid"));
}

/** When a cloud browser opens on a member's own computer: less often than the app's own line says. */
function cloud(el) {
  const card = el.closest(".card"), here = card.matches(".bb-card") ? " in Settings" : "", none = out();
  if (none) card.classList.add("hcbc-nocloud");
  api("settings").then(s => {
    const own = s.browser && s.browser.key && s.browser.key.set;
    if (own) { card.classList.remove("hcbc-nocloud"); return; }
    if (!card.querySelector(".hcbc-local")) card.querySelector("h3").after(h("p", { class: "small dim hcbc-local" }, none
      ? `Robots use the browser on this computer. For a site that blocks it they can use a cloud browser: that needs a HyperC account, or a Browser Use key of your own${here}.`
      // (the app asks HyperC for one on a member's own computer only after such a choice: cloud_browser._hub_allowed)
      : `HyperC's cloud browser costs credits. Robots open one only after you choose “Cloud browser”, or save a Browser Use key of your own${here}.`));
  }).catch(() => card.classList.remove("hcbc-nocloud"));
}

export function watch(guarded) {
  const seen = guarded(list => { for (const m of list) for (const n of m.addedNodes) read(n); });
  for (const id of ["main", "overlay", "meters", "sidebar", "toasts"]) {
    const el = document.getElementById(id);
    if (el) new MutationObserver(seen).observe(el, { childList: true, subtree: true });
  }
  // what was drawn before the state was known
  let was = null;
  onState(guarded(() => {
    if (!S.state || was === S.state.signed_in) return;
    was = S.state.signed_in;
    for (const id of ["main", "meters", "sidebar"]) { const el = document.getElementById(id); if (el) read(el); }
  }));
}

/** The account menu: "Models" before Settings; without an account, not the entries that need one. */
export function accountMenu(el, link) {
  if (out()) for (const id of ["console", "credits", "groups"]) el.querySelectorAll(`[data-acct="${id}"]`).forEach(x => x.remove());
  read(el);
  const at = el.querySelector('[data-acct="settings"]');
  if (at && !el.querySelector('[data-nav="models"]')) {
    const a = link();
    a.className = "";
    a.setAttribute("role", "menuitem");
    at.before(a);
  }
  if (!el.contains(document.activeElement)) { const first = el.querySelector("[role=menuitem]"); if (first) first.focus({ preventScroll: true }); }
}

// ---- our lines on the app's pages --------------------------------------------------------------------------------

/** Called at every redraw of #main at an address of the app's. */
export function page(main, name) {
  if (!S.state) return;
  if (name === "settings") settings(main);
  else if (name === "services") services(main);
  else if (["", "home", "tasks"].includes(name)) missing(main);
}

const HOSTED = [["share_app", "sharing this app by a link"], ["publish_service", "services for groups"], ["achievements", "achievements"],
  ["hub_commands", "commands from the Market Store"]];
const JAILED = [["business_chat", "the Business chat"], ["bot_deep", "HyperC Bot's deep engine"]];
const listed = rows => {
  const w = rows.filter(([k]) => left_out(k)).map(([, x]) => x);
  const s = w.length > 1 ? `${w.slice(0, -1).join(", ")} and ${w[w.length - 1]}` : w[0] || "";
  return s && s[0].toUpperCase() + s.slice(1);
};

function settings(main) {
  const head = main.querySelector(":scope > .pagehead");
  if (!head || main.querySelector(":scope > .hcbc-settings")) return;
  // the app knows HyperC's models and one DeepSeek key; the other models of the member's own are on our page
  const pays = [...main.querySelectorAll(":scope .card > h3")].find(e => e.textContent.trim() === "Who pays for the robots' tokens");
  if (pays) pays.after(h("p", { class: "small dim" }, out() ? "You pay for your own models. Add them, choose them and see what they cost on the "
    : "This card is for HyperC's models and a DeepSeek key. All other models of your own are on the ", h("a", { href: "#/models" }, "Models page"), "."));
  if (left_out("achievements")) for (const c of head.querySelectorAll(".set-jump .chip")) if (c.textContent.trim() === "Achievements") c.remove();
  const st = S.state, gw = st.datagw || {}, hosted = listed(HOSTED), jailed = listed(JAILED), n = st.own_models;
  head.after(h("div", { class: "grid g2 hcbc-settings" }, connectionCard(),
    h("section", { class: "card", "aria-label": "Models" }, h("h3", null, "Models"),
      h("p", { class: "small dim" }, "The models your robots think with. Use your ChatGPT plan, HyperC's models, or add your own: OpenAI, Anthropic, OpenRouter, DeepSeek, or a server on this computer."),
      h("p", { class: "small" }, noKey() ? "Robots are set to a DeepSeek key, and none is saved. They have no model." : n ? `You added ${n} ${n === 1 ? "model" : "models"} of your own.` : noModel() ? "There is no model yet. Robots need one." : st.signed_in ? "You use HyperC's models." : "Robots use your DeepSeek key."),
      h("a", { class: "btn" + (noModel() || noKey() ? " primary" : ""), href: "#/models", tip: "Add models, test them, choose which robot uses which, and see what they cost" }, "Open Models")),
    h("section", { class: "card", "aria-label": "This computer" }, h("h3", null, "This computer"),
      isolationFact(), browserFact(() => (installed.all() ? `Not installed. The robots of your businesses use ${installed.name()}. HyperC Bot needs this one, `
        + `and robots use it when ${installed.name()} does not open. It is one download of about 120 MB.` : "")),
      gw.words ? fact(gw.state === "on" ? "good" : "off", "HyperC's data gateway", gw.words) : null,
      hosted ? fact("off", "Only on a hosted workspace", `${hosted}.`) : null,
      jailed ? fact("off", "Not on this computer", `${jailed} ${left_out("business_chat") && left_out("bot_deep") ? "run" : "runs"} only where robots can be kept apart from your files.`) : null),
    ...[plans.card(), engines.card(), installed.card(), unrestricted.card(), share.card()].filter(Boolean)));
}

/** Services are called through HyperC, which sends the calls to a hosted workspace: here the page would lead nowhere. */
function services(main) {
  if (!left_out("publish_service") || !left_out("use_service") || main.querySelector(":scope > .hcbc-services")) return;
  main.prepend(h("div", { class: "card hcbc-services" }, h("h1", null, "Services"),
    h("p", null, "Services are not part of the community edition. HyperC sends a service's calls to a hosted workspace, never to a computer at home."),
    h("a", { class: "btn", href: "#/mymarkets" }, "Open your markets")));
}

const inClaude = () => { const a = S.state.agents || {}; return a.robots === "claude" && !!(a.claude && a.claude.ready); };

/** On the first pages: what robots still need before they can work. */
function missing(main) {
  const old = main.querySelector(":scope > .hcbc-missing");
  const model = noModel() || noKey() || needsSecond(), noBrowser = S.state.browser && S.state.browser.state !== "ready" && !installed.all();
  if (!model && !noBrowser) { if (old) old.remove(); return; }
  const what = JSON.stringify([model, noBrowser, inClaude(), noKey(), out()]);      // (drawn again only when it says something else)
  if (old && old.dataset.what === what) return;
  if (old) old.remove();
  main.prepend(h("div", { class: "card hcbc-missing", "data-what": what }, h("h3", null, "Robots still need"),
    model ? fact("warn", "A model to think with", inClaude() ? "Robots run in Claude Code. The short calls between their steps and the Business chat need a second model." : noKey() ? "Robots are set to a DeepSeek key, and none is saved. Choose a model on the Models page." : out() ? "Add one of your own, or sign in to HyperC to use HyperC's." : "Your free P34 key cannot pay for HyperC's models. Add one of your own.",
      h("div", { class: "row" }, applyTip(h("a", { class: "btn sm primary", href: noKey() ? "#/models" : "#/setup" }, noKey() ? "Open Models" : "Set up my models"), "Choose what your robots think with"))) : null,
    noBrowser ? browserFact() : null));
}
