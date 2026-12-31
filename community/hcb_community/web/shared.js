// What the community edition's page parts share: the state the backend tells (GET /api/community/state) and a few
// small helpers. Everything is drawn with the app's own helpers and classes, so it looks like the rest of the app.
import { api, h, busy, bar, onLeave } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";

export const S = { state: null, error: "" };
const KEPT = "hcbc.seen";                       // what the last visit knew: no hidden thing flashes up before the answer
const SAID = "hcbc.said", NEXT = "hcbc.next";    // words and an address that outlive one reload of the page
const watchers = new Set();

/** The children of `el` replaced by `kids`. The left-out ones (null, false) are skipped. */
export const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false));

/** The part of an address that names the page: "#/models?x=1" → "models", "#/store/some-market" → "store". */
export const pageOf = hash => String(hash || "").replace(/^#\/?/, "").split(/[/?]/)[0];

/** An error in words. A request that got no answer at all has only the browser's ("Failed to fetch"). */
export function wordsOf(e) {
  if (e && e.name === "TypeError" && /fetch|network|load failed/i.test(e.message)) return "Business Builder did not answer. If it was closed, start it again, then try again.";
  return String((e && e.message) || e || "Something went wrong. Try again.");
}

/** What a button of ours does: once at a time, and an error is said in words. */
export const press = fn => busy(async e => {
  try { return await fn(e); }
  catch (err) { throw err && err.name === "TypeError" ? new Error(wordsOf(err)) : err; }
});

/** Ask the backend for its state. Whoever watches is told, also when there was no answer. */
export async function loadState() {
  try {
    S.state = await api("community/state");
    S.error = "";
  } catch (e) {
    S.error = wordsOf(e);
  }
  changed();
  return S.state;
}

export function setState(state) { S.state = state; S.error = ""; changed(); }

function changed() {
  if (S.state) {
    mark(S.state);
    keep(localStorage, KEPT, JSON.stringify({ hidden: S.state.hidden, signed_in: S.state.signed_in }));
  }
  for (const fn of [...watchers]) { try { fn(); } catch (e) { console.warn("community", e); } }
}

/** Run `fn` at every news of the state. The answer ends it. */
export function onState(fn) { watchers.add(fn); return () => watchers.delete(fn); }

/** The same for a page of ours: it ends when the member leaves it. */
export function whileHere(fn) { onLeave(onState(fn)); }

/** <html> says what this edition leaves out; community.css hides it. */
function mark(state) {
  const root = document.documentElement.classList;
  for (const c of [...root]) if (c.startsWith("hcbc-no-")) root.remove(c);
  for (const f of state.hidden || []) root.add(`hcbc-no-${String(f).replace(/[^a-z_]/g, "")}`);
  root.toggle("hcbc-signed-out", !state.signed_in);
}
try { const seen = JSON.parse(localStorage.getItem(KEPT)); if (seen) mark(seen); } catch { /* no storage, or a first visit */ }

export const left_out = feature => !!(S.state && (S.state.hidden || []).includes(feature));

export const out = () => !!(S.state && !S.state.signed_in);
/** Without an account and on models of the member's own: the app's credits count nothing, its caps stop nothing. */
export const ownOnly = () => out() && ((app.G.boot || {}).capabilities || {}).llm_provider === "hub";

/** Robots have nothing to think with: no own model, no DeepSeek key, and no account HyperC's models can be charged to. */
export function noModel() {
  const b = app.G.boot || {};
  return !S.state.own_models && !(b.settings || {}).byok_key_set && (!S.state.signed_in || !!(b.capabilities || {}).free_key);
}

/** Robots run in Claude Code, and the Business chat and the short calls between the steps have no model yet, or only ones
 *  that failed their test. */
export function needsSecond() {
  const b = app.G.boot || {};
  return !!(S.state && (S.state.agents || {}).robots === "claude") && !S.state.own_small && !(b.settings || {}).byok_key_set
    && (!S.state.signed_in || !!(b.capabilities || {}).free_key);
}

/** Signed in, the app's older switch is on "my own DeepSeek key", and there is no such key. */
export function noKey() {
  const b = app.G.boot || {};
  return !!S.state.signed_in && !(b.capabilities || {}).free_key && (b.capabilities || {}).llm_provider === "byok" && !(b.settings || {}).byok_key_set;
}

export function keep(store, key, value) { try { value === null ? store.removeItem(key) : store.setItem(key, value); } catch { /* no storage */ } }
function take(key) {
  try { const v = sessionStorage.getItem(key); sessionStorage.removeItem(key); return v || ""; } catch { return ""; }
}
export const sayAfterReload = words => keep(sessionStorage, SAID, words || null);
export const saidBeforeReload = () => take(SAID);
/** The address the member wanted when the app sent them to the sign-in page (a market's link). */
export const wantNext = hash => keep(sessionStorage, NEXT, hash);
export const takeNext = () => { const n = take(NEXT); return /^#\/[\w\-/?=&.%]*$/.test(n) ? n : ""; };

/** Open `hash` as a fresh start of the page. The app reads who is signed in once, when it starts: its wallet, plan,
 *  ideas and list of businesses would stay the last account's. */
export function restart(hash) {
  history.replaceState(null, "", hash);
  location.reload();
}

export const spinner = () => h("span", { class: "hcbc-spin", "aria-hidden": "true" });

/** One line about this computer: a coloured dot with its word, the words, and what can be done. */
export function fact(kind, title, words, ...more) {
  return h("div", { class: `hcbc-fact ${kind}` }, h("span", { class: "hcbc-dot", "aria-hidden": "true" }),
    h("div", { class: "grow" }, h("b", null, title), h("div", { class: "small dim" }, words), ...more));
}

/** The robots' browser: whether it is there, the download with its progress. It follows the download by itself. */
export function browserFact(instead = () => "") {
  const el = h("div", { class: "hcbc-browser", "aria-live": "polite" });
  let timer = 0;
  const later = () => { clearTimeout(timer); timer = setTimeout(async () => { if (el.isConnected) await loadState(); }, 1200); };
  const draw = () => {
    const b = S.state && S.state.browser;
    if (!b) return;
    const go = label => h("button", { class: "btn sm", tip: "Download the browser into this app's own folder. Your own browser is not touched.",
      onclick: press(async () => { setState(await api("community/browser/install", { body: {} })); }) }, label);
    const words = (b.state === "missing" && instead()) || b.words, sig = JSON.stringify([b, words]);
    if (el._sig !== sig) {
      el._sig = sig;
      put(el, fact({ ready: "good", installing: "wait", missing: words === b.words ? "warn" : "off", failed: "bad" }[b.state] || "warn", "The robots' browser", words,
        b.state === "installing" ? h("div", { class: "hcbc-progress", role: "progressbar", "aria-label": "Download of the robots' browser",
          "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(b.percent || 0) }, bar(b.percent || 0, true),
          h("span", { class: "tiny muted" }, b.percent ? `${b.percent}%` : "Starting")) : null,
        b.state === "missing" ? h("div", { class: "row" }, go("Download it now")) : null,
        b.state === "failed" ? h("div", { class: "row" }, go("Try again")) : null));
    }
    if (b.state === "installing") later();
  };
  draw();
  whileHere(draw);
  onLeave(() => clearTimeout(timer));
  return el;
}

/** How far the robots are kept apart from the member's own files. */
export function isolationFact() {
  const i = (S.state && S.state.isolation) || {};
  return i.words ? fact(i.mode === "jail" ? "good" : "warn", i.mode === "jail" ? "Robots are kept apart from your files" : "Robots can reach your files",
    i.words) : null;
}
