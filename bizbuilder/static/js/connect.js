import { api, h, toast, onBus, bus, debounce, lifecycle, PAGE, stale } from "./core.js";

const VARIANTS = ["claude_code", "codex", "chatgpt", "other"];
const TAB_TIPS = {
  claude_code: "Show the one-line command that starts Claude Code with this prompt",
  codex: "Show the one-line command that starts Codex with this prompt",
  chatgpt: "Show how to give this prompt to ChatGPT",
  other: "Show how to give this prompt to Cursor, Windsurf, Gemini CLI or any other agent",
};
const ICON = {
  plug: '<path d="M9 2v5M15 2v5"/><path d="M6 7h12v4a6 6 0 0 1-12 0z"/><path d="M12 17v5"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  sliders: '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
  shield: '<path d="M12 2l8 3v6c0 5-3.4 9.4-8 11-4.6-1.6-8-6-8-11V5z"/><path d="M9 12l2 2 4-4"/>',
  laptop: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M1 20h22"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
};
const icon = (name, size = 20) => h("span", { class: "cx-i", "aria-hidden": "true",
  html: `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</svg>` });

async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch {  }
  const ta = h("textarea", { "aria-hidden": "true", readonly: true, style: { position: "fixed", top: "0", left: "-9999px", opacity: "0" } });
  ta.value = text;
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove();
  return ok;
}

function copyButton(label, tip, getText, box, cls = "btn") {
  const lbl = h("span", null, label);
  const btn = h("button", { type: "button", class: cls, tip, onclick: async () => {
    if (await copyText(getText())) {
      lbl.textContent = "Copied ✓"; btn.classList.add("cx-done");
      clearTimeout(btn._t);
      btn._t = setTimeout(() => { lbl.textContent = label; btn.classList.remove("cx-done"); }, 1800);
      toast("Copied — paste it into your agent.", "success", 2500);
    } else {
      const r = document.createRange(), sel = window.getSelection();
      r.selectNodeContents(box); sel.removeAllRanges(); sel.addRange(r);
      toast("Your browser did not allow copying — the text is selected: copy it yourself.", "error");
    }
  } }, icon("copy", 16), lbl);
  return btn;
}

function explain(name, title, ...body) {
  return h("div", { class: "card cx-explain" }, h("h3", null, icon(name), title), ...body);
}

export async function renderConnect(box, b) {
  const nav = PAGE.nav;
  let c = await api(`businesses/${b.id}/connect`);
  if (stale(nav)) return;
  const local = c.mode === "local";
  const guideHref = `api/businesses/${b.id}/agent-guide`;

  const promptEl = h("pre", { class: "cx-prompt", "aria-label": "The prompt for your agent" });
  const varEl = h("pre", { class: "cx-prompt cx-cmd", id: "cx-variant", role: "tabpanel", "aria-label": "The prompt for the chosen agent" });
  const howEl = h("p", { class: "small dim cx-how" });
  const tabs = h("div", { class: "cx-tabs", role: "tablist", "aria-label": "Your agent" });
  let cur = "claude_code";
  const fill = () => {
    promptEl.textContent = c.prompt;
    const v = c.variants[cur];
    varEl.textContent = v.text;
    howEl.textContent = v.how;
    for (const t of tabs.children) {
      const on = t.dataset.k === cur;
      t.classList.toggle("on", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    }
  };
  for (const k of VARIANTS) {
    tabs.appendChild(h("button", { type: "button", class: "chip", role: "tab", "data-k": k, "aria-controls": "cx-variant",
      tip: TAB_TIPS[k], onclick: () => { cur = k; fill(); } }, c.variants[k].label));
  }

  const chat = c.chat;
  if (chat && chat.available && chat.line && chat.button && document.getElementById("bizchat")) {
    box.appendChild(h("div", { class: "card bch-agentcard" }, h("div", { class: "grow" }, chat.line),
      h("button", { type: "button", class: "btn primary sm", "data-tip": chat.button,
        onclick: () => bus.dispatchEvent(new CustomEvent("bch:open", { detail: { bid: b.id } })) }, chat.button)));
  }

  box.appendChild(h("div", { class: "cx-hero" },
    h("div", { class: "cx-badge" }, icon("plug", 26)),
    h("div", { class: "grow" },
      h("h2", null, "Connect your own agent"),
      h("p", null, local
        ? "Let the AI agent you already work with — Claude Code, Codex, Cursor — follow this business and manage it for you. Copy the prompt below into it: it connects to this app on your computer and works in this business's folder."
        : "Let the AI agent you already work with — Claude Code, Codex, ChatGPT, Cursor — follow this business and manage it for you, from your favourite interface. Copy the prompt below into it: it connects to this workspace and finds the business by itself."),
      h("div", { class: "row cx-meta" },
        h("span", { class: "badge " + (local ? "plain" : "UPDATED") }, local ? "On this computer" : "Through your workspace link"),
        h("span", { class: "small muted" }, "Folder ", h("code", null, c.folder_name))))));

  box.appendChild(h("div", { class: "card" },
    h("h3", null, "Prompt for your agent"),
    h("p", { class: "small dim" }, "It tells your agent where to connect, which folder belongs to this business and what the business does. Paste it as the first message."),
    promptEl,
    h("div", { class: "row" },
      copyButton("Copy prompt", "Copy the prompt to your clipboard, then paste it as the first message to your agent", () => c.prompt, promptEl, "btn primary cx-big"),
      h("a", { class: "btn ghost", href: guideHref, target: "_blank", rel: "noopener noreferrer",
        tip: "Open the guide your agent follows — what the business is, how the robots work, the app's API — in a new tab" }, "Open the agent guide ↗")),
    local ? null : h("p", { class: "tiny muted cx-warn" }, "The prompt contains your workspace link: paste it only into your own agents — whoever has the link controls this workspace.")));

  box.appendChild(h("div", { class: "card" },
    h("h3", null, "Or start a specific agent"),
    tabs, howEl, varEl,
    copyButton("Copy", "Copy this command or text to your clipboard", () => c.variants[cur].text, varEl)));

  box.appendChild(h("div", { class: "grid g3 cx-grid" },
    explain("eye", "Watch from your favourite interface", h("p", null, local
      ? "Claude Code, Codex, Cursor or any agent running on this computer follows the business where you already work: the stages, the robots' thinking, their questions, P34 fits and trades. Ask it “how is my business doing?” instead of opening this page."
      : "Claude Code, Codex, ChatGPT, Cursor or any agent that can open a URL connects to this workspace and follows the business where you already work: the stages, the robots' thinking, their questions, P34 fits and trades. Ask it “how is my business doing?” instead of opening this page.")),
    explain("sliders", "Manage the business", h("p", null,
      "Your agent can change data collection — sources, collectors and their schedule — answer the robots' questions, steer them, update the business description and parameters, and pause or resume, through the same controls you use here. It can also change what the business does — more venues to buy or sell on, another way to pay or ship: the robots then carry the change through every stage it touches, and ask you for each new venue's login and account. Everything it does shows in the thinking console.")),
    explain("shield", "What it will not do without you",
      h("p", null, "Pay, commit a trade (unless you switch autopilot on) or use your passwords — it asks you instead. Your credentials stay in the vault."),
      local
        ? h("p", { class: "small dim" }, h("b", null, "Security: "), "this app listens only on this computer. An agent has to run here to reach it — and anything running on this computer can.")
        : h("p", { class: "small dim" }, h("b", null, "Security: "), "the workspace link gives full control of your workspace. Share it only with your own agents; if it leaks, revoke it in the ",
          h("a", { href: c.console_url, target: "_blank", rel: "noopener noreferrer", title: "Open the HyperC console, where your workspace links are managed" }, "HyperC console ↗"), "."))));

  if (local) {
    box.appendChild(h("div", { class: "card cx-local" }, h("h3", null, icon("laptop"), "Running on this computer"),
      h("p", { class: "dim" }, "This copy of Business Builder runs on your computer (the open-source edition), so your agent must run here too: Claude Code, Codex, Cursor or any agent with a terminal. The commands above start it inside the business folder, where it reads the same manual as the robots (AGENTS.md, CLAUDE.md) and their skills. Chat agents in the cloud — ChatGPT in the browser, for example — cannot reach an app on your computer. On a HyperC workspace this tab gives you a link any agent can open from anywhere.")));
  }

  const f = c.files || {};
  const fileRow = (path, about, ok) => h("li", null, h("code", null, path), " — ", about,
    ok ? null : h("span", { class: "neg" }, " (not written yet)"));
  box.appendChild(h("details", { class: "card cx-files" },
    h("summary", { tip: "Show the files in the business folder that explain the business to your agent" }, "What your agent reads in the folder"),
    h("ul", { class: "small" },
      fileRow("AGENTS.md", "the robots' manual; Codex reads it by itself", f["AGENTS.md"]),
      fileRow("CLAUDE.md", "points Claude Code to the same manual", f["CLAUDE.md"]),
      fileRow("CONNECT_AGENT.md", "the guide for your agent: the business, the robots, the app's API, the rules", f["CONNECT_AGENT.md"]),
      fileRow(".claude/skills/", `${f[".claude/skills"] || 0} skills for Claude Code`, f[".claude/skills"] > 0),
      fileRow(".agents/skills/", `${f[".agents/skills"] || 0} skills for Codex`, f[".agents/skills"] > 0)),
    h("p", { class: "small" }, "Live copies with your address filled in: ",
      h("a", { href: guideHref, target: "_blank", rel: "noopener noreferrer", title: "This business's guide for your agent, with its current state" }, "this business ↗"), " · ",
      h("a", { href: "agent.md", target: "_blank", rel: "noopener noreferrer", title: "The guide to every business in this app" }, "every business ↗"))));

  fill();
  const life = lifecycle(box);
  const reload = debounce(async () => {
    if (!life.alive() || !box.isConnected) return;
    try { c = await api(`businesses/${b.id}/connect`); fill(); } catch {  }
  }, 800);
  life.on(onBus("state", ev => {
    if (ev.business_id === b.id && ["business", "description"].includes(ev.text) && life.alive() && box.isConnected) reload();
  }));
}
