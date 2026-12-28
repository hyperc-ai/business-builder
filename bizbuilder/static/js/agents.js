import { api, h, toast, modal, confirmAction, sw, liveAgo, onBus, debounce, STATUS_TEXT, PAGE, stale, onLeave, busy,
  redrawWhenFree } from "./core.js";
import { openTerminal } from "./terminal.js";
import { seniorCard } from "./senior.js";
import { portfolioReviewCard } from "./portfolio_review.js";

const KEY_HELP = {
  codex: ["platform.openai.com → API keys", "https://platform.openai.com/api-keys",
    "Codex stores the key in its own folder in this app and bills your OpenAI account per token."],
  claude: ["console.anthropic.com → API keys", "https://console.anthropic.com/settings/keys",
    "Claude Code bills your Anthropic account per token. Note: with an API key, Claude Code passes it on to the " +
    "commands the robot runs, so the robot's shell can see it (your own key, on your own machine; the console masks " +
    "it). Signing in with your Claude account avoids that: its token is not passed on to the robot's commands."],
  grok: ["console.x.ai → API keys", "https://console.x.ai/", "The key is checked with xAI and stored in the vault; Grok bills your xAI account per token."],
};
const MODEL_HINT = {
  codex: ["account default", "Leave blank for your account's default model, or name one.", []],
  claude: ["opus", "An alias (opus, sonnet, haiku) or a full model name.", ["opus", "sonnet", "haiku"]],
  grok: ["grok-4", "An xAI model name.", ["grok-4"]],
};

const S = { data: null, root: null, embedded: false };

export async function renderAgents(main, params = null, { embedded = false } = {}) {
  const nav = PAGE.nav;
  const root = h("div", { class: "agentspage" + (embedded ? " embedded" : "") });
  const data = await api("agents");
  if (stale(nav)) return;
  Object.assign(S, { root, data, senior: null, preview: null, embedded });
  main.appendChild(root);
  draw();
  const redraw = redrawWhenFree(root, async () => {
    if (!root.isConnected) return;
    try { const d = await api("agents"); if (S.root === root) { S.data = d; draw(); } } catch {  }
  });
  const refresh = debounce(redraw, 400);
  onLeave(onBus("state", ev => { if (["agents", "business", "businesses", "runs"].includes(ev.text)) refresh(); }));
  S.refresh = refresh;
}

const byId = id => (S.data.runtimes || []).find(r => r.id === id) || { name: /^senior_/.test(id) ? "Senior robot" : id };

function apply(d) { S.data = d && d.runtimes ? d : S.data; draw(); }

async function act(fn, ok) {
  try { const d = await fn(); if (d && d.runtimes) apply(d); if (ok) toast(ok, "success"); return d; }
  catch (e) { toast(e.message, "error"); S.refresh && S.refresh(); return null; }
}

function draw() {
  const d = S.data, root = S.root;
  if (!d || !root) return;
  const active = byId(d.active);
  const head = h("div", { class: "pagehead" }, h("div", { class: "grow" }, h(S.embedded ? "h2" : "h1", null, "Agents"),
    h("p", { class: "sub" }, "Choose the AI agent that runs your robots. HyperC's own robot is ready to go and is charged in P34 credits. " +
      "Or bring your own — OpenAI Codex, Claude Code or Grok — sign in with your own account, and its runs cost you no HyperC credits.")));
  const banner = active.ready
    ? h("div", { class: "banner info" }, h("div", { class: "grow" }, "Robots run on ", h("b", null, active.name),
      ` — paid with ${active.pays}. A switch takes effect at the next robot run.`))
    : h("div", { class: "banner warn" }, h("div", { class: "grow" }, h("b", null, `Robots are set to run on ${active.name}, but it is not ready. `),
      active.reason, " Their runs stop and ask you until it is fixed — nothing switches to another agent by itself."),
      d.active === "hyperc" ? h("a", { class: "btn sm", href: "#/settings", tip: "Set your P34 key or your own DeepSeek key in Settings" }, "Open Settings") : null);
  root.replaceChildren(head, banner,
    h("div", { class: "aggrid" }, d.runtimes.map(card)),
    S.senior ||= seniorCard(),
    S.preview ||= portfolioReviewCard(),
    perBusiness(d), learning(d));
}

function chip(ok, text, tip) {
  return h("span", { class: "agchip " + (ok === true ? "ok" : ok === false ? "off" : "bad"), tip }, text);
}

function card(r) {
  const chips = [], btns = [];
  if (r.id === "hyperc") {
    chips.push(chip(true, "Built in", "The HyperC robot uses DSH by default for DeepSeek Flash coding"));
    chips.push(chip(r.ready, r.ready ? `Ready · ${r.signed_in_via}` : "Needs a P34 key or a DeepSeek key",
      r.ready ? "Runs on HyperC's model with your key" : r.reason));
    if (!r.ready) btns.push(h("a", { class: "btn sm", href: "#/settings", tip: "Set your P34 key or your own DeepSeek key in Settings" }, "Open Settings"));
  } else {
    chips.push(chip(r.installed, r.installed ? `Installed${r.version ? " · " + r.version : ""}` : "Not installed",
      r.installed ? "The agent program is installed for this app" : "Install it first"));
    chips.push(chip(r.signed_in, r.signed_in ? `Signed in · ${r.signed_in_via}` : "Not signed in",
      r.signed_in ? "Its runs use this sign-in" : "Sign in with your own account or an API key"));
    if (r.test) {
      const t = h("span", null, `Test ${r.test.ok ? "OK" : "failed"} · `, liveAgo(r.test.at, { fine: false }));
      chips.push(h("span", { class: "agchip " + (r.test.ok ? "ok" : "bad"), tip: r.test.detail || "" }, t));
    }
  }
  const B = (label, tip, onclick, cls = "", off = false) => btns.push(h("button", { class: "btn sm " + cls, tip, onclick: busy(onclick), disabled: off || null }, label));
  const busyTip = "A robot run is using it right now — stop the run first";
  if (r.id !== "hyperc") {
    if (!r.installed && r.install) B("Install", r.install === "terminal" ? `Install ${r.name} into this app's own folder (opens a terminal to show progress)` : `Set up ${r.name} for the robots (its own settings folder)`, () => install(r), "primary");
    if (r.installed && r.sign_in) B(r.signed_in ? "Sign in again" : "Sign in", `Sign in to ${r.name} in a terminal window — ${r.id === "grok" ? "paste your xAI key at the prompt" : "with your own account"}`, () => signIn(r), r.signed_in ? "" : "primary");
    if (r.api_key) B("Sign in with an API key", `Paste your ${r.api_key} instead of signing in with an account`, () => apiKey(r));
    if (r.testable && r.ready) B("Test", `Run a tiny prompt on ${r.name} and show the answer (uses your own plan or key — a fraction of a cent)`, () => test(r));
    if (r.signed_in) B("Sign out", `Remove ${r.name}'s stored sign-in from this app; robots on it stop until you sign in again`, () => signOut(r));
    if (r.installed && r.deletable) B("Reinstall", r.busy ? busyTip : r.install === "terminal" ? "Install a fresh copy of the program — your sign-in and settings stay" : "Write a fresh setup of its settings — your sign-in stays", () => reinstall(r), "", !!r.busy);
    if ((r.installed || r.signed_in) && r.deletable) B("Delete", r.busy ? busyTip : `Remove ${r.name} from this app with its settings and stored sign-in (asks first)`, () => del(r), "danger", !!r.busy);
    if (r.terminal) B("Back to the open terminal", "A terminal for this agent is still open — show it again", () => openTerminal({ title: r.name, runtime: r.id, purpose: r.terminal.purpose, attach: r.terminal.id, onDone: () => S.refresh && S.refresh() }));
  }
  const use = r.active
    ? h("span", { class: "agactive", tip: "Every business without its own choice runs on this agent" }, "✓ Runs the robots")
    : h("button", { class: "btn sm primary", disabled: (!r.ready && r.id !== "hyperc") || null,
      tip: r.ready || r.id === "hyperc" ? `Run the robots on ${r.name} from their next run (you can apply it right away)` : `Not ready yet: ${r.reason}`,
      onclick: busy(() => useFor(r)) }, "Use for robots");
  return h("div", { class: "card agcard" + (r.active ? " active" : "") },
    h("div", { class: "aghead" }, h("div", { class: "agicon " + r.id, "aria-hidden": "true" }, { hyperc: "H", codex: "◎", claude: "✻", grok: "X" }[r.id] || "•"),
      h("div", { class: "grow" }, h("h3", null, r.name, r.beta ? h("span", { class: "badge PLAYGROUND", tip: "Not verified end to end by HyperC — run Test before you rely on it" }, "beta") : null),
        h("div", { class: "tiny muted" }, "Who pays: ", h("b", { class: "dim" }, r.pays))), use),
    h("p", { class: "small dim agabout" }, r.about),
    h("div", { class: "agchips" }, chips),
    !r.ready && r.id !== "hyperc" && r.installed ? h("p", { class: "tiny muted" }, r.reason) : null,
    r.id === "hyperc" ? harnessField() : null,
    r.model_setting ? modelField(r) : null,
    btns.length ? h("div", { class: "agbtns" }, btns) : null,
    r.id === "claude" ? advancedClaude(r) : null);
}

function harnessField() {
  const current = S.data.settings.hyperc_harness || "dsh", available = S.data.dsh_available;
  const sel = h("select", { id: "hyperc-harness", onchange: async () => {
    sel._typed = false;
    sel.disabled = true;
    const saved = await act(() => api("agents/settings", { body: { hyperc_harness: sel.value } }), "Coding harness saved");
    if (!saved) { sel.value = current; sel.disabled = false; }
  } },
    h("option", { value: "codex", selected: current === "codex" }, "Codex"),
    h("option", { value: "dsh", selected: current === "dsh", disabled: !available }, "DeepSeek Harness (DSH) — default"));
  return h("div", { class: "agmodel" }, h("label", { for: sel.id }, "Coding harness"), sel,
    !available ? h("div", { class: current === "dsh" ? "banner warn" : "hint" }, current === "dsh"
      ? "DSH is unavailable. Restore it or choose Codex to resume DeepSeek coding."
      : "DSH is unavailable in this workspace.") : null,
    h("div", { class: "hint" }, "Applies across all businesses to HyperC coding robots and service creation with supported DeepSeek models. " +
      "Switching starts a fresh session on the next run. Other HyperC models use Codex. Chat and the senior robot are unchanged."));
}

function modelField(r) {
  const [ph, hint, opts] = MODEL_HINT[r.id] || ["", "", []];
  const listId = `agmodels-${r.id}`;
  const inp = h("input", { type: "text", value: r.model || "", list: opts.length ? listId : null, placeholder: ph, spellcheck: "false",
    "aria-label": `${r.name} model` });
  const save = () => act(() => api("agents/settings", { body: { [r.model_setting]: inp.value.trim() } }), `${r.name}: model saved — used from the next run`);
  inp.addEventListener("keydown", e => { if (e.key === "Enter") save(); });
  return h("div", { class: "agmodel" }, h("label", null, "Model"),
    h("div", { class: "row" }, h("div", { class: "grow" }, inp), h("button", { class: "btn sm", tip: `Use this model for ${r.name}'s runs from the next one`, onclick: busy(save) }, "Save")),
    opts.length ? h("datalist", { id: listId }, opts.map(o => h("option", { value: o }))) : null,
    h("div", { class: "hint" }, hint));
}

function advancedClaude(r) {
  const ver = h("input", { type: "text", value: (S.data.settings || {}).claude_version || "stable", spellcheck: "false", "aria-label": "Claude Code version to install" });
  return h("details", { class: "agadv" }, h("summary", { tip: "Version to install, and a plain Claude Code session" }, "Advanced"),
    h("div", { class: "row" }, h("label", { class: "small" }, "Version to install"), h("div", { style: { width: "9rem" } }, ver),
      h("button", { class: "btn sm", tip: "Install this version next time (stable, latest or e.g. 2.1.280); Reinstall applies it now", onclick: busy(() =>
        act(() => api("agents/settings", { body: { claude_version: ver.value.trim() } }), "Version saved")) }, "Save")),
    r.installed ? h("button", { class: "btn sm ghost", style: { marginTop: ".5rem" }, tip: "Open a regular Claude Code session in a terminal (type /login there to sign in another way)",
      onclick: busy(() => term(r, "interactive", "interactive session")) }, "Open an interactive Claude session") : null);
}

const HELP_TITLES = { install: "install", login: "sign in", test: "test", interactive: "interactive session" };

function term(r, purpose, what) {
  return openTerminal({ title: `${r.name} — ${what || HELP_TITLES[purpose] || purpose}`, runtime: r.id, purpose, onDone: () => S.refresh && S.refresh() });
}

async function install(r) {
  if (r.install === "terminal") return term(r, "install");
  await act(() => api(`agents/${r.id}/install`, { body: {} }), `${r.name} is set up — now sign in`);
}

function signIn(r) { return term(r, "login"); }

function apiKey(r) {
  const [where, url, note] = KEY_HELP[r.id] || ["", "", ""];
  const inp = h("input", { type: "password", autocomplete: "off", placeholder: r.api_key, "aria-label": r.api_key });
  let close = null;
  const save = async () => {
    const key = inp.value.trim();
    if (!key) return;
    btn.disabled = true;
    const d = await act(() => api(`agents/${r.id}/apikey`, { body: { key } }), `${r.name}: signed in with your API key`);
    inp.value = "";
    btn.disabled = false;
    if (d) close();
  };
  const btn = h("button", { class: "btn primary", tip: "Check the key and store it for this agent's runs (never shown again)", onclick: save }, "Save the key");
  inp.addEventListener("keydown", e => { if (e.key === "Enter") save(); });
  close = modal(h("div", null, h("h2", null, `Sign in to ${r.name} with an API key`),
    h("p", { class: "small dim" }, "Get one at ", h("a", { href: url, target: "_blank", rel: "noopener noreferrer", tip: `Open ${where} in a new tab` }, where), ". ", note),
    h("div", { class: "field" }, h("label", null, r.api_key), inp),
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: "Close without storing anything", onclick: () => close() }, "Cancel"), btn)));
  setTimeout(() => inp.focus(), 50);
}

async function test(r) {
  const ok = await confirmAction({ title: `Test ${r.name}?`, steer: false, okText: "Run the test", okTip: "Run the tiny test prompt now",
    text: `Runs a tiny prompt (“Reply with exactly: OK”) on ${r.name} with a 90-second limit and shows its output. It uses your own plan or key — a fraction of a cent.` });
  if (ok) return term(r, "test");
}

async function signOut(r) {
  const ok = await confirmAction({ title: `Sign out of ${r.name}?`, steer: false, okText: "Sign out", okTip: `Remove the stored ${r.name} sign-in`, danger: true,
    text: `Removes ${r.name}'s stored sign-in from this app (your account itself is not touched). Robots set to ${r.name} stop and ask you until you sign in again.` });
  if (ok) act(() => api(`agents/${r.id}/logout`, { body: {} }), `Signed out of ${r.name}`);
}

async function reinstall(r) {
  const ok = await confirmAction({ title: `Reinstall ${r.name}?`, steer: false, okText: "Reinstall", okTip: `Reinstall ${r.name}`,
    text: r.install === "terminal" ? "Installs a fresh copy of the program. Your sign-in and its settings stay." : "Writes a fresh setup of its settings folder. Your sign-in stays." });
  if (!ok) return;
  const d = await act(() => api(`agents/${r.id}/reinstall`, { body: {} }), r.install === "terminal" ? null : `${r.name} reinstalled`);
  if (d && d.terminal) { S.refresh(); return term(r, "install"); }
}

async function del(r) {
  const what = r.id === "claude" ? "its program, its settings folder and its stored sign-in"
    : r.id === "codex" ? "its settings folder and its stored sign-in (the Codex program itself stays — the HyperC robot uses it)"
      : "its settings folder and the stored xAI key";
  const users = (S.data.businesses || []).filter(b => b.effective === r.id).map(b => b.name);
  const ok = await confirmAction({ title: `Delete ${r.name}?`, steer: false, danger: true, okText: "Delete", okTip: `Remove ${r.name} from this app`,
    text: `Removes ${what} from this app. Your ${r.name} account is not affected.` +
      (users.length ? `\n\n**${users.join(", ")}** ${users.length > 1 ? "run" : "runs"} on ${r.name}: ${users.length > 1 ? "their" : "its"} robots will stop and ask you until you choose another agent.` : "") });
  if (ok) act(() => api(`agents/${r.id}`, { method: "DELETE" }), `${r.name} deleted`);
}

function switchText(name, r) {
  return `From the next robot run, every business without its own choice runs on **${name}**` +
    (r.own_account ? ` — on ${r.pays}; HyperC charges no credits for those runs.` : " — charged in P34 credits.") +
    `\n\n**Apply now** stops running robots and continues their stage on ${name} right away. The new agent starts a fresh conversation: it reads AGENTS.md, memory/MEMORY.md and research/ to pick up where the previous one left off.`;
}

async function useFor(r) {
  let now = false;
  const ok = await confirmAction({ title: `Run the robots on ${r.name}?`, steer: false, okText: "Use for robots", okTip: `Make ${r.name} the robots' agent`,
    text: switchText(r.name, r), extra: h("div", { class: "agapply" }, sw("Apply now — stop the running robots and continue on " + r.name, false, v => { now = v; },
      "On: running robots stop and resume on the new agent at once. Off: it takes effect at each business's next run.")) });
  if (!ok) return;
  const d = await act(() => api("agents/use", { body: { runtime: r.id, apply_now: now } }), `Robots now run on ${r.name}` + (now ? "" : " from their next run"));
  if (d && now) toast(d.switched && d.switched.length ? `${d.switched.length} running robot${d.switched.length > 1 ? "s" : ""} switched to ${r.name}` : "No robot was running — nothing to switch now", "info");
}

function perBusiness(d) {
  const ready = d.runtimes.filter(r => r.ready || r.id === "hyperc");
  if (!d.businesses.length) return h("div", { class: "card" }, h("h3", null, "Per business"), h("p", { class: "muted small" }, "No business yet — each business can run on its own agent once you have one."));
  const rows = d.businesses.map(b => {
    const opts = [h("option", { value: "", selected: !b.runtime || null }, `Default (${byId(d.active).name})`)];
    for (const r of ready) opts.push(h("option", { value: r.id, selected: b.runtime === r.id || null }, r.name));
    if (b.runtime && !ready.find(r => r.id === b.runtime)) opts.push(h("option", { value: b.runtime, selected: true }, `${byId(b.runtime).name} (not ready)`));
    const sel = h("select", { "aria-label": `Agent for ${b.name}`, tip: "Which agent runs this business's robots — Default follows the choice above", onchange: () => perBizChange(b, sel) }, opts);
    sel._prev = sel.value;
    const running = b.running ? `${byId(b.running).name}` : "—";
    return h("tr", null,
      h("td", { "data-l": "Business" }, h("a", { href: `#/b/${b.id}`, title: `Open ${b.name}` }, b.name)),
      h("td", { "data-l": "Status", class: "small dim" }, STATUS_TEXT[b.status] || b.status),
      h("td", { "data-l": "Runs on" }, sel),
      h("td", { "data-l": "Running now", class: "small" + (b.running && b.running !== b.effective ? " gold" : " dim"),
        title: b.running && b.running !== b.effective ? "The current run still uses the previous agent; the next one uses the new choice" : null }, running));
  });
  return h("div", { class: "card" }, h("h3", null, "Per business"),
    h("p", { class: "small dim" }, "Give one business its own agent — e.g. test Claude Code on one market while the others stay on the HyperC robot. Only ready agents are offered."),
    h("div", { class: "tablewrap agtable" }, h("table", { class: "t" }, h("tr", null, ["Business", "Status", "Robots run on", "Running now"].map(x => h("th", null, x))), rows)));
}

async function perBizChange(b, sel) {
  sel._typed = false;
  const rid = sel.value, target = rid || S.data.active, name = byId(target).name;
  let now = false;
  if (b.running && b.running !== target) {
    const ok = await confirmAction({ title: `${b.name}: run on ${name}?`, steer: false, okText: "Switch", okTip: `Switch ${b.name} to ${name}`,
      text: `A robot is running on ${byId(b.running).name} right now. Switch at its next run, or apply now: it stops, and the stage continues on ${name} in a fresh conversation (it reads memory/MEMORY.md and research/ first).`,
      extra: h("div", { class: "agapply" }, sw("Apply now", false, v => { now = v; }, "Stop the running robot and continue on the new agent at once")) });
    if (!ok) { sel.value = sel._prev; return; }
  }
  const d = await act(() => api(`agents/business/${b.id}`, { body: { runtime: rid, apply_now: now } }), `${b.name} runs on ${rid ? name : "the default agent (" + name + ")"}` + (now ? " — switched now" : " from its next run"));
  if (d) sel._prev = sel.value; else sel.value = sel._prev;
}

function learning(d) {
  const first = d.businesses[0];
  return h("div", { class: "card aglearn" }, h("h3", null, "How agents learn to operate this system"),
    h("p", { class: "small dim" }, "Every business folder carries its own operating manual, written by the app and kept current — whichever agent you choose finds it, because robots always start inside the business folder:"),
    h("ul", { class: "small" },
      h("li", null, h("code", null, "AGENTS.md"), " — the manual every robot reads first: the mission, the hard rules (money, credentials, reporting) and the ", h("code", null, "hcb"), " command reference. Codex and Grok read it automatically."),
      h("li", null, h("code", null, "CLAUDE.md"), " and ", h("code", null, ".claude/skills/"), " — the same manual and skills in the form Claude Code loads by itself; the app also tells Claude Code to read AGENTS.md first."),
      h("li", null, h("code", null, "skills/"), " — how-to documents: the P34 contract, data sources, execution, publishing; ", h("code", null, "skills/market/"), " is this market's kit and ", h("code", null, "skills/own/"), " what the robot learned."),
      h("li", null, h("code", null, "memory/MEMORY.md"), " and ", h("code", null, "research/"), " — what the robot remembers between runs. Switching agents keeps them: the new agent picks up from there.")),
    h("p", { class: "small dim" }, "Want to steer a business from your own agent outside this app (Claude Code, Codex, ChatGPT…)? ",
      first ? h("a", { href: `#/b/${first.id}/connect`, tip: "Open the “Connect your agent” tab of a business" }, "Connect your agent →") : "Open a business and use its “Connect your agent” tab."));
}
