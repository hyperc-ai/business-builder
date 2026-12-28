// The models page (#/models): HyperC's and the member's own models in one place. Which model does what, what the own
// ones cost, the member's providers with their models, adding, testing and removing. Every call is the backend's
// (GET/POST/PATCH/DELETE /api/community/models…, models/api.py). A key goes one way: it is typed here, sent once, and
// the page only ever learns that one is set.
import { api, h, toast, modal, busyButton, copyButton, sw, stat, ago, int, applyTip, safeUrl, setBilling, stale } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";
import { S, left_out, loadState, needsSecond, noKey, press, put, spinner, whileHere, wordsOf } from "./shared.js";
import * as costs from "./costs.js";
import { FREE, LOCAL, dollars, price } from "./costs.js";
import { chatgptBox } from "./plans.js";

const API = "community/models";
const ROBOT_CONTEXT = 64000;
export const CHECKS = [["answer", "Answers a question"], ["tool", "Uses a tool when told to"], ["stream", "Works in steps, as a robot does"],
  ["context", "Holds a long conversation"]];
const ROLES = [["robot", "Robots", "The long work: research, collecting data, writing code. Needs a model that is good with tools and holds 64,000 tokens or more."],
  ["small", "Supervisor", "The short decisions between the robots' steps, and short texts. It is asked often, so a fast and cheap model fits."]];

let V = null;                       // the last answer of GET community/models
let P = null;                       // the page on screen: {box, nav, asks: how often HyperC's list was asked for, found: servers on this computer,
                                    // plan: the member's ChatGPT plan, one element that follows the state by itself}
const HUB_ASKS = 15, HUB_MS = 2000;  // a new sign-in: the backend reads HyperC's list by itself, within seconds

const enc = encodeURIComponent;
const plural = (n, w) => `${int(n)} ${w}${n === 1 ? "" : "s"}`;
const provider = pid => V.providers.find(p => p.id === pid);
const find = mid => { for (const p of V.providers) for (const m of p.models) if (m.id === mid) return { p, m }; return null; };
const caps = () => (app.G.boot || {}).capabilities || {};
export const alertBox = () => h("div", { class: "banner error", role: "alert", hidden: true });
export const tell = (box, e) => { put(box, h("div", null, typeof e === "string" ? e : wordsOf(e))); box.hidden = false; box.scrollIntoView({ block: "nearest" }); };

/** Add a provider and its models from another page (the first-run page): the same dialogs. */
export async function addHere() {
  P = null;
  V = await api(API);
  addProvider();
}

/** The models of a provider that is there, chosen from another page. */
export async function modelsHere(pid) {
  P = null;
  V = await api(API);
  await models(dialog("Add models"), pid, true);
}

export function draw(page, nav) {
  P = { box: h("div", null), nav, asks: 0, found: [], plan: chatgptBox() };
  put(page, h("div", { class: "pagehead" }, h("div", null, h("h1", null, "Models"),
    h("p", { class: "sub" }, "The models your robots think with: your ChatGPT plan, your own models and HyperC's, in one place.")),
    h("div", { class: "row" }, h("a", { class: "btn", href: "#/setup", tip: `Your ChatGPT plan, ${left_out("claude") ? "" : "your Claude plan "}or a DeepSeek key, step by step` }, "Set up step by step"),
      h("button", { class: "btn primary", "data-add": "", tip: "Use a model of OpenAI, Anthropic, OpenRouter, DeepSeek, or of a server you run", onclick: () => (V ? addProvider() : load().then(() => V && addProvider())) }, "Add a provider"))), P.box);
  if (V) paint(); else put(P.box, h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Reading your models")));
  const plan = () => ((S.state || {}).chatgpt || {}).state;
  let was = plan();
  whileHere(() => {                                             // (signed in or out of ChatGPT: other models can be used)
    if (P.nav === nav && plan() !== was) { was = plan(); load(); } else if (V && P.nav === nav) paint();
  });
  load();
  capsAgain().then(() => { if (V && P.nav === nav && !stale(nav)) paint(); }).catch(() => {});
  look(nav);
}

/** Ollama or LM Studio on this computer, running now and not in the list yet. */
async function look(nav) {
  try {
    const { found } = await api(`${API}/local`);
    if (P.nav !== nav || stale(nav)) return;
    P.found = found;
    if (V) paint();
  } catch { /* the page works without it */ }
}

/** Read the page's data again. `focus`: what to focus once it is drawn (a dialog's opener was drawn anew). */
async function load(focus = "") {
  const mine = P;
  try { V = await api(API); }
  catch (e) {
    if (!mine) throw e;
    if (mine !== P || stale(mine.nav)) return;
    put(mine.box, h("div", { class: "banner error", role: "alert" }, h("div", { class: "grow" }, h("b", null, "Your models could not be read. "), wordsOf(e)),
      h("button", { class: "btn sm", onclick: press(() => load()) }, "Try again")));
    return;
  }
  costs.keep(V);
  // the rest of the page knows how many own models there are from the state, and who pays from the app's capabilities
  if (S.state && S.state.own_models !== V.providers.reduce((n, p) => n + p.models.length, 0)) { loadState(); capsAgain().catch(() => {}); }
  if (!mine || mine !== P || stale(mine.nav)) return;
  paint();
  if (waitsForHub() && mine.asks++ < HUB_ASKS) setTimeout(() => { if (mine === P && !stale(mine.nav)) load(); }, HUB_MS);
  if (focus) { const el = mine.box.querySelector(focus); if (el) el.focus({ preventScroll: true }); }
}

/** Signed in, and HyperC's models are not in the list: right after a sign-in the backend has not read it yet. */
const waitsForHub = () => !!(S.state && S.state.signed_in) && !caps().free_key && !V.choices.some(c => !c.own) && !["unreachable", "saved"].includes((V.hub || {}).state);

function paint() {
  if (!P) return;
  const st = S.state || {}, own = V.providers, hub = V.choices.filter(c => !c.own);
  // the page is drawn anew at every change: what has the focus gets it back by its name
  const at = P.box.contains(document.activeElement) && document.activeElement.dataset.at;
  const first = !own.length && !st.signed_in;                 // nothing to think with yet: that comes first
  put(P.box, notice(), waits(), P.found.filter(f => !own.some(p => p.kind === f.kind)).map(foundCard), first ? null : rolesCard(), own.some(p => !p.plan) ? spendCard() : null, first ? null : hypercCard(st, hub),
    h("section", { "aria-label": "My models", class: "hcbc-own" }, h("h2", null, "My models"),
      needsSecond() ? h("p", null, "Your robots run in Claude Code. The Business chat and the short calls between the robots' steps need one more model.") : null,
      // (with no provider yet the plan comes first: below the pay-per-use ones nobody would see it)
      own.length ? null : planCard(), own.length ? own.map(providerCard) : emptyCard(), own.length && !own.some(p => p.plan) ? planCard() : null), first ? hypercCard(st, hub) : null);
  if (at) { const el = P.box.querySelector(`[data-at="${CSS.escape(at)}"]`); if (el) el.focus({ preventScroll: true }); }
}

// ---- which model does what -------------------------------------------------------------------------------------------

/** The chosen own model cannot be used now. Nothing takes its place, so the member is told what to do. */
function waits() {
  if (caps().llm_provider === "byok") return null;
  const by = {};                                                // (one model in both roles: said once)
  for (const [role, why] of Object.entries(V.waits || {})) (by[V.roles[role]] ||= { why, roles: [] }).roles.push(role);
  return Object.entries(by).map(([mid, { why, roles }]) => h("div", { class: "banner warn hcbc-waits", role: "status" }, h("div", { class: "grow" },
    h("b", null, roles.includes("robot") ? "Robots wait. " : "The supervisor waits. "), why, " No other model takes over by itself. Test it again, or choose another one below."),
    find(mid) ? h("button", { class: "btn sm", "data-at": `waits:${mid}`, onclick: () => testDialog(mid) }, "Test again") : null));
}

function foundCard(f) {
  const empty = !f.models;
  return h("div", { class: "banner info hcbc-found" }, h("div", { class: "grow" }, h("b", null, `${f.label} is running on this computer. `),
    empty ? "It has no model yet." : `It has ${plural(f.models, "model")}. Robots can use them at no price.`, empty ? noneYet(f.kind) : null),
  h("button", { class: "btn sm primary", "data-found": f.kind, tip: `Add ${f.label} to your providers and choose its models`, onclick: press(async () => {
    const k = V.presets.find(x => x.kind === f.kind);
    const p = await api(`${API}/providers`, { body: { kind: f.kind, label: k.label, base_url: k.base_url, key: null } });
    V.providers.push(p);
    paint();
    models(dialog("Add models"), p.id, true);
  }) }, "Use it"));
}

/** Where a local server's first model comes from. */
function noneYet(kind) {
  if (kind === "lmstudio") return h("div", { class: "small" }, "Download one in LM Studio first. Robots need a model that can use tools.");
  if (kind !== "ollama") return null;
  return h("div", { class: "small" }, "Choose one that can use tools on ", h("a", { href: "https://ollama.com/search?c=tools", target: "_blank", rel: "noopener noreferrer" }, "Ollama's list ↗"),
    ". Then run in a terminal: ", h("code", null, "ollama pull NAME"), " (the model's name for NAME).");
}

/** The app's older choice, a DeepSeek key in Settings, is used in place of this page while it is on. */
function notice() {
  if (!S.state) return null;                                    // (the models came first: who is signed in is not known yet)
  if (!S.state.signed_in && V.roles.robot && !V.roles.robot.startsWith("own/") && V.choices.some(c => c.main_worker))
    return h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("b", null, "Robots wait. "),
      "They are set to HyperC's model, which needs your account. Choose a model of your own for them below, or sign in."),
    h("a", { class: "btn sm", href: "#/login" }, "Sign in to HyperC"));
  if (caps().llm_provider !== "byok" || (!S.state.signed_in && !(app.G.boot.settings || {}).byok_key_set)) return null;
  if (caps().free_key || !S.state.signed_in) return V.providers.some(p => p.models.length) ? null
    : h("div", { class: "banner info" }, h("div", null, "Robots use the DeepSeek key from Settings until you add a model here."));
  return h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("b", null, noKey() ? "Robots have no model. " : "This page is not in use. "),
    noKey() ? "They are set to a DeepSeek key, and none is saved." : "Robots use the DeepSeek key from Settings now."),
    h("button", { class: "btn sm", tip: "Robots use the models chosen here from their next run", onclick: press(async () => {
      await api("settings", { body: { llm_provider: "hub" } });
      await capsAgain();
      toast("Saved. Robots use the models on this page.", "success");
      await load();
    }) }, "Use this page's models"));
}

export async function capsAgain() {
  const b = await api("bootstrap");
  Object.assign(app.G.boot, { capabilities: b.capabilities, settings: b.settings });
  setBilling(b.capabilities.llm_provider === "byok" ? "byok" : "credits");
}

/** Why an own model cannot take a role ("" when it can), as the backend decides it (registry.fits). */
function whyNot(m, role) {
  if (m.id.startsWith("own/chatgpt/") && S.state && (S.state.chatgpt || {}).state !== "on") return "not signed in to ChatGPT";
  if (role === "robot" && !m.context_window) return "context length missing";
  if (role === "robot" && m.context_window < ROBOT_CONTEXT) return "context too short";
  if (m.test && m.test.roles && m.test.roles[role] === false) return "did not pass its test";
  return "";
}

function roleSelect([role, title, hint]) {
  const now = V.roles[role], flag = role === "robot" ? "main_worker" : "small";
  const option = c => {
    const own = c.own && find(c.id), why = c[flag] ? "" : own ? whyNot(own.m, role) || "does not fit" : "does not fit";
    return h("option", { value: c.id, selected: c.id === now || null, disabled: why && c.id !== now ? true : null },
      (own ? own.m.label : c.label) + (why ? ` (${why})` : ""));
  };
  const hub = V.choices.filter(c => !c.own && (c[flag] || c.id === now));
  const groups = [];
  if (hub.length) groups.push(h("optgroup", { label: "HyperC" }, hub.map(option)));
  for (const p of V.providers) {
    const mine = V.choices.filter(c => c.own && p.models.some(m => m.id === c.id));
    if (mine.length) groups.push(h("optgroup", { label: p.label }, mine.map(option)));
  }
  const known = V.choices.some(c => c.id === now);
  const id = `hcbc-role-${role}`;
  const sel = h("select", { id, "data-at": id, "aria-describedby": `${id}-hint`, disabled: groups.length ? null : true, onchange: async () => {
    sel.disabled = true;
    try {
      const r = await api(`${API}/roles`, { body: { [role]: sel.value } });
      V.roles = r.roles;
      toast("Saved. It is used from the next run.", "success");
    } catch (e) { toast(wordsOf(e), "error", 9000); }
    sel.disabled = false;
    sel.focus({ preventScroll: true });
    paint();
  } }, known ? null : h("option", { value: now || "", selected: true, disabled: true }, now ? `${now} (not available now)` : "No model yet"), groups);
  return h("div", { class: "field" }, h("label", { for: id }, title), sel, h("div", { class: "hint", id: `${id}-hint` }, hint));
}

function rolesCard() {
  return h("section", { class: "card", "aria-label": "Which model does what" }, h("h2", null, "Which model does what"),
    h("div", { class: "grid g2" }, ROLES.map(roleSelect)), stepsField(),
    h("p", { class: "tiny muted hcbc-last" }, "One business can use another model: choose it on that business's Settings tab. Comparing texts (embeddings) works only with HyperC's own model, while you are signed in."));
}

/** Steps HyperC wrote for its own model: with an own model they use it too, unless the member lets HyperC charge them. */
function stepsField() {
  if (!(V.steps || {}).ask) return null;
  const id = "hcbc-steps";
  const sel = h("select", { id, "data-at": id, "aria-describedby": `${id}-hint`, onchange: async () => {
    sel.disabled = true;
    try { V.steps = (await api(`${API}/steps`, { body: { hyperc: sel.value === "hyperc" } })).steps; toast("Saved. It counts from the next run.", "success"); }
    catch (e) { toast(wordsOf(e), "error", 9000); }
    sel.disabled = false;
    paint();
  } }, h("option", { value: "own", selected: !V.steps.hyperc || null }, "The business's own model"),
  h("option", { value: "hyperc", selected: V.steps.hyperc || null }, "HyperC's model (charged to your account)"));
  return h("div", { class: "field" }, h("label", { for: id }, "Special steps of a business on your own model"), sel,
    h("div", { class: "hint", id: `${id}-hint` }, "Outcome paths, the risk strategy, investigations and web search. HyperC wrote them for its own model, so yours may do them less well. With your own model the web search is a free one that finds less."));
}

function spendCard() {
  return h("section", { class: "card", "aria-label": "What your own models cost" }, h("h2", null, "What your own models cost"),
    h("div", { class: "grid g2 hcbc-stats" }, stat("Today", dollars(V.spend.today_usd)), stat("Last 7 days", dollars(V.spend.week_usd))),
    h("p", { class: "tiny muted hcbc-last" }, "Counted from the prices below and the tokens each provider reports. The provider's own bill is the one that counts. HyperC charges nothing for these.",
      V.providers.some(p => !FREE(p) && p.models.some(m => !m.prices)) ? " A model without a price counts as $0." : null));
}

function hypercCard(st, hub) {
  const signedIn = !!st.signed_in, said = V.hub || {};
  let body;
  if (!signedIn) body = [h("p", { class: "small dim" }, "Sign in to use HyperC's models beside your own. HyperC charges them to your account."),
    h("a", { class: "btn", href: "#/login" }, "Sign in to HyperC")];
  else if (caps().free_key) body = h("p", { class: "small dim" }, "Your free P34 key cannot pay for HyperC's models. Register on hyperc.com and sign in, or add a model of your own.");
  else if (hub.length) {
    const used = c => ROLES.filter(([r]) => V.roles[r] === c.id).map(([, t]) => h("span", { class: "chip hcbc-use" }, t));
    body = [said.state === "unreachable" || said.state === "saved" ? h("div", { class: "banner warn", role: "status" }, h("div", null, said.words)) : null,
      h("ul", { class: "hcbc-hub" }, hub.map(c => h("li", null, h("span", null, c.label), used(c)))),
      h("p", { class: "tiny muted hcbc-last" }, "HyperC charges these to your account. Prices and the reasoning effort are in ", h("a", { href: "#/settings" }, "Settings"), ".")];
  } else if (waitsForHub() && P.asks < HUB_ASKS) body = h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Asking HyperC for its models"));
  else body = [h("p", { class: "small", role: "status" }, said.words || "HyperC offers no model for your account now. Your own models work without it."),
    h("button", { class: "btn sm", onclick: press(() => load()) }, "Ask again")];
  return h("section", { class: "card", "aria-label": "HyperC's models" }, h("h2", null, "HyperC's"), body);
}

function emptyCard() {
  return h("div", { class: "card hcbc-empty" }, h("p", null, "You have not added a provider yet. Choose one to start:"),
    h("div", { class: "hcbc-kinds" }, V.presets.map(k => kindButton(k, () => addProvider(k.kind)))));
}

const kindButton = (k, onclick) => h("button", { class: "hcbc-kind", type: "button", "data-kind": k.kind, onclick }, h("b", null, k.label), h("span", { class: "tiny" }, k.note));

/** The member's ChatGPT plan, before it is one of the providers. */
const planCard = () => h("div", { class: "card", "data-plan": "" }, P.plan);

// ---- one provider ----------------------------------------------------------------------------------------------------

function providerCard(p) {
  if (p.plan) return h("article", { class: "card hcbc-provider", "data-provider": p.id, "aria-label": p.label }, P.plan,
    h("ul", { class: "hcbc-rows" }, p.models.map(m => modelRow(p, m))),
    h("div", { class: "row" }, h("button", { class: "btn sm", "data-at": `more:${p.id}`, tip: "Choose from the models your plan has", onclick: () => addModels(p.id) }, "Add models"),
      h("button", { class: "btn sm danger", "data-at": `remove:${p.id}`, tip: "Take the plan and its models off this computer", onclick: () => removeProvider(p) }, "Remove")));
  const limit = p.daily_usd_limit, today = p.spend.today_usd, full = limit !== null && today >= limit, at = x => `${x}:${p.id}`;
  return h("article", { class: "card hcbc-provider", "data-provider": p.id, "aria-label": p.label },
    h("div", { class: "hcbc-head" }, h("div", { class: "grow" }, h("h3", null, p.label), h("div", { class: "tiny muted hcbc-url" }, p.base_url)),
      h("div", { class: "row" }, h("button", { class: "btn sm", "data-at": at("more"), tip: "Choose models from this provider's list", onclick: () => addModels(p.id) }, "Add models"),
        h("button", { class: "btn sm", "data-at": at("edit"), tip: "Change the name, address, key and daily limit", onclick: () => editProvider(p) }, "Edit"),
        h("button", { class: "btn sm danger", "data-at": at("remove"), tip: "Remove this provider, its models and its key from this computer", onclick: () => removeProvider(p) }, "Remove"))),
    h("div", { class: "hcbc-facts small dim" }, h("span", null, p.key_set ? "Key saved" : LOCAL.has(p.kind) ? "No key needed" : "No key"),
      LOCAL.has(p.kind) ? h("span", null, "Your own hardware: no price") : h("span", null, `Today ${dollars(today)}`),
      h("span", null, limit === null ? "No daily limit" : `Daily limit ${dollars(limit)}`)),
    unbounded(p),
    full ? h("div", { class: "banner warn", role: "status" }, h("div", null, "Today's limit is reached. Robots do not use this provider again before midnight, unless you raise the limit.")) : null,
    p.models.length ? h("ul", { class: "hcbc-rows" }, p.models.map(m => modelRow(p, m)))
      : h("p", { class: "small dim" }, "No models yet. Press Add models."));
}

/** Robots or the supervisor use this paid provider: what is not entered yet and keeps its cost unknown or unlimited. */
function unbounded(p) {
  if (FREE(p)) return null;
  const used = p.models.filter(m => ROLES.some(([r]) => V.roles[r] === m.id)), bare = used.find(m => !m.prices);
  if (!used.length || (!bare && p.daily_usd_limit !== null)) return null;
  return h("div", { class: "banner info hcbc-unbounded" }, h("div", { class: "grow" }, bare ? `${bare.label} has no price here, so its cost shows as $0 and a daily limit cannot work. ${p.label} still charges you.`
    : `Robots use ${p.label} without a daily limit. You pay ${p.label} for every call.`),
  bare ? h("button", { class: "btn sm", tip: "The provider's page for the model has its prices", onclick: () => editModel(p, bare, "price") }, "Enter its price")
    : h("button", { class: "btn sm", tip: "Robots stop using this provider for the day when the limit is reached", onclick: () => editProvider(p, "limit") }, "Set a daily limit"));
}

function modelRow(p, m) {
  const used = ROLES.filter(([r]) => V.roles[r] === m.id).map(([, t]) => h("span", { class: "chip hcbc-use" }, t));
  const t = m.test, at = x => `${x}:${m.id}`;
  const verdict = !t ? h("span", { class: "muted" }, "Not tested yet") : h("button", { class: "hcbc-link " + (t.ok ? "pos" : t.roles.robot || t.roles.small ? "gold" : "neg"), type: "button",
    "data-at": at("result"), tip: "Show the test's steps", onclick: () => testDialog(m.id, t) },
  `${t.roles.robot && t.roles.small ? "Test passed" : t.roles.robot ? "Tested: for robots only" : t.roles.small ? "Tested: for the supervisor only" : "Test failed"}, ${ago(t.at)}`);
  return h("li", { "data-model": m.id },
    h("div", { class: "grow" }, h("div", { class: "hcbc-name" }, h("b", null, m.label), used), m.label !== m.model ? h("div", { class: "tiny muted hcbc-url" }, m.model) : null,
      h("div", { class: "hcbc-facts tiny" }, m.context_window ? h("span", { class: "muted" }, `${int(m.context_window)} tokens`) : h("span", { class: "gold" }, "Context length missing"),
        p.plan ? h("span", { class: "muted" }, "Counts toward your plan") : LOCAL.has(p.kind) ? null : m.prices ? h("span", { class: "muted" }, `${price(m.prices.miss)} in, ${price(m.prices.out)} out per 1M`) : h("span", { class: "muted" }, "No price entered"), verdict)),
    h("div", { class: "row" }, h("button", { class: "btn sm", "data-at": at("test"), tip: "Ask the model four short things and see whether it can do a robot's work", onclick: () => testDialog(m.id) }, "Test"),
      h("button", { class: "btn sm ghost", "data-at": at("medit"), tip: "Change the name, context length and prices", onclick: () => editModel(p, m) }, "Edit"),
      h("button", { class: "btn sm ghost", "data-at": at("mremove"), "aria-label": `Remove ${m.label}`, tip: "Take this model off your list", onclick: () => removeModel(p, m) }, "Remove")));
}

// ---- dialogs ---------------------------------------------------------------------------------------------------------

/** A dialog whose content changes in place. {show(...), close(), open()}: the app's modal does Escape, Tab and focus.
 *  Pressing beside a dialog that holds typed text closes it as well: that is the app's own way. */
function dialog(label, { onClose } = {}) {
  const box = h("div", { class: "hcbc-dialog" }, h("p", null));
  const close = modal(box, { onClose });
  close.box.setAttribute("aria-label", label);
  return {
    close, open: () => box.isConnected,
    show(...kids) {
      put(box, ...kids);
      const first = box.querySelector("[autofocus]") || box.querySelector("input, select") || box.querySelector("button");
      if (first && box.isConnected) first.focus({ preventScroll: true });
      close.box.scrollTop = 0;
    },
  };
}
const foot = (...kids) => h("div", { class: "mfoot" }, ...kids);
export const field = (label, input, hint) => {
  if (!input.id) input.id = `hcbc-f${++field.n}`;
  if (hint) input.setAttribute("aria-describedby", `${input.id}-hint`);
  return h("div", { class: "field" }, h("label", { for: input.id }, label), input, hint ? h("div", { class: "hint", id: `${input.id}-hint` }, hint) : null);
};
field.n = 0;
/** What a number field holds: null when empty, NaN when it is not a number. */
export const numberOf = input => (input.value.trim() === "" ? (input.validity.badInput ? NaN : null) : Number(input.value));
export const form = (onsubmit, ...kids) => h("form", { novalidate: true, onsubmit: e => {
  e.preventDefault();
  const btn = e.currentTarget.querySelector('button[type="submit"]');
  busyButton(btn, () => onsubmit());
} }, ...kids);

function addProvider(kind = "") {
  if (!V) return;
  const d = dialog("Add a provider");
  const pick = () => d.show(h("h2", null, "Add a provider"), h("p", { class: "small dim" }, "Whose model should your robots use?"),
    h("div", { class: "hcbc-kinds" }, V.presets.map(k => kindButton(k, () => fill(k)))), foot(h("button", { class: "btn ghost", onclick: () => d.close() }, "Cancel")));
  const fill = (k, was = null) => {
    const own = k.base_url === null, local = LOCAL.has(k.kind), error = alertBox();
    const label = h("input", { type: "text", value: was ? was.label : own ? "" : k.label, maxlength: 60, placeholder: own ? "My server" : "", autocomplete: "off" });
    const url = h("input", { type: "text", inputmode: "url", value: was ? was.base_url : k.base_url || "", placeholder: "https://example.com/v1", autocomplete: "off", spellcheck: "false" });
    const key = h("input", { type: "password", autocomplete: "off", spellcheck: "false" });
    const link = safeUrl(k.key_url);
    const address = field("Address", url, local ? "Change it when the server runs on another computer of yours, or on another port." : own ? "The address of the server's API. It usually ends in /v1." : "Change it only for a proxy of your own.");
    const add = async () => {
      error.hidden = true;
      let p;
      try { p = await api(`${API}/providers`, { body: { kind: k.kind, label: label.value.trim(), base_url: url.value.trim() || null, key: key.value.trim() || null } }); }
      catch (e) { tell(error, e); return; }
      key.value = "";
      V.providers.push(p);
      paint();
      if (d.open()) models(d, p.id, true, words => again(p, words)); else load();
    };
    /** The provider did not take the key: it is taken off again, and the key is asked for once more. */
    const again = async (p, words) => {
      try { await api(`${API}/providers/${enc(p.id)}`, { method: "DELETE" }); } catch (e) { tell(error, e); return; }
      await load();
      if (d.open()) fill(k, { label: p.label, base_url: url.value.trim(), words });
    };
    d.show(form(add, h("h2", null, `Add ${own ? "a server" : k.label}`), h("p", { class: "small dim" }, k.note),
      own || local ? address : null,
      k.key === "none" ? null : field(k.key === "optional" ? "Key (if the server asks for one)" : "Key", key,
        ["It is kept encrypted on this computer and sent only to this provider. ", link ? h("a", { href: link, target: "_blank", rel: "noopener noreferrer" }, "Make a key ↗") : null]),
      own ? field("Name", label, "How it is called in your lists.") : null,
      own || local ? null : h("details", { class: "hcbc-quiet" }, h("summary", null, "Name and address"), field("Name", label), address),
      error, foot(kind ? h("button", { class: "btn ghost", type: "button", onclick: () => d.close() }, "Cancel") : h("button", { class: "btn ghost", type: "button", onclick: pick }, "Back"),
        h("button", { class: "btn primary", type: "submit" }, "Add"))));
    const first = was || !(own || local) ? key : url;
    first.focus({ preventScroll: true });
    if (was) tell(error, was.words);
  };
  const k = kind && V.presets.find(x => x.kind === kind);
  if (k) fill(k); else pick();
}

function addModels(pid) { models(dialog("Add models"), pid, false); }

/** The provider's own list, to choose from; or a name typed by hand. `fresh`: the provider was added just now; then a
 *  key it does not accept goes back to where the key was typed (`refused`). */
async function models(d, pid, fresh, refused = null) {
  const p = provider(pid);
  let head = h("h2", null, `Models of ${p.label}`);
  d.show(head, h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, `Asking ${p.label} for its models`)),
    foot(h("button", { class: "btn ghost", onclick: () => d.close() }, "Close")));
  let list = [], problem = "", wrongKey = false;
  try { list = (await api(`${API}/providers/${enc(pid)}/discover`, { body: {} })).models; } catch (e) { problem = wordsOf(e); wrongKey = (e.body || {}).code === "wrong_key"; }
  if (!d.open()) return;
  if (refused && wrongKey) { refused(`${p.label} did not accept this key. Paste it again.`); return; }
  if (fresh && !problem) head = [head, h("p", { class: "small pos", role: "status" }, `${p.label} is added. Now choose which of its models to use.`)];
  const have = new Set((provider(pid) || p).models.map(m => m.model)), chosen = new Set(), error = alertBox();
  const rows = h("div", { class: "hcbc-list", role: "group", "aria-label": `Models of ${p.label}`, tabindex: "-1" }), count = h("div", { class: "tiny muted", role: "status" });
  const search = h("input", { type: "search", placeholder: "Search", "aria-label": "Search the models", autocomplete: "off", oninput: () => fillRows() });
  const go = h("button", { class: "btn primary", type: "submit" }, "Add");
  const name = h("input", { type: "text", autocomplete: "off", spellcheck: "false", oninput: () => sync() });
  const ctx = h("input", { type: "number", min: 1000, step: 1, inputmode: "numeric" });
  const sync = () => { const n = chosen.size + (name.value.trim() ? 1 : 0); go.textContent = n ? `Add ${plural(n, "model")}` : "Add"; go.disabled = !n; };
  const fillRows = () => {
    const q = search.value.trim().toLowerCase(), hit = list.filter(m => !q || `${m.model} ${m.label}`.toLowerCase().includes(q));
    put(rows, hit.slice(0, 200).map(m => h("label", { class: "hcbc-pick" + (have.has(m.model) ? " had" : "") },
      h("input", { type: "checkbox", checked: have.has(m.model) || chosen.has(m.model), disabled: have.has(m.model), onchange: e => { e.target.checked ? chosen.add(m.model) : chosen.delete(m.model); sync(); } }),
      h("span", { class: "grow" }, h("span", null, m.label), m.label !== m.model ? h("span", { class: "tiny muted" }, ` ${m.model}`) : null),
      h("span", { class: "tiny muted" }, have.has(m.model) ? "added" : m.context_window ? `${int(m.context_window)} tokens` : ""))));
    count.textContent = hit.length > 200 ? `The first 200 of ${int(hit.length)}. Search to see the others.` : q && !hit.length ? "No model has this in its name." : "";
  };
  const add = async () => {
    error.hidden = true;
    const typed = name.value.trim(), size = numberOf(ctx);
    if (typed && Number.isNaN(size)) { tell(error, "The context length must be a whole number."); ctx.focus(); return; }
    const jobs = [...chosen].map(model => ({ model }));
    if (typed && !chosen.has(typed)) jobs.push({ model: typed, ...(size ? { context_window: size } : {}) });
    let last = null;
    for (const [i, body] of jobs.entries()) {
      if (jobs.length > 1) go.textContent = `Adding ${i + 1} of ${jobs.length}`;
      try { last = await api(`${API}/providers/${enc(pid)}/models`, { body }); }
      catch (e) { tell(error, e); await load(); sync(); return; }
      chosen.delete(body.model);
      have.add(body.model);
    }
    d.close();
    const first = last && last.models.find(m => m.model === jobs[0].model);
    await load(first ? `[data-at="${CSS.escape(`test:${first.id}`)}"]` : "");
    toast(jobs.length === 1 ? "The model is added. Test it before a robot uses it." : `${plural(jobs.length, "model")} are added. Test them before a robot uses them.`, "success", 7000);
  };
  const byHand = [field("Model name", name, "Exactly as the provider writes it."), field("Context length in tokens", ctx, "How much text it holds at once. The provider's page for the model has it.")];
  if (list.length) fillRows();
  d.show(form(add, head,
    problem ? h("div", { class: "banner warn", role: "alert" }, h("div", null, problem)) : null,
    !list.length && !problem ? noneYet(p.kind) : null,
    list.length ? [list.length > 8 ? h("div", { class: "field" }, search) : null, rows, count] : problem ? null : h("p", { class: "small" }, `${p.label} has no model to choose from. Type a model's name.`),
    list.length ? h("details", { class: "hcbc-quiet" }, h("summary", null, "Type a model's name instead"), byHand) : byHand,
    error, foot(h("button", { class: "btn ghost", type: "button", onclick: () => d.close() }, fresh ? "Later" : "Cancel"),
      problem ? h("button", { class: "btn", type: "button", onclick: () => models(d, pid, fresh, refused) }, "Ask again") : null, go)));
  sync();
}

function editProvider(p, first = "") {
  const d = dialog(`Edit ${p.label}`), error = alertBox(), preset = V.presets.find(k => k.kind === p.kind) || {};
  const label = h("input", { type: "text", value: p.label, maxlength: 60, autocomplete: "off" });
  const url = h("input", { type: "text", inputmode: "url", value: p.base_url, autocomplete: "off", spellcheck: "false" });
  const key = h("input", { type: "password", autocomplete: "off", spellcheck: "false", placeholder: p.key_set ? "Saved. Paste a new one to replace it." : "" });
  const limit = h("input", { type: "number", min: 0, step: "any", value: p.daily_usd_limit ?? "", inputmode: "decimal" });
  const calls = h("input", { type: "number", min: 1, max: 64, step: 1, value: p.max_parallel });
  let drop = false;
  const save = async () => {
    error.hidden = true;
    const usd = numberOf(limit), n = numberOf(calls);
    if (Number.isNaN(usd)) { tell(error, "The daily limit must be a number, or empty for no limit."); limit.focus(); return; }
    const body = {};
    if (label.value.trim() !== p.label) body.label = label.value.trim();
    if (url.value.trim() !== p.base_url) body.base_url = url.value.trim();
    if (key.value.trim()) body.key = key.value.trim(); else if (drop) body.key = "";
    if (usd !== p.daily_usd_limit) body.daily_usd_limit = usd;
    if (n !== p.max_parallel) body.max_parallel = n;
    if (Object.keys(body).length) {
      try { await api(`${API}/providers/${enc(p.id)}`, { method: "PATCH", body }); } catch (e) { tell(error, e); return; }
      key.value = "";
      toast("Saved", "success");
    }
    d.close();
    await load(`[data-at="${CSS.escape(`edit:${p.id}`)}"]`);
  };
  const link = safeUrl(preset.key_url);
  d.show(form(save, h("h2", null, `Edit ${p.label}`), field("Name", label), field("Address", url),
    preset.key === "none" && !p.key_set ? null : field("Key", key, ["The saved key is never shown. ", link ? h("a", { href: link, target: "_blank", rel: "noopener noreferrer" }, "Make a new one ↗") : null]),
    preset.key !== "required" && p.key_set ? sw("Remove the saved key", false, v => { drop = v; key.disabled = v; }) : null,
    h("div", { class: "grid g2 hcbc-pair" },
      LOCAL.has(p.kind) ? null : field("Daily limit in dollars", limit, "Robots stop using this provider for the day when it is reached. Empty: no limit."),
      field("Calls at once", calls, "More makes several robots faster, if the provider allows it.")),
    error, foot(h("button", { class: "btn ghost", type: "button", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Save"))));
  if (first === "limit") limit.focus({ preventScroll: true });
}

function editModel(p, m, first = "") {
  const d = dialog(`Edit ${m.label}`), error = alertBox(), local = FREE(p), pr = m.prices || {};
  const money = v => h("input", { type: "number", min: 0, step: "any", value: v ?? "", inputmode: "decimal" });
  const label = h("input", { type: "text", value: m.label, maxlength: 60, autocomplete: "off" });
  const ctx = h("input", { type: "number", min: 1000, step: 1, value: m.context_window ?? "", inputmode: "numeric" });
  const miss = money(pr.miss), out = money(pr.out), hit = money(pr.hit);
  let patch = m.apply_patch;
  const save = async () => {
    error.hidden = true;
    const body = { model: m.model, label: label.value.trim() || m.model, apply_patch: patch }, size = numberOf(ctx);
    if (Number.isNaN(size)) { tell(error, "The context length must be a whole number."); ctx.focus(); return; }
    if (size !== null) body.context_window = size;
    if (!local) {
      const [a, b, c] = [miss, out, hit].map(numberOf);
      if ([a, b, c].some(Number.isNaN)) { tell(error, "A price must be a number of dollars per 1M tokens."); return; }
      if ((a === null) !== (b === null)) { tell(error, "Enter both the input and the output price, or neither."); return; }
      body.prices = a === null ? null : { miss: a, out: b, ...(c === null ? {} : { hit: c }) };
    }
    try { await api(`${API}/providers/${enc(p.id)}/models`, { body }); } catch (e) { tell(error, e); return; }
    toast("Saved", "success");
    d.close();
    await load(`[data-at="${CSS.escape(`medit:${m.id}`)}"]`);
  };
  d.show(form(save, h("h2", null, `Edit ${m.label}`), h("p", { class: "tiny muted hcbc-url" }, m.model),
    h("div", { class: "grid g2 hcbc-pair" }, field("Name in your lists", label),
      field("Context length in tokens", ctx, "How much text it holds at once. A robot needs 64,000 or more.")),
    local ? null : h("fieldset", { class: "hcbc-prices" }, h("legend", null, "Prices in dollars per 1M tokens"),
      h("div", { class: "grid g3 hcbc-pair" }, field("Input", miss), field("Output", out), field("Cached input", hit, "Empty: as input."))),
    sw("The model writes Codex's patches well", patch, v => { patch = v; }),
    h("div", { class: "hint" }, "Off: robots change files with ordinary commands. That is slower, but every model can do it."),
    error, foot(h("button", { class: "btn ghost", type: "button", onclick: () => d.close() }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Save"))));
  if (first === "price") miss.focus({ preventScroll: true });
}

/** Ask, then remove. The backend refuses (409) while something uses it and says what: then it is asked once more. */
function remove(title, text, path, done, back) {
  const d = dialog(title);
  const ask = (words, force) => {
    const error = alertBox();
    d.show(h("h2", null, title), h("p", { class: force ? "" : "dim" }, words), error, foot(
      h("button", { class: "btn ghost", autofocus: true, onclick: () => d.close() }, "Cancel"),
      h("button", { class: "btn danger", onclick: press(async () => {
        try { await api(path + (force ? `${path.includes("?") ? "&" : "?"}force=1` : ""), { method: "DELETE" }); }
        catch (e) { if (e.status === 409 && !force) ask(wordsOf(e), true); else tell(error, e); return; }
        d.close();
        toast(done, "success");
        await load(back);
        loadState();
      }) }, force ? "Remove anyway" : "Remove")));
  };
  ask(text, false);
}

const removeProvider = p => remove(`Remove ${p.label}?`,
  p.plan ? "Its models are taken off this computer, and this app is signed out of ChatGPT. Your plan stays as it is." : `${p.models.length ? `Its ${plural(p.models.length, "model")} and its` : "Its"} key are taken off this computer. Your account at the provider stays, and so does the key there.`,
  `${API}/providers/${enc(p.id)}`, `${p.label} is removed`, "[data-at]");
const removeModel = (p, m) => remove(`Remove ${m.label}?`, `It is taken off your list. ${p.label} and its other models stay.`,
  `${API}/providers/${enc(p.id)}/models?model=${enc(m.id)}`, `${m.label} is removed`, `[data-at="${CSS.escape(`more:${p.id}`)}"]`);

// ---- the test --------------------------------------------------------------------------------------------------------

/** What to do about a failed check, with the commands to copy. */
const howTo = steps => h("div", { class: "hcbc-howto small" }, steps.map(s => h("div", null, h("div", null, s.words),
  s.copy ? h("div", { class: "hcbc-cmd" }, h("pre", null, s.copy), copyButton("Copy", "Copy this text", () => s.copy, { cls: "btn sm" })) : null)));

/** One of the test's checks: running (no `c`), passed or failed, with what helps. */
export const checkRow = (title, c) => h("li", { class: c ? (c.ok ? "ok" : "bad") : "run" }, h("span", { class: "hcbc-mark", "aria-hidden": "true" }, c ? (c.ok ? "✓" : "✕") : spinner()),
  h("div", { class: "grow" }, h("b", null, title), c ? h("div", { class: "small dim" }, c.words) : null, c && !c.ok && c.steps && c.steps.length ? howTo(c.steps) : null),
  c && c.ms ? h("span", { class: "tiny muted" }, c.ms < 1000 ? "under 1 s" : `${Math.round(c.ms / 1000)} s`) : null);

/** Four checks, asked in one call. `past`: show a finished test instead of making a new one. */
function testDialog(mid, past = null) {
  const hit = find(mid);
  if (!hit) return;
  const { p, m } = hit, local = LOCAL.has(p.kind);
  let timer = 0;
  const d = dialog(`Test ${m.label}`, { onClose: () => clearInterval(timer) });
  const show = r => {
    const byKey = Object.fromEntries(r.checks.map(c => [c.key, c])), can = ROLES.filter(([k]) => r.roles[k]);
    const verdict = can.length === 2 ? "This model can run robots and be the supervisor." : can.length ? `This model can only be used for: ${can[0][1]}.` : "Robots cannot use this model.";
    const take = ([role, title]) => V.roles[role] === mid ? h("span", { class: "small muted" }, `${title}: in use`)
      : h("button", { class: "btn", onclick: press(async () => {
        const got = await api(`${API}/roles`, { body: { [role]: mid } });
        V.roles = got.roles;
        toast("Saved. It is used from the next run.", "success");
        show(r);
        paint();
      }) }, role === "robot" ? "Use it for robots" : "Use it as supervisor");
    d.show(h("h2", null, `Test of ${m.label}`), h("ol", { class: "hcbc-steps" }, CHECKS.map(([k, t]) => byKey[k] ? checkRow(t, byKey[k]) : null)),
      h("p", { class: "hcbc-verdict " + (can.length === 2 ? "pos" : can.length ? "gold" : "neg"), role: "status" }, verdict),
      can.length ? h("div", { class: "row" }, can.map(take)) : null,
      foot(can.length === 2 ? [h("button", { class: "btn ghost", onclick: () => run() }, "Test again"), h("button", { class: "btn primary", autofocus: true, onclick: () => d.close() }, "Close")]
        : [h("button", { class: "btn ghost", onclick: () => d.close() }, "Close"), h("button", { class: "btn primary", autofocus: true, onclick: () => run() }, "Test again")]));
  };
  const run = async () => {
    const t0 = Date.now(), clock = h("span", { class: "tiny muted" }, "0 s");
    clearInterval(timer);
    timer = setInterval(() => { clock.textContent = `${Math.round((Date.now() - t0) / 1000)} s`; }, 1000);
    d.show(h("h2", null, `Testing ${m.label}`), h("p", { class: "small dim" }, local ? "Four short questions. A model on your own computer can take a few minutes, longest the first time."
      : `Four short questions. This usually takes under a minute. They count like any other call to ${p.label}.`),
      h("ol", { class: "hcbc-steps", "aria-busy": "true" }, CHECKS.map(([, t]) => checkRow(t))), h("div", { class: "row", role: "status" }, clock),
      foot(h("button", { class: "btn ghost", tip: "The test goes on. Its result appears beside the model.", onclick: () => d.close() }, "Close")));
    let r = null, problem = "";
    try { r = await api(`${API}/test`, { body: { id: mid } }); } catch (e) { problem = wordsOf(e); }
    clearInterval(timer);
    if (P && !stale(P.nav)) await load();
    if (!d.open()) { toast(problem || `${m.label}: ${r.ok ? "the test passed." : "the test found problems. Open its result to see them."}`, problem ? "error" : r.ok ? "success" : "warn", 9000); return; }
    if (r) show(r);
    else d.show(h("h2", null, `Test of ${m.label}`), h("div", { class: "banner error", role: "alert" }, h("div", null, problem)),
      foot(h("button", { class: "btn ghost", onclick: () => d.close() }, "Close"), h("button", { class: "btn primary", onclick: () => run() }, "Try again")));
  };
  if (past) show(past); else run();
}
