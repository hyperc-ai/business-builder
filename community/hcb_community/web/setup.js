// The steps to the member's own models (#/setup): choose (a ChatGPT plan, a Claude plan, a DeepSeek key, or another way),
// connect, check, ready. The first-run page and the Models page lead here. Signing in is plans.js's, other providers are
// added in models.js's dialogs, and every call is one those pages make as well. A key goes one way, as in models.js.
import { api, h, onLeave, safeUrl } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";
import * as models from "./models.js";
import { CHECKS, alertBox, capsAgain, checkRow, field, form, numberOf, tell } from "./models.js";
import { chatgptBox, claudeBox } from "./plans.js";
import { S, fact, keep, left_out, loadState, needsSecond, press, put, spinner, takeNext, whileHere, wordsOf } from "./shared.js";

const API = "community/models";
const STEPS = [["choose", "Choose"], ["connect", "Connect"], ["check", "Check"], ["ready", "Ready"]];
const PLAN_FIRST = "gpt-6.2-sol";                     // as chatgpt.py's MODEL
const FIRST = "deepseek-flash";                     // the DeepSeek model HyperC's own robots start with
const SECOND = "hcbc.second";                       // in the browser's memory of this tab: the steps are at the second model
const enc = encodeURIComponent;
const agents = () => (S.state && S.state.agents) || {};
const chat = () => (S.state && S.state.chatgpt) || {};
const firstRun = () => !(S.state && S.state.welcome && S.state.welcome.done);

// step; way: "chatgpt" | "claude" | "deepseek" | "other"; claude: robots run in Claude Code, and this is about the second
// model; model: the one being checked; had: the models before a dialog of the Models page was opened; turn: counts the
// steps shown, so an answer that comes after the member went on (here()) moves nothing
let W = null, box = null;

const inClaude = () => agents().robots === "claude";
const chatToo = () => !left_out("business_chat");
const THEY = () => (chatToo() ? "The supervisor and the Business chat" : "The supervisor");
const claudeReady = () => !!(agents().claude || {}).ready;

function started() {
  let kept = false;
  try { kept = !!sessionStorage.getItem(SECOND); } catch { /* no storage */ }
  const claude = inClaude() && claudeReady() && (needsSecond() || kept), waiting = chat().state === "waiting";
  return { step: waiting ? "connect" : claude ? "second" : "choose", way: waiting ? "chatgpt" : "", claude, model: "", result: null, problem: "", had: null, busy: false, turn: 0 };
}

/** Whether the page is still where it is now, for asking after an answer came. */
function here() {
  const w = W, turn = w.turn;
  return () => w === W && w.turn === turn && box.isConnected;
}

/** What went wrong in a step, said below it, when the member is still there. */
const trouble = still => e => { if (still()) { W.problem = wordsOf(e); W.busy = false; paint(); } };

export function draw(page) {
  box = h("div", { class: "hcbc-front-box" });
  put(page, box);
  W = null;
  const follow = () => {
    if (!W) {
      if (!S.state && S.error) {
        put(box, h("div", { class: "banner error", role: "alert" }, h("div", null, S.error)), h("button", { class: "btn", type: "button", onclick: press(() => loadState()) }, "Try again"));
        return;
      }
      if (!S.state) { put(box, h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Looking at this computer"))); return; }
      W = started();
      paint();
    }
    news().catch(trouble(here()));
  };
  whileHere(follow);
  onLeave(() => keep(sessionStorage, SECOND, null));
  follow();
}

/** Something changed in the app: the step that waited for it goes on by itself. */
async function news() {
  const w = W;
  if (!w || w.busy || !S.state) return;
  const still = here();
  if (w.had && w.step !== "check" && S.state.own_models > w.had.size) {
    w.busy = true;
    const mid = (await api(API)).providers.flatMap(p => p.models).map(m => m.id).find(id => !w.had.has(id));
    if (!still()) return;
    w.busy = false;
    w.had = null;
    if (mid) { w.way = "other"; check(mid); }
    return;
  }
  if (w.step !== "connect") return;
  if (w.way === "chatgpt" && chat().state === "on") {
    w.busy = true;
    const mid = await planModel();
    if (still()) check(mid);
    return;
  }
  const c = agents().claude || {};
  // (a key of the Claude Console is billed per use: that one is taken only when the member says so)
  if (w.way === "claude" && c.ready && (c.via === "plan" || inClaude())) {
    w.busy = true;
    if (!inClaude()) await api("agents/use", { body: { runtime: "claude" } });
    await loadState();
    if (still()) go(needsSecond() ? "second" : "ready", { claude: true });
  }
}

/** The plan's model that a role has now, else the plan's first. A plan whose models were all taken away gets one again. */
async function planModel() {
  const v = await api(API), p = v.providers.find(x => x.kind === "chatgpt"), last = chat().model;
  const mid = inUse(v, p) || (!p || p.models.some(m => m.id === last) ? last : "");
  if (mid || !p) return mid;
  const list = (await api(`${API}/providers/${enc(p.id)}/discover`, { body: {} })).models;
  if (!list.length) throw new Error("OpenAI lists no model for your plan.");
  const model = (list.find(m => m.model === PLAN_FIRST) || list[0]).model;
  return (await api(`${API}/providers/${enc(p.id)}/models`, { body: { model } })).models.find(m => m.model === model).id;
}

/** The provider's model that the member's robots or supervisor use now: going through the steps again keeps it. */
const inUse = (v, p) => [W.claude ? v.roles.small : v.roles.robot, v.roles.small].find(mid => mid && p && p.models.some(m => m.id === mid)) || "";

function go(step, more = {}) {
  Object.assign(W, { problem: "", result: null, had: null, busy: false }, more, { step, turn: W.turn + 1 });
  paint();
  news().catch(trouble(here()));
}

/** The page of the step. Drawn only when the step changes: what is typed stays. */
function paint() {
  keep(sessionStorage, SECOND, W.claude && W.step !== "ready" ? "1" : null);
  const at = W.step === "second" ? "choose" : W.step, n = STEPS.findIndex(([k]) => k === at);
  const head = h("h1", null, W.claude && W.step !== "ready" ? "A second model" : "Set up your own models");
  const now = h("section", { class: "card", "aria-label": "This step" }, { choose, second, connect, check: checking, ready }[W.step]());
  put(box, head, h("ol", { class: "hcbc-way", "aria-label": "Steps" }, STEPS.map(([k, name], i) => h("li", { class: i < n ? "done" : i === n ? "on" : "", "aria-current": i === n ? "step" : null }, name))),
    now,
    W.problem && W.step !== "check" ? h("div", { class: "banner error", role: "alert" }, h("div", null, W.problem)) : null);
  const title = now.querySelector("h2");                            // (it says what is new; the page's own title stays the same)
  title.tabIndex = -1;
  if (box.isConnected && !now.contains(document.activeElement)) title.focus({ preventScroll: true });
}

// ---- choose -------------------------------------------------------------------------------------------------------------

const way = (key, name, words, note) => h("button", { class: "hcbc-kind", type: "button", "data-way": key, onclick: () => go("connect", { way: key }) },
  h("b", null, name), h("span", { class: "tiny" }, words), note ? h("span", { class: "chip hcbc-use" }, note) : null);
const CHATGPT = () => way("chatgpt", "ChatGPT plan", "Sign in on OpenAI's page. What robots do counts toward your plan's limits. No key is needed.", chat().state === "on" ? "Connected" : "");
const CLAUDE = () => (left_out("claude") ? null : way("claude", "Claude plan", "Robots run in Claude Code, Anthropic's own program. You sign in there.", claudeReady() ? "Connected" : ""));
const DEEPSEEK = () => way("deepseek", "DeepSeek", "Paste a key of your DeepSeek account. DeepSeek bills you for what you use.");
const other = () => h("button", { class: "btn", type: "button", tip: "OpenAI, Anthropic or OpenRouter with a key, or Ollama, LM Studio or vLLM", onclick: press(async () => {
  W.had = new Set((await api(API)).providers.flatMap(p => p.models).map(m => m.id));
  await models.addHere();
}) }, "Another provider, or a model on this computer");

/** A provider that was added here and has no model yet: its models can still be chosen. */
function unfinished() {
  const el = h("div", null);
  const look = async () => {
    const left = (await api(API)).providers.filter(p => !p.plan && p.kind !== "deepseek" && !p.models.length);
    put(el, left.map(p => h("div", { class: "banner info" }, h("div", { class: "grow" }, h("b", null, `${p.label} is saved. `), "It has no model yet."),
      h("button", { class: "btn sm", type: "button", onclick: press(async () => { W.had = new Set((await api(API)).providers.flatMap(x => x.models).map(m => m.id)); await models.modelsHere(p.id); }) }, "Choose its models"))));
  };
  const again = () => look().catch(() => {});                       // (the steps go on without it)
  again();
  const dialogs = document.getElementById("overlay"), closed = new MutationObserver(() => {
    if (!el.isConnected) closed.disconnect(); else if (!dialogs.querySelector(".modal")) again();
  });
  if (dialogs) closed.observe(dialogs, { childList: true });
  return el;
}
const scorer = () => ((S.state || {}).engine || {}).in_force === "local" ? `${S.state.engine.local.model} scores the menus on this computer.` : "";

function choose() {
  return [h("h2", null, "What should your robots think with?"),
    h("p", { class: "small dim" }, "This model writes the programs that collect data, the menus and their inputs. ", scorer()),
    h("div", { class: "hcbc-kinds" }, CHATGPT(), CLAUDE(), DEEPSEEK()), unfinished(),
    h("div", { class: "mfoot" }, h("a", { class: "btn ghost", href: firstRun() ? "#/welcome" : "#/models" }, "Back"), h("span", { class: "grow" }), other())];
}

function second() {
  return [h("h2", null, "Robots run in Claude Code"),
    h("p", { class: "small dim" }, chatToo() ? "The Business chat and the short calls between the robots' steps (the supervisor) cannot use Claude Code. They need one more model."
      : "The short calls between the robots' steps (the supervisor) cannot use Claude Code. They need one more model."),
    h("div", { class: "hcbc-kinds" }, CHATGPT(), DEEPSEEK()), unfinished(),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", type: "button", tip: `${THEY()} ${chatToo() ? "wait" : "waits"} until you choose a second model`, onclick: () => go("ready") }, "Not now"), h("span", { class: "grow" }), other())];
}

// ---- connect ------------------------------------------------------------------------------------------------------------

const back = () => h("button", { class: "btn ghost", type: "button", onclick: () => go(W.claude ? "second" : "choose") }, "Back");

function connect() {
  if (W.way === "deepseek") return deepseek();
  return [h("h2", null, W.way === "claude" ? "Connect your Claude plan" : "Connect your ChatGPT plan"),
    W.way === "claude" ? claudeBox() : chatgptBox(), h("div", { class: "mfoot" }, back())];
}

/** The key, then the model. A key that DeepSeek does not take leaves nothing behind. */
function deepseek() {
  const still = here(), el = h("div", null, h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Reading your models")));
  let v, made = false;                                             // made: here, and DeepSeek has not yet taken its key
  const start = async () => {
    v = await api(API);
    ask(v.providers.find(p => p.kind === "deepseek"), v.presets.find(k => k.kind === "deepseek"));
  };
  const ask = (p, k) => {
    const error = alertBox(), key = h("input", { type: "password", autocomplete: "off", spellcheck: "false" });
    const limit = h("input", { type: "number", min: 0, step: "any", inputmode: "decimal", value: p && p.daily_usd_limit !== null ? p.daily_usd_limit : "" });
    const link = safeUrl(k.key_url);
    const save = async () => {
      error.hidden = true;
      const most = numberOf(limit), typed = key.value.trim();
      if (Number.isNaN(most) || most < 0) { tell(error, "The daily limit must be a number of dollars."); limit.focus(); return; }
      if (!typed && !(p && p.key_set)) { tell(error, "Paste your DeepSeek key first."); key.focus(); return; }
      let list;
      try {
        if (!p) { p = await api(`${API}/providers`, { body: { kind: "deepseek", label: k.label, base_url: null, key: typed } }); made = true; }
        // (a new key is tried before it takes the saved one's place)
        list = (await api(`${API}/providers/${enc(p.id)}/discover`, { body: typed ? { key: typed } : {} })).models;
        if (!still()) return;
        const patch = { ...(typed ? { key: typed } : {}), ...(most !== p.daily_usd_limit ? { daily_usd_limit: most } : {}) };
        if (Object.keys(patch).length) p = await api(`${API}/providers/${enc(p.id)}`, { method: "PATCH", body: patch });
        made = false;
      } catch (e) {
        const wrong = (e.body || {}).code === "wrong_key";
        if (made && wrong) { await api(`${API}/providers/${enc(p.id)}`, { method: "DELETE" }); p = null; made = false; }
        tell(error, wrong ? "DeepSeek did not accept this key. Paste it again." : e);
        if (wrong) key.focus();
        return;
      }
      key.value = "";
      if (!still()) return;
      if (list.length > 1) pick(p, list); else await take(p, list.length ? list[0].model : FIRST, error);
    };
    put(el, form(save, h("p", { class: "small dim" }, k.note),
      field(p && p.key_set ? "Key (saved: leave it empty to keep it)" : "Key", key, ["It is kept encrypted on this computer and sent only to DeepSeek. ",
        link ? h("a", { href: link, target: "_blank", rel: "noopener noreferrer" }, "Make a key ↗") : null]),
      field("Daily limit in dollars", limit, "Robots stop using DeepSeek for the day when it is reached. Empty: no limit."),
      error, h("div", { class: "mfoot" }, back(), h("button", { class: "btn primary", type: "submit" }, "Continue"))));
    if (el.isConnected) key.focus({ preventScroll: true });
  };
  const pick = (p, list) => {
    const now = (p.models.find(m => m.id === inUse(v, p)) || {}).model;
    const first = (list.find(m => m.model === now) || list.find(m => m.model === FIRST) || list[0]).model, error = alertBox();
    const sel = h("select", null, list.map(m => h("option", { value: m.model, selected: m.model === first || null }, m.label)));
    put(el, form(() => take(p, sel.value, error), h("p", { class: "small pos", role: "status" }, "DeepSeek accepted the key."),
      field("Model", sel, W.claude ? `${THEY()} ${chatToo() ? "use" : "uses"} it. Robots stay in Claude Code.` : "Robots and the supervisor think with it. You can change it on the Models page."),
      error, h("div", { class: "mfoot" }, back(), h("button", { class: "btn primary", type: "submit" }, "Continue"))));
    sel.focus({ preventScroll: true });
  };
  const take = async (p, model, error) => {
    try {
      if (!p.models.some(m => m.model === model)) p = await api(`${API}/providers/${enc(p.id)}/models`, { body: { model } });
    } catch (e) {
      tell(error, (e.body || {}).code === "no_price" ? `The app does not know what ${model} costs, so it cannot keep the daily limit. Choose another model, or go back and empty the limit.` : e);
      return;
    }
    if (still()) check(p.models.find(m => m.model === model).id);
  };
  start().catch(e => put(el, h("div", { class: "banner error", role: "alert" }, h("div", null, wordsOf(e))), h("div", { class: "mfoot" }, back())));
  return [h("h2", null, "Connect DeepSeek"), el];
}

// ---- check --------------------------------------------------------------------------------------------------------------

async function check(mid) {
  const w = W;
  Object.assign(w, { step: "check", model: mid, result: null, problem: "", had: null, busy: true, turn: w.turn + 1 });
  const still = here();
  paint();
  try {
    const r = await api(`${API}/test`, { body: { id: mid } });
    if (!still()) return;                       // (left meanwhile: nothing is chosen behind the member's back)
    w.result = r;
    if (r.roles.robot && r.roles.small) {
      await use(mid);
      w.step = "ready";
    } else await loadState();                                      // (a sign-in that has ended: the step before asks for it again)
  } catch (e) { w.problem = wordsOf(e); }
  if (!still()) return;
  w.busy = false;
  paint();
}

/** Robots and the supervisor think with it from the next run. In Claude Code the robots stay where they are. */
async function use(mid) {
  // (the app's older switch, a DeepSeek key in Settings, goes before the models here, and the app takes none while it is on)
  const older = S.state.signed_in && ((app.G.boot || {}).capabilities || {}).llm_provider === "byok";
  if (older) await api("settings", { body: { llm_provider: "hub" } });
  try { await api(`${API}/roles`, { body: { robot: mid, small: mid } }); }
  catch (e) {
    if (older) await api("settings", { body: { llm_provider: "byok" } }).catch(() => {});       // (else robots would run on HyperC's models)
    throw e;
  }
  if (!W.claude && agents().robots && agents().robots !== "hyperc") await api("agents/use", { body: { runtime: "hyperc" } });
  await capsAgain();
  await loadState();
}

function checking() {
  const r = W.result, lost = W.problem || r && !r.reached, by = r ? Object.fromEntries(r.checks.map(c => [c.key, c])) : {}, stopped = r || W.problem;
  return [h("h2", null, stopped ? "The check found a problem" : "Checking the model"),
    h("p", { class: "small dim" }, lost ? "The model could not be checked. Try it again, or go back and choose another way."
      : stopped ? "Robots do not work with this model until it passes. You can check it again, or go back and choose another way." : "Four short questions show whether it can do the work. This usually takes under a minute. On your own computer it can take a few."),
    W.problem ? h("div", { class: "banner error", role: "alert" }, h("div", null, W.problem))
      : h("ol", { class: "hcbc-steps", "aria-busy": r ? null : "true" }, CHECKS.map(([k, t]) => (!r || by[k] ? checkRow(t, by[k]) : null))),
    h("div", { class: "mfoot" }, back(), stopped ? [h("a", { class: "btn ghost", href: "#/models" }, "Open Models"),
      h("button", { class: "btn primary", type: "button", onclick: () => check(W.model) }, "Check again")] : null)];
}

// ---- ready --------------------------------------------------------------------------------------------------------------

function ready() {
  const el = h("div", null, h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Reading your models")));
  const e = (S.state || {}).engine || {}, c = agents().claude || {}, head = h("h2", { "aria-live": "polite" }, "Your robots"), byok = ((app.G.boot || {}).capabilities || {}).llm_provider === "byok";
  const say = v => {
    const name = mid => { for (const p of v.providers) for (const m of p.models) if (m.id === mid) return `${m.label}, ${p.plan ? "on your ChatGPT plan" : `from ${p.label}`}`; return ""; };
    const mine = name(v.roles.small), robot = name(v.roles.robot);
    const waits = v.waits || {}, missing = needsSecond() || mine && waits.small;
    const choice = (words, more) => h("div", { class: "row" }, h("button", { class: "btn sm", type: "button", onclick: () => go(...more) }, words));
    head.textContent = !(inClaude() ? c.ready : robot && !waits.robot) ? "Your robots cannot start yet" : missing ? "One thing is still missing" : "Your robots can start";
    put(el, inClaude() && !c.ready ? fact("warn", "Robots are set to Claude Code, which is not ready", c.reason || "It is not installed, or you are not signed in.",
      choice("Connect Claude", ["connect", { way: "claude", claude: false }]))
      : inClaude() ? fact("good", "Robots run in Claude Code", c.via === "key" ? "Anthropic bills your Claude Console key per use." : "They use the newest Sonnet of your Claude plan.")
      : robot && waits.robot ? fact("warn", "Robots wait", `${robot}: ${waits.robot}`, choice("Choose another", ["choose", { way: "" }]))
      : robot ? fact("good", "Robots", robot) : fact("warn", "Robots have no model yet", "Go back and choose one."),
    mine && waits.small ? fact("warn", `${THEY()} ${chatToo() ? "wait" : "waits"}`, `${mine}: ${waits.small}`, choice("Choose another", [inClaude() ? "second" : "choose", { way: "", claude: inClaude() }]))
      : mine ? fact("good", THEY(), mine)
      : needsSecond() ? fact("warn", `${THEY()} ${chatToo() ? "have" : "has"} no model yet`, "A second model is needed, because Claude Code runs only the robots.", choice("Choose one", ["second", { way: "", claude: true }]))
      : inClaude() && S.state.signed_in && !byok ? fact("warn", "The supervisor uses HyperC's model", `HyperC charges it to your account. ${chatToo() ? "The Business chat uses that model only when you allow it. " : ""}You can choose a model of your own.`,
        choice("Choose one", ["second", { way: "", claude: true }])) : null,
    e.in_force === "local" && !["ready", "working"].includes(e.local.state) ? fact("bad", `${e.local.model} cannot score the menus now`, e.local.words, h("div", { class: "row" }, h("a", { class: "btn sm", href: "#/settings" }, "Open Settings")))
      : e.in_force === "local" ? fact("good", `${e.local.model} scores the menus`, "Your models write the programs, the menus and their inputs. Then this computer scores each menu. It is free, and a fit sends no table to anyone.")
      : e.in_force === "hyperc" ? fact("good", "P34 at HyperC scores the menus", "You chose it. Each fit is charged to your account. You can change it in Settings.") : null);
  };
  api(API).then(say, err => put(el, h("div", { class: "banner error", role: "alert" }, h("div", null, wordsOf(err)))));
  return [head, el,
    h("div", { class: "mfoot" }, h("a", { class: "btn ghost", href: "#/setup", onclick: ev => { ev.preventDefault(); go("choose", { way: "", claude: false }); } }, "Choose again"),
      firstRun() ? h("a", { class: "btn primary", href: "#/welcome" }, "Continue")
        : [h("a", { class: "btn", href: "#/models" }, "Open Models"), h("button", { class: "btn primary", type: "button", onclick: () => { location.hash = takeNext() || "#/"; } }, "Open Business Builder")])];
}
