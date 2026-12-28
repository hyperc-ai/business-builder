// The sign-in page (#/login), in place of the app's own: sign in on HyperC's page, or paste a P34 key, or go on without
// an account. The sign-in itself is the backend's (signin.py): this page opens the address it is given and waits.
import { api, h, toast, modal, busyButton, copyButton, onLeave, safeUrl } from "../../static/js/core.js";
import * as app from "../../static/js/app.js";
import { S, left_out, loadState, onState, press, put, restart, saidBeforeReload, sayAfterReload, spinner, takeNext, whileHere, wordsOf } from "./shared.js";

const POLL_MS = 1500, AGAIN_MS = 12000;
const DASHBOARD = "https://api.hyperc.com/app/dashboard";

/** The console's dashboard, where keys are made: the app's own link to it when it has one. */
function dashboard() {
  const items = ((app.G.boot || {}).account || {}).items || [];
  return safeUrl((items.find(i => i.id === "console") || {}).href) || DASHBOARD;
}

/** Where the member goes from here: the first-run page once, then the address they wanted, else their businesses. */
export function enter() {
  if (S.state && !S.state.welcome.done) return restart("#/welcome");
  restart(takeNext() || "#/");
}

/** Sign out: HyperC is told first, so this computer's key ends there too. The page says what came of it. Robots that
 *  work on HyperC's models stop with it: the backend says how many (409), and the member is asked first. */
export async function signOut(stop = false) {
  let r;
  try { r = await api("logout", { body: stop ? { stop_robots: true } : {} }); }
  catch (e) {
    if (e.status !== 409 || stop) throw e;
    return askToStop(e);
  }
  sayAfterReload(r && r.words);
  restart("#/login");
}

function askToStop(e) {
  return new Promise(done => {
    const close = modal(h("div", { class: "hcbc-dialog" }, h("h2", null, "Sign out?"),
      h("p", null, wordsOf(e)),
      h("p", { class: "small dim" }, "Your businesses and their files stay. Afterwards robots need a model of your own, or you sign in again."),
      h("div", { class: "mfoot" }, h("button", { class: "btn ghost", tip: "Close this. Robots go on.", onclick: () => close() }, "Stay signed in"),
        h("button", { class: "btn danger", tip: "Stop the robots that use HyperC's models, then sign out on this computer", onclick: press(() => signOut(true)) }, "Sign out"))),
    { onClose: () => done() });
  });
}

/** The field for a pasted P34 key: {el, input, wrong()}. `done` runs once HyperC took the key. */
export function keyForm(done, { label = "Use this key", primary = false } = {}) {
  const input = h("input", { type: "password", id: "hcbc-key", autocomplete: "off", spellcheck: "false", placeholder: "test-…",
    "aria-describedby": "hcbc-key-hint" });
  const error = h("div", { class: "small neg", role: "alert", id: "hcbc-key-error" });
  const go = h("button", { class: "btn" + (primary ? " primary" : ""), type: "submit", "data-paste": "", tip: "Check the key with HyperC and keep it encrypted on this computer" }, label);
  const el = h("form", { class: "hcbc-keyform", novalidate: true, onsubmit: async e => {
    e.preventDefault();
    await busyButton(go, async () => {
      error.textContent = input.value.trim() ? "" : "Paste your key first.";
      if (!error.textContent) {
        try { await api("login", { body: { p34_key: input.value.trim() } }); }
        catch (err) { error.textContent = keyWords(err); }
      }
      if (error.textContent) { input.focus(); return; }
      input.value = "";
      await done();
    });
  } },
  h("div", { class: "field" }, h("label", { for: "hcbc-key" }, "P34 key"), h("div", { class: "row" }, h("div", { class: "grow" }, input), go), error,
    h("div", { class: "hint", id: "hcbc-key-hint" }, "It is kept encrypted on this computer. ",
      h("a", { href: dashboard(), target: "_blank", rel: "noopener noreferrer" }, "Find or make one on your dashboard ↗"))));
  return { el, input, go, wrong: () => !!error.textContent };
}

/** While the member signs in on HyperC's page: what to do, and the page's address for a browser that did not open. */
export function waiting(st, url, start, cancel) {
  return [
    h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("div", null, h("b", null, "Waiting for you to sign in"), h("div", { class: "small dim" }, st.signin.words))),
    h("div", { class: "row" },
      h("button", { class: "btn", type: "button", "data-first": "", tip: "Open HyperC's sign-in page again. The page opened before stops working.", onclick: start }, "Open the page again"),
      h("button", { class: "btn ghost", type: "button", tip: "Stop waiting for the sign-in", onclick: cancel }, "Cancel")),
    url ? h("div", { class: "small dim hcbc-noopen" }, h("span", null, "No page opened? Copy the address into your browser."),
      copyButton("Copy the address", "Copy the address of HyperC's sign-in page", () => url, { cls: "btn sm", done: "Copied. Paste it into your browser." })) : null];
}

/** Open HyperC's sign-in page; its address. (The desktop app sends it to the member's own browser.) */
export async function openSignIn() {
  const url = safeUrl((await api("community/signin", { body: {} })).url) || "";
  if (url) window.open(url, "_blank", "noopener");
  await loadState();
  return url;
}

export function draw(page) {
  const skipped = !!(app.G.boot && app.G.boot.capabilities.skipped);
  const card = h("section", { class: "card", "aria-labelledby": "hcbc-with" });
  let url = "", keyOpen = false, timer = 0, sig = "";
  const form = keyForm(() => loadState());                   // (next() sees who is signed in and goes in)

  const poll = ms => { clearTimeout(timer); timer = setTimeout(async () => { if (page.isConnected) await loadState(); }, ms); };
  onLeave(() => clearTimeout(timer));

  const start = press(async () => {
    url = await openSignIn();
    paint();
    focus("[data-first]");
  });
  const cancel = press(async () => {
    await api("community/signin/cancel", { body: {} });
    url = "";
    await loadState();
    focus("[data-first]");
  });
  const focus = sel => { const el = card.querySelector(sel); if (el) el.focus({ preventScroll: true }); };

  const keyChoice = () => h("details", { class: "hcbc-quiet", open: keyOpen || form.wrong(), ontoggle: e => { keyOpen = e.currentTarget.open; } },
    h("summary", null, "Use a P34 key instead"), keyField(false));
  const keyField = primary => { form.go.classList.toggle("primary", primary); return form.el; };

  function choices(st) {
    const s = st.signin;
    if (s.state === "waiting") return waiting(st, url, start, cancel);
    const note = s.words ? h("p", { class: "small hcbc-note" + (s.state === "failed" ? " neg" : " dim"), role: s.state === "failed" ? "alert" : "status" }, s.words) : null;
    if (!s.offered) return [note, keyField(true)];
    return [note,
      h("button", { class: "btn primary hcbc-big", "data-first": "", tip: "Open HyperC's sign-in page in your browser", onclick: start }, "Sign in with HyperC"),
      h("p", { class: "hint" }, "HyperC's page opens in your browser. This app never sees your password."),
      keyChoice()];
  }

  function paint(force = false) {
    const st = S.state;
    const now = JSON.stringify([st && [st.signed_in, st.account, st.signin], S.error, url]);
    if (!force && now === sig) return next(st);             // (nothing new: what the member types or reads stays)
    const typing = document.activeElement === form.input;
    sig = now;
    const name = st && st.account ? `@${st.account.username}` : "";
    put(card, h("h2", { id: "hcbc-with" }, "With a HyperC account"),
      !st && !S.error ? h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Asking whether HyperC can be reached"))
        : !st ? [h("div", { class: "banner error", role: "alert" }, h("div", null, S.error)),
          h("button", { class: "btn", "data-first": "", onclick: press(() => loadState()) }, "Try again")]
          : st.signed_in ? [h("p", { role: "status" }, name ? `You are signed in as ${name}.` : "You are signed in."),
            h("div", { class: "row" }, h("button", { class: "btn primary", "data-first": "", onclick: () => enter() }, "Go to your businesses"),
              h("button", { class: "btn ghost", tip: "Sign out on this computer. Your businesses stay.", onclick: press(() => signOut()) }, "Sign out"))]
            : [h("p", { class: "small dim" }, "Robots can use HyperC's models, and the Market Store's markets are open to you. HyperC's engine, called P34, learns from your past offers and results, then picks what to buy and how much. " + (here() ? "Until you choose it in Settings, the model on this computer does this for free. " : "") + "HyperC charges what you use to your account."),
              choices(st),
              h("p", { class: "small dim hcbc-foot" }, "No account yet? ", h("a", { href: safeUrl(app.G.boot && app.G.boot.register_url) || DASHBOARD, target: "_blank", rel: "noopener noreferrer" }, "Register on hyperc.com ↗"))]);
    if (typing) form.input.focus({ preventScroll: true });
    next(st);
  }
  /** What the page does by itself: follow a sign-in, go in once it is done, look again for a HyperC out of reach. */
  function next(st) {
    clearTimeout(timer);
    if (!st) return;
    if (st.signed_in && was_out) { was_out = false; toast("You are signed in.", "success"); enter(); return; }
    was_out = !st.signed_in;
    if (st.signed_in) return;
    if (st.signin.state === "waiting") poll(POLL_MS);
    else if (!st.signin.offered) poll(AGAIN_MS);
  }
  let was_out = !!(S.state && !S.state.signed_in);

  const local = () => (S.state && S.state.engine && S.state.engine.in_force === "local" && S.state.engine.local) || null;
  const broken = () => !!local() && ["missing", "failed"].includes(local().state);
  const here = () => !!local() && !broken();
  const thinks = h("li"), chooser = h("li");
  // (both depend on this computer, and are said again when the state arrives)
  const sayHere = () => {
    thinks.textContent = `Robots think with your ${left_out("claude") ? "ChatGPT plan" : "ChatGPT or Claude plan"}, a key of your own, or a model on this computer such as Ollama. You pay the provider.`;
    chooser.textContent = broken() ? (local().state === "missing" ? local().words : "The model on this computer did not start. Settings says what to do.")
      : here() ? "A new model on this computer picks what to buy and how much. It is free, was tested on simulated markets only, and can be wrong. HyperC's engine is not there."
        : "HyperC's engine is not there. A simple model on this computer scores your trades instead. It does not pick what to buy or how much.";
  };
  sayHere();
  whileHere(sayHere);
  const without = h("section", { class: "card", "aria-labelledby": "hcbc-without" }, h("h2", { id: "hcbc-without" }, "Without an account"),
    h("ul", { class: "small dim" },
      thinks,
      h("li", null, "You describe your own market. From the Market Store only the open markets work, by their id."),
      chooser,
      h("li", null, "HyperC's data sources are not there. Robots collect data over your internet connection."),
      h("li", null, "You can sign in later. Your businesses stay.")),
    h("button", { class: "btn", tip: "Use the app with your own models and no HyperC account", onclick: press(async () => {
      if (S.state && S.state.signin.state === "waiting") await api("community/signin/cancel", { body: {} });
      if (!skipped) await api("skip", { body: {} });
      if (!S.state) await loadState();
      enter();
    }) }, skipped ? "Go on without an account" : "Continue without an account"));

  const words = saidBeforeReload();
  put(page, h("div", { class: "hcbc-front-box" },
    words ? h("div", { class: "banner info", role: "status" }, h("div", null, words)) : null,
    h("h1", null, "Business Builder"),
    h("p", { class: "dim" }, "Robots on this computer run your businesses: they find offers, reject most of them, and learn from the results. This is the open community edition. The robots work only while this computer is on."),
    h("div", { class: "grid g2" }, card, without)));
  paint(true);
  onLeave(onState(() => { if (page.isConnected) paint(); }));
}

/** The app's words for a refused key are short: what to do is added. */
function keyWords(e) {
  if (e.status === 401) return "HyperC does not know this key. It may have been removed. Copy a key from your dashboard and try again.";
  if (e.status === 422) return "This is not a P34 key. A key starts with test-, profit- or free-. Copy it again and paste all of it.";
  return wordsOf(e);
}
