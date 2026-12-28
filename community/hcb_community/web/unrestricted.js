// The Business chat without a closed space: the dialog in which the member accepts it, where it is offered (the chat's own "not
// available", Settings, the first-run page), and the second model a chat may need. Its panel and its popover lie outside of
// what fixes.js watches, so this file looks at them itself.
import { api, h, applyTip, closePopover, modal, sw, toast } from "../../static/js/core.js";
import { S, fact, loadState, onState, press, put, setState, whileHere, wordsOf } from "./shared.js";

const now = () => (S.state && S.state.unrestricted) || {};
const waits = () => !!(now().offered && !now().on);
const model = () => now().model || {};

export const RULES = [
  [/^The Business chat and HyperC Bot's deep engine run only where robots can be kept apart from your files\.$/,
    "The Business chat and HyperC Bot's deep mode are off, because this computer cannot keep them apart from your files. You can turn them on below."],
];
export const PARTS = [];

async function save(on) { setState(await api("community/unrestricted", { body: { on, v: now().v } })); }

/** The one question. `done` runs after "Turn on". */
export function ask(done, closed = null) {
  const error = h("div", { class: "banner error", role: "alert", hidden: true });
  const go = h("button", { class: "btn primary", disabled: true, tip: "Let the Business chat and deep mode run with your rights on this computer",
    onclick: press(async () => {
      try { await save(true); }
      catch (e) { put(error, h("div", null, wordsOf(e))); error.hidden = false; return; }
      close();
      done();
    }) }, "Turn on");
  const box = h("input", { type: "checkbox", id: "hcbc-risk", onchange: e => { go.disabled = !e.target.checked; } });
  const close = modal(h("div", { class: "hcbc-dialog" }, h("h2", null, "Turn on the Business chat?"),
    h("p", null, "This computer has no closed space for it. The chat runs programs with your user account. It can read, change and delete your files, "
      + "use programs and accounts you are signed in to, and reach the internet and your network."),
    h("p", null, "The app tells it to ask before big changes, but nothing can stop it. A web page or a file can mislead it. What it reads can go to the "
      + "company that runs its model."),
    h("p", null, "Keep a backup of your files."),
    h("label", { class: "hcbc-pick", for: "hcbc-risk" }, box, h("span", { class: "grow" }, "I understand, and I use it at my own risk.")),
    h("p", { class: "small dim" }, "This also turns on HyperC Bot's deep mode. You can turn both off in Settings."),
    error,
    h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: "Leave the chat off", onclick: () => close() }, "Not now"), go)),
  { onClose: closed });
}

// ---- in the chat ---------------------------------------------------------------------------------------------------

/** The app asks whether there is a chat when a business is opened: a fresh page asks again, with the chat in sight. */
function openChat() {
  try {
    localStorage.setItem("hcb.chat.avail", "1");
    localStorage.setItem("hcb.chat.open", "1");
    const bid = /^#\/b\/([^/?]+)/.exec(location.hash);
    if (bid) localStorage.setItem("hcb.chat.view." + decodeURIComponent(bid[1]), "chat");
  } catch { /* no storage: the member opens it */ }
  location.reload();
}

const withHyperC = press(async () => { setState(await api("community/chat-model", { body: { hyperc: true } })); openChat(); });

/** What the member can do about a chat that is not available; null when it is not for us to say. */
function ways() {
  if (waits()) return h("div", { class: "row" }, h("button", { class: "btn sm primary", onclick: () => { closePopover(); ask(openChat); } }, "Turn it on"));
  if (!model().why) return null;
  return h("div", { class: "row" }, applyTip(h("a", { class: "btn sm primary", href: "#/models", onclick: () => closePopover() }, "Open Models"), "Choose a model for the chat"),
    model().ask ? h("button", { class: "btn sm", tip: "The chat runs on HyperC's model and costs credits. Your robots stay as they are.", onclick: withHyperC }, "Use HyperC's model") : null);
}

/** The app's popover with the reason. Where the chat waits for the member's yes, the question takes its place at once. */
function popover(el) {
  if (waits() && now().prominent) { closePopover(); ask(openChat); return; }
  const more = ways();
  if (more) { more.style.marginTop = ".6rem"; el.append(more); }
}

/** The same below the reason in the open chat (there are older chats of this business). */
function note(chat) {
  const line = chat.querySelector(".bch-note"), had = chat.querySelector(".hcbc-chatways");
  const more = line && !line.hidden && line.classList.contains("off") ? ways() : null;
  if (!more) { if (had) had.remove(); return; }
  if (had && had.textContent === more.textContent) return;
  if (had) had.remove();
  more.classList.add("hcbc-chatways");
  more.style.margin = ".2rem 0 .6rem";
  line.after(more);
}

function guarded(fn) { return (...a) => { try { fn(...a); } catch (e) { console.warn("community chat", e); } }; }

function watch() {
  new MutationObserver(guarded(list => {
    for (const m of list) for (const n of m.addedNodes) if (n instanceof Element && n.matches(".popover.bch-whypop")) popover(n);
  })).observe(document.body, { childList: true });
  const chat = document.getElementById("bizchat");
  if (!chat) return;
  const look = guarded(() => note(chat));
  // (the reason's own changes only: a turn writes into the panel all the time)
  let line = null;
  const seen = new MutationObserver(look);
  const find = () => { const l = chat.querySelector(".bch-note"); if (l && l !== line) { line = l; seen.observe(l, { childList: true, attributes: true }); look(); } };
  new MutationObserver(guarded(find)).observe(chat, { childList: true });
  guarded(find)();
  onState(look);
}
watch();

// ---- on Settings and on the first-run page ---------------------------------------------------------------------------

const since = at => new Date(at * 1000).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });

export function card(level = "h3") {
  const el = h("section", { class: "card", "aria-label": "Business chat" });
  const turn = async (yes, input) => {
    if (yes) { ask(() => {}, () => { input.checked = !!now().on; }); return; }
    input.disabled = true;
    try { await save(false); toast("The Business chat and deep mode are off."); }
    catch (e) { await loadState(); input.checked = !!now().on; toast(wordsOf(e)); }     // (it can be off although it was not saved)
    finally { input.disabled = false; }
  };
  let sig = "";
  const draw = () => {
    const u = now(), m = model(), mine = JSON.stringify([u, m]);
    el.hidden = !(u.offered || m.ask || m.hyperc);
    if (sig === mine) return;
    sig = mine;
    const line = sw("Run them without a closed space", !!u.on, v => turn(v, line.querySelector("input")));
    put(el, h(level, null, "Business chat and deep mode"),
      u.offered ? [line, h("p", { class: "small dim" }, u.on ? `On since ${since(u.at)}, at your own risk. Their programs can reach everything your user account can. Turning this off stops them.`
        : "The Business chat and HyperC Bot's deep mode run programs. This computer has no closed space for them, so those programs could reach everything your user account can.")] : null,
      u.on || !u.offered ? (m.why ? [fact("warn", "The chat needs a model", m.why), ways()] : u.on ? h("p", { class: "small" }, `The chat uses ${m.label}.`) : null) : null,
      m.hyperc ? h("p", { class: "small" }, "The chat may use HyperC's model when your robots work in an agent of your own. ",
        h("button", { class: "hcbc-link", type: "button", onclick: press(async () => setState(await api("community/chat-model", { body: { hyperc: false } }))) }, "Do not allow it")) : null);
  };
  draw();
  whileHere(draw);
  return el;
}

/** On the first-run page only where it is a matter of course: Windows and macOS have no closed space. */
export const section = () => (now().offered && now().prominent ? card("h2") : null);
