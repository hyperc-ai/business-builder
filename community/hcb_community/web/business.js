// The pages of one business, and the console: the folder its robot writes to, the robots' browser when it is not on this
// computer yet, and the words after the member stopped a robot.
import { api, h, toast } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";
import { S, browserFact, onState, press } from "./shared.js";
import * as costs from "./costs.js";
import { elsewhere, uses } from "./window.js";

const here = () => (location.hash.match(/^#\/b\/([\w-]+)/) || [])[1] || "";

const openFolder = id => press(async () => {
  const bid = await id();
  if (!bid) throw new Error("This one belongs to no business, so it has no folder.");
  await api("community/open-folder", { body: { business_id: bid } });
  toast("The folder opens in your file manager.", "success", 3000);
});
const folderButton = (id, cls = "") => h("button", { class: `btn sm hcbc-folder ${cls}`.trim(), type: "button",
  tip: "Open this business's folder in your computer's file manager. Everything the robot makes is in it.", onclick: openFolder(id) }, "Open the folder");

/** Beside the path in a business's head line, and on its Settings tab. */
function head(line) {
  const row = line.parentElement;
  if (here() && /^(?:\/|\\\\|[A-Za-z]:\\)/.test(line.title) && !row.querySelector(".hcbc-folder")) line.after(folderButton(here));
}
function where(dl) {
  const at = [...dl.querySelectorAll(":scope > dt")].find(x => x.textContent === "Folder");
  if (here() && at && !dl.querySelector(".hcbc-folder")) at.nextElementSibling.append(h("div", { class: "row" }, folderButton(here)));
}

/** "The robot needs you. you stopped the robot": it was the member who stopped it. */
function stopped(b) {
  const why = b.nextSibling;
  if (b.textContent !== "The robot needs you. " || !why || why.textContent !== "you stopped the robot") return;
  b.textContent = "You stopped the robot. ";
  why.textContent = "What should it do next?";
}

/** A business's Browser tab says "Connecting to the browser…" for ever when there is none: our card stands there until
 *  the browser is downloaded, and the tab is drawn anew. Not while the page is in an installed browser or in a cloud one. */
const seen = new WeakSet();
function live(view) {
  const bid = here(), ready = () => !S.state.browser || S.state.browser.state === "ready";
  const other = () => uses(bid) || elsewhere(bid) || /^(?:Cloud browser|.*Browser Use)/.test((view.parentElement?.querySelector(".bb-status") || {}).textContent || "");
  if (seen.has(view) || ready()) return;
  seen.add(view);
  let card = null;
  const draw = () => {
    if (!view.isConnected) { end(); return; }
    if (ready()) { end(); if (card) app.route(); return; }
    if (other()) { if (card) card.remove(); card = null; }
    else if (!card) view.before(card = h("div", { class: "card hcbc-nobrowser" }, browserFact()));
  };
  const end = onState(draw);
  draw();
  setTimeout(draw, 1500);                              // (the app writes where the page runs a moment after the tab)
}

export const PARTS = [[".statusline[title]", head], ["dl.kv", where], [".banner > .grow > b", stopped], [".livebrowser", live]];

// ---- the console -----------------------------------------------------------------------------------------------------

/** The business of the run on screen. The console keeps the run's id (localStorage), its events name the business. */
async function businessOfRun() {
  let run = "";
  try { run = JSON.parse(localStorage.getItem("hcb.console")).sel || ""; } catch { /* no storage */ }
  const ev = run ? await api(`runs/${encodeURIComponent(run)}/events?tail=1`) : [];
  return (ev.length && ev[0].business_id) || here();
}

export function watchConsole(guarded) {
  const root = document.getElementById("console");
  if (!root) return;
  new MutationObserver(guarded(list => {
    if (!S.state) return;
    for (const m of list) for (const n of m.addedNodes) if (n instanceof Element && n.matches(".ev, .chline")) line(n);
  })).observe(root, { childList: true, subtree: true });
  // what was drawn before the state and the names were known
  onState(guarded(() => { if (S.state) root.querySelectorAll(".ev, .chline").forEach(line); }));
}

function line(n) {
  const top = n.parentElement && n.parentElement.querySelector(":scope > .chline");
  if (n === top) {
    if (!n.querySelector(".hcbc-folder")) n.append(folderButton(businessOfRun, "ghost"));
    n.parentElement.classList.toggle("hcbc-own-run", / · own\/\S+ · /.test(n.textContent));
  }
  if (n === top || (top && n.matches(".usage") && n.parentElement.classList.contains("hcbc-own-run"))) costs.run(n, top);
}
