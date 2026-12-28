// The member's ChatGPT or Claude plan. section(): the first-run page's two ways to a model, equal, each with its one next
// step; the member's own ones are set up in setup.js. card(): the two plans on Settings. chatgptBox(), claudeBox(): one alone, on the Models page and in setup.js. RULES and PARTS: what is put
// right on the app's own pages (as in fixes.js). ChatGPT is signed in to on OpenAI's page (chatgpt.py), Claude in
// Anthropic's own program, in the app's terminal (agents_own.py).
import { api, h, toast, copyButton, onLeave, safeUrl } from "../../static/js/core.js";
import { openTerminal } from "../../static/js/terminal.js";
import * as app from "../../static/js/app.js";
import { S, left_out, loadState, press, put, restart, spinner, whileHere } from "./shared.js";
import { openSignIn, waiting } from "./signin.js";

const POLL_MS = 1500;
const TERMS = "https://www.anthropic.com/legal/consumer-terms", ABOUT = "https://code.claude.com/docs/en/legal-and-compliance";
const away = (href, words) => h("a", { href, target: "_blank", rel: "noopener noreferrer" }, words, " ↗");
const caps = () => (app.G.boot || {}).capabilities || {};
const chip = words => h("span", { class: "chip hcbc-use" }, words);
const chat = () => (S.state && S.state.chatgpt) || {};
const agents = () => (S.state && S.state.agents) || {};
/** Who works now: "claude", another agent's id, or the id of the model HyperC's robot thinks with. */
const works = () => (agents().robots && agents().robots !== "hyperc" ? agents().robots : agents().model || "");

const AGENTS = ["claude", "codex", "grok"];

/** Which robots work from now on: a model for HyperC's robot, or an agent of the member's own. */
async function use(what) {
  if (what.model) await api("community/models/roles", { body: { robot: what.model, small: what.model } });
  if (what.agent || agents().robots !== "hyperc") await api("agents/use", { body: { runtime: what.agent || "hyperc" } });
  await loadState();
  toast("Saved. It is used from the next run.", "success");
}

/** One choice: its name, what it means, what stands below, and its buttons. */
const row = (key, name, words, below, ...buttons) => h("li", { "data-choice": key }, h("div", { class: "grow" },
  h("div", { class: "hcbc-name" }, h("b", null, name)), h("div", { class: "small dim" }, words), below), h("div", { class: "row" }, buttons));

// ---- ChatGPT -----------------------------------------------------------------------------------------------------------

let page = "";                                    // the address of OpenAI's page, while it is waited for

const signIn = (body = {}) => press(async () => {
  page = safeUrl((await api("community/chatgpt/signin", { body })).url) || "";
  if (page) window.open(page, "_blank", "noopener");
  await loadState();
});
const withChatGPT = (body, words = "Continue with ChatGPT") => h("button", { class: "btn", type: "button", "data-at": "chatgpt:go", "data-oai-siwc-button": "",
  tip: "Open OpenAI's page in your browser. You allow this app there.", onclick: signIn(body) }, words);
const usage = (words = "Manage usage") => h("a", { class: "btn sm", href: safeUrl(chat().usage) || "https://chatgpt.com/settings/usage", target: "_blank", rel: "noopener noreferrer",
  tip: "See and change your plan's usage on chatgpt.com" }, words, " ↗");
const plansUse = "What robots do counts toward your ChatGPT plan's limits, together with your own chats. HyperC charges nothing for it.";

async function leaveChatGPT() {
  const r = await api("community/chatgpt/signout", { body: {} });
  page = "";
  await loadState();
  toast(r.words, r.revoked ? "success" : "warn", 9000);
}

function chatgpt() {
  const c = chat(), failed = c.failed && c.words ? h("p", { class: "small neg", role: "alert" }, c.words) : null;
  const name = "ChatGPT plan";
  if (c.state === "waiting") return row("chatgpt", name, null, h("div", null,
    h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("div", null, h("b", null, "Waiting for you to sign in"), h("div", { class: "small dim" }, c.words))),
    page ? h("div", { class: "small dim hcbc-noopen" }, h("span", null, "No page opened? Copy the address into your browser."),
      copyButton("Copy the address", "Copy the address of OpenAI's sign-in page", () => page, { cls: "btn sm", done: "Copied. Paste it into your browser." })) : null),
  h("button", { class: "btn", type: "button", "data-at": "chatgpt:go", tip: "Open OpenAI's page again. The page opened before stops working.", onclick: signIn() }, "Open the page again"),
  h("button", { class: "btn ghost", type: "button", "data-at": "chatgpt:cancel", tip: "Stop waiting for the sign-in",
    onclick: press(async () => { await api("community/chatgpt/cancel", { body: {} }); page = ""; await loadState(); }) }, "Cancel"));
  const out = h("button", { class: "btn ghost", type: "button", "data-at": "chatgpt:out", tip: "End the connection with ChatGPT on this computer", onclick: press(leaveChatGPT) }, "Sign out");
  if (c.state === "on") {
    const limit = (c.trouble || {}).kind === "limit";
    return row("chatgpt", name, ["Using ChatGPT plan", c.email ? ` of ${c.email}` : "", ". ", limit ? null : usage()], [failed,
      c.trouble ? h("div", { class: "banner warn", role: "status" }, h("div", { class: "grow" }, h("b", null, limit ? "Usage limit reached. " : "ChatGPT does not answer robots now. "), c.trouble.words), limit ? usage() : null) : null,
      c.notice ? h("div", { class: "banner info", role: "status" }, h("div", { class: "grow" }, h("b", null, "You're using your ChatGPT plan. "), plansUse),
        h("button", { class: "btn sm", type: "button", "data-at": "chatgpt:seen", onclick: press(async () => { await api("community/chatgpt/seen", { body: {} }); await loadState(); }) }, "Got it")) : null],
    works().startsWith("own/chatgpt/") ? chip("Runs the robots") : c.model ? h("button", { class: "btn", type: "button", "data-at": "chatgpt:use",
      tip: "Robots and the supervisor think with your plan's model from the next run", onclick: press(() => use({ model: c.model })) }, "Use it for robots") : null,
    h("button", { class: "btn ghost", type: "button", "data-at": "chatgpt:other", tip: "Sign in with a different ChatGPT account", onclick: signIn({ other: true }) }, "Use another account"), out);
  }
  if (c.state === "no_plan") return row("chatgpt", name, c.failed ? "This app may not use your plan yet." : c.words, failed, withChatGPT({ consent: true }, "Allow it on OpenAI's page"), out);
  const other = c.known ? h("button", { class: "btn ghost", type: "button", "data-at": "chatgpt:other", tip: "Sign in with a different ChatGPT account", onclick: signIn({ other: true }) }, "Use another account") : null;
  return row("chatgpt", "Use your ChatGPT plan", c.state === "ended" && !c.failed ? c.words : "Robots think with OpenAI's models on the plan you have. You allow this app on OpenAI's page. No key is needed.",
    failed || (c.words && c.state !== "ended" ? h("p", { class: "small", role: "status" }, c.words) : null), withChatGPT(), other);
}

// ---- Claude -----------------------------------------------------------------------------------------------------------

const claudeTerms = () => h("p", { class: "tiny muted hcbc-last", "data-claude-terms": "" }, "Anthropic's own terms apply. Plans are meant for ordinary individual use, and robots run unattended, for hours. Whether that fits your plan is between you and Anthropic: ",
  away(TERMS, "Anthropic's terms"), ", ", away(ABOUT, "what they say about Claude Code"), ". A key of the Claude Console, billed per use, is the other way (Settings, Agents).");
const terminal = (purpose, what) => openTerminal({ title: `Claude Code: ${what}`, runtime: "claude", purpose, onDone: () => loadState() });

function claude(alone = false) {
  if (left_out("claude")) return null;
  const c = agents().claude || {}, mine = works() === "claude";
  const key = c.ready && c.via === "key";
  const words = key ? "Claude Code uses your Claude Console key. Anthropic bills it per use, not to your plan."
    : c.ready ? "Claude Code is signed in. It keeps the sign-in itself; this app never sees it."
    : "Robots run in Claude Code, Anthropic's own program, on the plan you have. You sign in there. It alone keeps the sign-in; this app never sees it.";
  const go = (at, label, tip, onclick) => h("button", { class: "btn", type: "button", "data-at": `claude:${at}`, tip, onclick }, label);
  const next = !c.installed ? go("go", "Install Claude Code", "Install Anthropic's program into this app's own folder. A terminal shows the progress.", press(() => terminal("install", "install")))
    : !c.signed_in ? go("go", "Sign in to Claude Code", "Sign in with your Claude account, in Claude Code itself", press(() => terminal("login", "sign in")))
      : !c.ready ? go("go", "Install the new version", "Install a fresh copy of Claude Code. Your sign-in stays.", press(async () => {
        await api("agents/claude/reinstall", { body: {} });
        await terminal("install", "install");
      })) : mine ? chip("Runs the robots") : go("use", "Use it for robots", "Every business without its own choice runs on Claude Code from its next run", press(() => use({ agent: "claude" })));
  return row("claude", "Use your Claude plan", words, [c.installed && c.signed_in && !c.ready && c.reason ? h("p", { class: "small gold" }, c.reason) : null,
    h("p", { class: "small dim hcbc-last" }, "The Business chat and the short calls between the robots' steps do not run in Claude Code. With only a Claude plan they need a second model" + (alone ? ", which you can choose next." : ": one of the other choices here.")),
    claudeTerms()], next, key ? go("login", "Sign in with your plan instead", "Sign in with your Claude account, in Claude Code itself", press(() => terminal("login", "sign in"))) : null);
}

// ---- a key, a local model, HyperC -------------------------------------------------------------------------------------

/** The member's own models, whatever they are: setup.js leads through them. */
function own() {
  const now = works(), mine = now.startsWith("own/") || AGENTS.includes(now), claudeToo = !left_out("claude");
  const who = now.startsWith("own/chatgpt/") ? "Robots use your ChatGPT plan." : now === "claude" ? "Robots run in Claude Code." : AGENTS.includes(now) ? "Robots run in an agent of your own." : "Robots use a model of your own.";
  return row("own", "Use your own models", mine ? who : `Your ${claudeToo ? "ChatGPT or Claude" : "ChatGPT"} plan, or a DeepSeek key. Other providers and a model on this computer work too.`, null,
    mine ? chip("Runs the robots") : null, h("a", { class: "btn", "data-at": "own:add", href: "#/setup", tip: "Choose, connect and check your models, step by step" }, mine ? "Change" : "Set up my models"));
}

let hypercPage = "";
function hyperc() {
  const st = S.state || {}, name = "Use HyperC's models", words = "HyperC charges them to your HyperC account.";
  if (!st.signed_in && (st.signin || {}).state === "waiting") {
    const start = press(async () => { hypercPage = await openSignIn(); });
    return row("hyperc", name, null, h("div", null, waiting(st, hypercPage, start, press(async () => { await api("community/signin/cancel", { body: {} }); await loadState(); }))));
  }
  if (!st.signed_in) return row("hyperc", name, words, st.signin && st.signin.state === "failed" ? h("p", { class: "small neg", role: "alert" }, st.signin.words) : null,
    st.signin && st.signin.offered ? h("button", { class: "btn", type: "button", "data-at": "hyperc:go", tip: "Open HyperC's page in your browser and sign in there", onclick: press(async () => { hypercPage = await openSignIn(); }) }, "Sign in to HyperC")
      : h("a", { class: "btn", "data-at": "hyperc:go", href: "#/login" }, "Sign in to HyperC"));
  if (caps().free_key) return row("hyperc", name, "Your free P34 key cannot pay for HyperC's models. Register on hyperc.com and sign in, or take another choice.", null);
  const mine = works() && !works().startsWith("own/") && !AGENTS.includes(works());
  return row("hyperc", name, `You are signed in. ${words}`, null, mine ? chip("Runs the robots")
    : AGENTS.includes(works()) ? h("button", { class: "btn", type: "button", "data-at": "hyperc:go", tip: "Robots leave your own agent from their next run", onclick: press(async () => { await use({}); if (works().startsWith("own/")) location.hash = "#/models"; }) }, "Choose it")
      : h("a", { class: "btn", "data-at": "hyperc:go", href: "#/models", tip: "Choose HyperC's model on the Models page" }, "Choose it"));
}

// ---- where they stand ---------------------------------------------------------------------------------------------------

/** The rows, drawn again at every news, without losing the focus. */
function box(rows) {
  const el = h("ul", { class: "hcbc-rows hcbc-plans" });
  const was = !!(S.state && S.state.signed_in);
  let timer = 0, sig = "";
  const draw = () => {
    const st = S.state || {};
    clearTimeout(timer);
    if (rows.includes(hyperc) && !was && st.signed_in) { restart(location.hash); return; }          // (the app reads who is signed in once)
    if ([st.chatgpt, rows.includes(hyperc) && st.signin].some(x => x && x.state === "waiting")) timer = setTimeout(() => { if (el.isConnected) loadState(); else timer = 0; }, POLL_MS);
    const now = JSON.stringify([st.chatgpt, st.agents, st.own_models, st.signin, st.signed_in, st.hidden, page, hypercPage]);
    if (now === sig) return;
    sig = now;
    const at = el.contains(document.activeElement) && document.activeElement.dataset.at;
    put(el, rows.map(r => r()));
    if (at) { const b = el.querySelector(`[data-at="${CSS.escape(at)}"]`) || el.querySelector(`[data-choice="${at.split(":")[0]}"] button`); if (b) b.focus({ preventScroll: true }); }
  };
  draw();
  whileHere(draw);
  onLeave(() => clearTimeout(timer));
  return el;
}

export const section = () => h("section", { class: "card", "aria-label": "What robots think with" }, h("h2", null, "What should your robots think with?"),
  h("p", { class: "small dim" }, "The model writes the programs, the menus and their inputs. ", ((S.state || {}).engine || {}).in_force === "local" ? `${S.state.engine.local.model} scores the menus on this computer. ` : "",
    "You can use both, and change your mind later on the Models page and in Settings."), box([own, hyperc]));

export const card = () => h("section", { class: "card", "aria-label": "Your plans" }, h("h3", null, left_out("claude") ? "Your ChatGPT plan" : "Your ChatGPT or Claude plan"),
  box([chatgpt, claude]), h("p", { class: "small hcbc-last" }, h("a", { href: "#/setup" }, "Set up your models step by step")));

export const chatgptBox = () => box([chatgpt]);
export const claudeBox = () => box([() => claude(true)]);

// ---- the app's own pages -------------------------------------------------------------------------------------------------

/** Settings, Agents: Claude's card says whose terms count. */
function agentCard(icon) {
  const el = icon.closest(".agcard");
  if (el && !el.querySelector("[data-claude-terms]")) el.append(claudeTerms());
}

export const RULES = [
  [/^Install a fresh copy of the program — your sign-in and settings stay$/, "Install a fresh copy of the program. Your sign-in and settings stay."],
];
export const PARTS = [[".agcard .agicon.claude", agentCard]];
