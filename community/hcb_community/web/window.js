// The browser installed on this computer in place of the robots' own: its card on Settings, and what a business's Browser tab
// says about the window, with the sign-in that no robot sees.
import { api, h, onLeave, sw, toast } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";
import { S, fact, loadState, onState, press, put, setState, whileHere, wordsOf } from "./shared.js";

const now = () => (S.state && S.state.system_browser) || {};
const ids = () => app.liveBusinesses().map(b => b.id);

/** Whether this business's robots are to work in the installed browser, and whether they do: it may not have started, or a
 *  site may have moved them to a cloud browser. */
const wanted = bid => !!(now().on && now().name && !now().why && (!now().only || now().only.includes(bid)));
export const elsewhere = bid => (now().elsewhere || []).includes(bid);
const fell = bid => wanted(bid) && !elsewhere(bid) && (now().fell || []).includes(bid);
export const uses = bid => wanted(bid) && !elsewhere(bid) && !fell(bid);
/** Whether every business's robots do, so that none of them waits for the download of their own. */
export const all = () => { const l = ids(); return l.length > 0 && l.every(uses); };
export const name = () => now().name || "";

// ---- on Settings -----------------------------------------------------------------------------------------------------

export function card() {
  if (!S.state.system_browser) return null;
  const el = h("section", { class: "card", "aria-label": "Installed browser" });
  const save = async change => {
    const { on, which, only } = { ...now(), ...change };
    try { setState(await api("community/system-browser", { body: { on, which, only } })); }
    catch (e) { await loadState(); sig = ""; draw(); toast(wordsOf(e), "error"); }
  };
  let sig = "";
  const draw = () => {
    const s = now(), all = app.liveBusinesses(), mine = JSON.stringify([s, all.map(b => [b.id, b.name])]);
    if (sig === mine) return;
    sig = mine;
    const name = s.name || "Chrome or Edge", at = el.contains(document.activeElement) ? document.activeElement.dataset.at : "";
    const line = sw("Let robots use a browser installed on this computer", !!s.on, v => save({ on: v }));
    Object.assign(line.querySelector("input"), { disabled: !s.able && !s.on }).dataset.at = "on";
    const picked = new Set(s.only || ids());
    put(el, h("h3", null, "Installed browser"), line,
      h("p", { class: "small dim" }, `Robots then open web pages in a ${name} window on your screen. They can click, type into forms, and upload files from the `
        + "business's folder and the documents you had made. Some sites that refuse the robots' own browser work there."),
      h("p", { class: "small dim" }, "The window has a separate profile. Robots do not see your own tabs, passwords or sign-ins. You sign in to the sites they need."),
      s.on ? h("p", { class: "small dim" }, "A robot can upload to any site it works on, and a web page can mislead it. Leave out a business whose files must not leave this computer.") : null,
      s.why ? fact("warn", "Not possible right now", s.why) : null,
      s.trouble ? fact("bad", "It did not open", s.trouble) : null,
      s.on && s.found.length > (s.name ? 1 : 0) ? h("div", { class: "field" }, h("label", { for: "hcbc-which" }, "Browser"),
        h("select", { id: "hcbc-which", "data-at": "which", onchange: e => save({ which: e.target.value }) },
          s.name ? null : h("option", { value: "", selected: true, disabled: true }, "Choose a browser"),
          s.found.map(b => h("option", { value: b.id, selected: b.name === s.name || null }, b.name)))) : null,
      s.on && all.length ? h("div", { class: "field" }, h("label", { for: "hcbc-whose" }, "Businesses"),
        h("select", { id: "hcbc-whose", "data-at": "whose", onchange: e => save({ only: e.target.value === "all" ? null : ids() }) },
          h("option", { value: "all", selected: !s.only || null }, "All, new ones too"),
          h("option", { value: "some", selected: !!s.only || null }, "Only those I choose"))) : null,
      s.on && s.only ? all.map(b => h("label", { class: "hcbc-pick" }, h("input", { type: "checkbox", "data-at": b.id, checked: picked.has(b.id) || null, onchange: e => {
        e.target.checked ? picked.add(b.id) : picked.delete(b.id);
        save({ only: [...picked] });
      } }), h("span", { class: "grow" }, b.name))) : null,
      s.on ? h("p", { class: "small dim" }, "A page that is open already moves over when a robot opens its browser the next time. Downloads go into the business's folder.") : null);
    const back = at && el.querySelector(`[data-at="${CSS.escape(at)}"]`);
    if (back) back.focus({ preventScroll: true });
  };
  draw();
  whileHere(draw);
  return el;
}

// ---- on a business's Browser tab ---------------------------------------------------------------------------------------

function live(view) {
  const bid = (location.hash.match(/^#\/b\/([\w-]+)/) || [])[1] || "";
  if (!bid || view.parentElement.querySelector(":scope > .hcbc-window")) return;
  const el = h("div", { class: "hcbc-window", "aria-live": "polite" }), above = view.previousElementSibling;
  (above && above.matches(".hcbc-nobrowser") ? above : view).before(el);      // (business.js hides the view by the card before it)
  const alone = press(async () => {
    setState(await api("community/system-browser/signin", { body: { business_id: bid } }));
    toast(`Sign in in the ${(now().yours || {})[bid] || now().name} window.`, "success");
  });
  const back = press(async () => {
    await api(`businesses/${bid}/browser/control`, { body: { who: "robot" } });
    await loadState();
    app.route();
  });
  let sig = null;
  const draw = () => {
    const mine = (now().yours || {})[bid], on = uses(bid), is = JSON.stringify([mine, on, fell(bid), now().name, now().trouble]);
    if (sig === is) return;
    sig = is;
    el.classList.toggle("yours", !!mine);
    if (mine) put(el, h("div", { class: "card" }, h("h3", null, "The window is yours"),
      h("p", null, `Sign in in the ${mine} window. No robot is connected to it, so the site sees only you.`),
      h("p", { class: "small dim" }, "When you are done, give it back. The window closes, and the robot goes on signed in."
        + (S.state.platform === "mac" ? ` Closing the window yourself is not enough on a Mac: press the button, or quit that ${mine}.` : "")),
      h("button", { class: "btn primary", tip: "Close the window and let the robot go on", onclick: back }, "Give back to the robot")));
    else if (on) put(el, h("div", { class: "row small dim" }, h("span", { class: "grow" },
      `Robots of this business work in a ${now().name} window on this computer. Below is the same page. Press “Take control” before you work in the window.`),
      h("button", { class: "btn sm", tip: "For a site that refuses the robot's window: the page opens again in one that no robot is connected to", onclick: alone },
        "Sign in without the robot")));
    else if (fell(bid)) put(el, h("div", { class: "small dim" }, now().trouble || `${now().name} could not be opened. Robots use their own browser instead.`));
    else put(el);
  };
  draw();
  const end = onState(() => { if (el.isConnected) draw(); else end(); });
  // (a robot can hand a sign-in over at any moment, and a closed window gives itself back)
  const timer = setInterval(() => {
    if (!el.isConnected) clearInterval(timer);
    else if (!document.hidden && (wanted(bid) || (now().yours || {})[bid])) loadState();
  }, 4000);
  onLeave(() => clearInterval(timer));
}

export const RULES = [
  // (below it is the page, or our card while the page is in a window of the member's)
  [/^Do it on the page below, then press “Give back to the robot” — it continues by itself\.$/, "Do it below, then press “Give back to the robot”. It goes on by itself."],
];
export const PARTS = [[".livebrowser", live]];
