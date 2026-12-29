// The community edition's part of the page, loaded beside the app's own scripts (routes.py adds it to index.html). No
// file of the app is changed. This one finds its places in the page the app draws, and draws its own pages there:
//
//   #/login     the app's sign-in page is replaced (signin.js)
//   #/welcome   once after the first sign-in or skip (welcome.js)
//   #/setup     the steps to the member's own models (setup.js)
//   #/models    HyperC's and the member's own models (models.js)
//
// The app draws a page by clearing #main, in one go, whenever the address changes (app.js route). Watching #main catches
// every such redraw before the browser paints it: nothing flickers, and it does not matter whose listener ran first. For
// an address the app does not know it says "Not found": that is where our pages go. When a place looks different from
// what we wrote against, the app's own page stays as it is.
import { h, applyTip, failed, toast, PAGE } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";
import { S, loadState, onState, pageOf, restart, saidBeforeReload, wantNext } from "./shared.js";
import * as signin from "./signin.js";
import * as welcome from "./welcome.js";
import * as setup from "./setup.js";
import * as models from "./models.js";
import * as fixes from "./fixes.js";
import * as costs from "./costs.js";
import * as business from "./business.js";
import * as effects from "./effects.js";

const PAGES = {
  login: { draw: signin.draw, there: main => main.querySelector('input[type="password"]'), front: true },
  welcome: { draw: welcome.draw, front: true },
  setup: { draw: setup.draw, front: true },
  models: { draw: models.draw },
};
const broken = new Set();
const $ = id => document.getElementById(id);
const here = () => pageOf(location.hash);

// ---- our pages ---------------------------------------------------------------------------------------------------

/** What of the app's is on screen in place of our page `name`: its elements to replace, or null when it is not what
 *  we know (a newer app with a page of its own at that address). */
function placeOf(main, name) {
  const there = PAGES[name].there;
  if (there) return there(main) ? [...main.childNodes] : null;
  const empty = main.lastElementChild;
  return empty && empty.matches(".empty") ? [empty] : null;
}

function look() {
  const main = $("main"), name = here(), mine = Object.hasOwn(PAGES, name) && !broken.has(name) ? PAGES[name] : null;
  document.documentElement.classList.toggle("hcbc-front", !!(mine && mine.front));
  if (firstRun(name)) return;
  if (!mine) { fixes.page(main, name); return; }
  if (main.querySelector(":scope > .hcbc-page")) return;
  const place = placeOf(main, name);
  if (!place) return;
  const page = h("div", { class: `hcbc-page hcbc-${name}`, "data-page": name });
  try {
    mine.draw(page, PAGE.nav);                    // drawn before it goes in: a page that fails leaves the app's own
  } catch (e) {
    console.warn("community page", name, e);
    broken.add(name);
    document.documentElement.classList.remove("hcbc-front");
    return;
  }
  place[0].before(page);
  place.forEach(n => n.remove());
}

/** The first-run page comes before every other one, once. The address the member came for is kept. */
function firstRun(name) {
  const caps = app.G.boot && app.G.boot.capabilities;
  if (!S.state || !S.state.welcome || S.state.welcome.done || !caps || !caps.logged_in) return false;
  if (name === "welcome" || name === "setup" || name === "login" || broken.has("welcome")) return false;
  if (name === "store" || name === "build") wantNext(location.hash);
  location.replace("#/welcome");
  return true;
}

// ---- the main menu -----------------------------------------------------------------------------------------------
// "Models" stands with the app's smaller entries, before Settings. The app counts what fits before ours is in, and
// before the right side of the bar has its figures: what does not fit then goes into the app's "More" menu, or into one
// of ours when the app made none. Every redraw of the menu starts anew.

const ORDER = ["store", "positions", "vault", "mymarkets", "models", "settings"], SPILL = ["mymarkets", "vault", "models", "settings", "positions"];
let spilled = [], ownMenu = null, bars = null;

const link = () => {
  const on = here() === "models";
  return applyTip(h("a", { href: "#/models", class: "minor" + (on ? " on" : ""), "data-nav": "models" }, "Models"),
    "The models your robots think with: HyperC's and your own");
};
const rank = a => ORDER.indexOf(a.dataset.nav);
const inOrder = (box, a) => {
  const next = [...box.querySelectorAll("a[data-nav]")].find(x => rank(x) > rank(a) || x.dataset.nav === "support");
  if (next) next.before(a); else box.append(a);
};

function nav() {
  const bar = $("mainnav");
  if (!bar || !bar.firstElementChild) return;
  try {
    if (!bar.querySelector('[data-nav="models"], .hcbc-more') && !(spilled.length && spilled[0].bar === bar.firstElementChild)) {
      spilled = [];
      inOrder(bar, link());
    }
    fit(bar);
  } finally { if (bars) bars.takeRecords(); }                   // (our own changes are no news: they would call us for ever)
}

function fit(bar) {
  const tight = () => bar.clientWidth && bar.scrollWidth > bar.clientWidth + 1;
  if (!tight()) return;
  let more = bar.querySelector(".navmore");
  if (!more) { more = h("button", { class: "navmore hcbc-more", type: "button", "aria-haspopup": "menu", "aria-expanded": "false", tip: "More pages", onclick: ownMore }, "More ▾"); bar.append(more); }
  for (const id of SPILL) {
    if (!tight()) break;
    const a = bar.querySelector(`a[data-nav="${id}"]:not(.on)`);
    if (a) { a.remove(); spilled.push({ a, bar: bar.firstElementChild }); }
  }
  if (!bar.querySelector("a.minor")) bar.querySelectorAll('.navsep[data-sep="minor"]').forEach(e => e.remove());
}

/** What did not fit, in a menu at the end of the page. */
function fill(el) {
  for (const { a } of spilled) { a.setAttribute("role", "menuitem"); inOrder(el, a); }
}
const closeOwn = () => {
  if (!ownMenu) return;
  ownMenu.remove();
  ownMenu = null;
  document.querySelectorAll(".hcbc-more").forEach(b => b.setAttribute("aria-expanded", "false"));
};
function ownMore(e) {
  e.stopPropagation();
  if (ownMenu) { closeOwn(); return; }
  const more = e.currentTarget, r = more.getBoundingClientRect();
  ownMenu = h("div", { class: "navmenu", role: "menu", "data-hcbc": "", onkeydown: ev => { if (ev.key === "Escape") { closeOwn(); more.focus(); } },
    style: { top: `${Math.round(r.bottom + 6)}px`, left: `${Math.round(Math.min(r.left, innerWidth - 200))}px` } });
  fill(ownMenu);
  document.body.append(ownMenu);
  more.setAttribute("aria-expanded", "true");
  if (!e.detail) ownMenu.querySelector("a").focus();            // (opened with the keyboard)
  setTimeout(() => document.addEventListener("click", closeOwn, { once: true }), 0);
}
addEventListener("hashchange", closeOwn);

/** A menu the app opened at the end of the page: its "More" gets ours, the account menu what fits this edition. */
function menu(el) {
  if (el.matches(".acctmenu")) fixes.accountMenu(el, link);
  else if (!("hcbc" in el.dataset)) fill(el);
}

// ---- signing out -------------------------------------------------------------------------------------------------
// The app's Sign out ignores what became of the key at HyperC and leaves the last account's figures in the top bar. Ours
// takes the press before it. Without an account the same place offers the sign-in.

document.addEventListener("click", e => {
  const el = e.target instanceof Element && e.target.closest('button[data-acct="signout"]');
  if (!el || !S.state) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  if (!S.state.signed_in) { document.body.click(); location.hash = "#/login"; return; }
  document.body.click();                                          // (the menu closes: a dialog may follow)
  el.disabled = true;
  signin.signOut().catch(failed).finally(() => { el.disabled = false; });
}, true);

// ---- room for the page -------------------------------------------------------------------------------------------
// In a low window the console (300 px) leaves the page too little: it starts folded there, until the member opens it.
// This runs before the app draws the console, which reads the same entry.
try {
  const kept = JSON.parse(localStorage.getItem("hcb.console") || "{}");
  if (innerHeight < 760 && kept.min === undefined) localStorage.setItem("hcb.console", JSON.stringify({ ...kept, min: true }));
} catch { /* no storage: it starts open */ }

/** The top bar's data total takes 170 px to say "—" before the first data is there: community.css shows it only then. */
function data(box) {
  const v = box.querySelector(".dt-v");
  document.documentElement.classList.toggle("hcbc-data", !!v && v.textContent !== "—");
}

// a market's link opened while signed out: the app goes to the sign-in page and forgets it
addEventListener("hashchange", e => {
  if (here() !== "login") return;
  const old = new URL(e.oldURL).hash;
  if (["store", "build"].includes(pageOf(old))) wantNext(old);
});

// ---- start -------------------------------------------------------------------------------------------------------

function watch(el, options, fn) {
  const seen = new MutationObserver(fn);
  if (el) seen.observe(el, options);
  return seen;
}
const guarded = fn => (...a) => { try { fn(...a); } catch (e) { console.warn("community", e); } };

watch($("main"), { childList: true }, guarded(look));
bars = watch($("mainnav"), { childList: true }, guarded(nav));
watch(document.body, { childList: true }, guarded(list => {
  for (const m of list) for (const n of m.addedNodes) if (n instanceof Element && n.matches(".navmenu")) menu(n);
}));
if ($("mainnav")) new ResizeObserver(() => requestAnimationFrame(guarded(nav))).observe($("mainnav"));      // (the right side of the bar grew)
if ($("datatot")) watch($("datatot"), { childList: true }, guarded(() => data($("datatot"))));
fixes.watch(guarded);
effects.start();
business.watchConsole(guarded);
onState(guarded(look));
onState(guarded(nav));

// HyperC ended this computer's sign-in (on the dashboard, for example): the sign-in page says so. Somebody who is typing
// or has a dialog open is told above the page first, and goes there when they are ready. The app asks who is signed in
// every 30 seconds, but only we know why it changed: so the state is read again, also when the member comes back.
let wasIn = false;
const LOOK_MS = 30000;
const busyNow = () => !!document.querySelector("#overlay > *")
  || [...document.querySelectorAll("#main input:not([type=checkbox], [type=radio], [type=search]), #main textarea, #bizchat textarea")].some(e => e.value && typed.has(e));
const typed = new WeakSet();
document.addEventListener("input", e => { if (e.isTrusted) typed.add(e.target); }, true);
onState(guarded(() => {
  if (!S.state) return;
  const caps = (app.G.boot || {}).capabilities || {};
  const before = wasIn || caps.logged_in && !caps.skipped;
  wasIn = S.state.signed_in;
  if (S.state.signed_in) { document.querySelector(".hcbc-ended")?.remove(); return; }
  if (!before || S.state.signin.state !== "failed" || here() === "login") return;
  if (!busyNow()) { restart("#/login"); return; }
  if (document.querySelector(".hcbc-ended")) return;
  document.body.append(h("div", { class: "banner warn hcbc-ended", role: "alert" }, h("div", { class: "grow" }, h("b", null, "You are signed out. "), S.state.signin.words),
    h("button", { class: "btn sm primary", tip: "Go to the sign-in page. What you typed here and did not save is lost.", onclick: () => restart("#/login") }, "Sign in again")));
}));
const again = () => { if (wasIn && !document.hidden) loadState(); };
setInterval(again, LOOK_MS);
document.addEventListener("visibilitychange", again);

loadState().then(guarded(() => {
  costs.start(); look(); nav();
  const words = here() === "login" ? "" : saidBeforeReload();
  if (words) toast(words, "success", 6000);
}));
