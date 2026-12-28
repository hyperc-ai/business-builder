// The card "HyperC connection" on Settings: which account this computer is signed in to, and how to sign in again, use
// another account, replace the key or sign out. After a change the page starts anew on Settings: the app reads who is
// signed in only once, when it starts.
import { api, h, ago, onLeave } from "../../static/js/core.js";
import { S, loadState, fact, press, put, restart, sayAfterReload, whileHere } from "./shared.js";
import { keyForm, openSignIn, signOut, waiting } from "./signin.js";

const POLL_MS = 1500;

export function card() {
  const box = h("div", null);
  const at0 = (S.state.connection || {}).at;
  let url = "", other = false, open = false, timer = 0, sig = "";
  const form = keyForm(() => loadState(), { label: "Use this key" });
  onLeave(() => clearTimeout(timer));

  const start = another => press(async () => { other = another; open = false; url = await openSignIn(); draw(true); });
  const cancel = press(async () => { await api("community/signin/cancel", { body: {} }); url = ""; await loadState(); });
  const toggle = () => { open = !open; draw(true); if (open) form.input.focus({ preventScroll: true }); };

  function connected(st, c) {
    const offered = st.signin.offered, when = c.at ? `, ${ago(c.at)}` : "";
    const how = c.by === "page" ? `Signed in on HyperC's page${when}. HyperC knows this computer as ${c.device}.` : `Connected with a P34 key that was pasted here${when}.`;
    return [fact("good", st.account ? `Connected as @${st.account.username}` : "Connected", how),
      st.signin.state === "failed" ? h("p", { class: "small neg", role: "alert" }, st.signin.words) : null,
      h("div", { class: "row" },
        offered ? h("button", { class: "btn", type: "button", "data-again": "", tip: "Get a new key for this computer on HyperC's page. The key from the last sign-in ends.", onclick: start(false) }, "Sign in again") : null,
        offered ? h("button", { class: "btn", type: "button", "data-other": "", tip: "Connect this computer to a different HyperC account", onclick: start(true) }, "Use another account") : null,
        h("button", { class: "btn", type: "button", "data-replace": "", "aria-expanded": String(open), tip: "Paste another P34 key, of this account or another one", onclick: toggle }, "Replace the key"),
        h("button", { class: "btn ghost", type: "button", tip: "Sign out on this computer. Your businesses stay.", onclick: press(() => signOut()) }, "Sign out")),
      open ? form.el : null,
      h("p", { class: "tiny muted hcbc-last" }, "Your businesses stay when you change the account. From then on HyperC charges the new one.",
        offered ? null : " Another account: paste its key here.")];
  }

  function draw(force = false) {
    const st = S.state, c = st.connection || {};
    clearTimeout(timer);
    if (st.signed_in && c.at !== at0) {
      sayAfterReload(st.account ? `Connected as @${st.account.username}.` : "Connected to HyperC.");
      restart("#/settings");
      return;
    }
    if (st.signin.state === "waiting") timer = setTimeout(() => { if (box.isConnected) loadState(); }, POLL_MS);
    const now = JSON.stringify([st.signed_in, st.account, st.signin, c, url]);
    if (!force && now === sig) return;                        // (nothing new: a key half typed stays)
    sig = now;
    const typing = document.activeElement === form.input;
    put(box, st.signin.state === "waiting" ? [other ? h("p", { class: "small" }, "On HyperC's page, press “Not you? Use another account” first.") : null,
      waiting(st, url, start(other), cancel)]
      : st.signed_in ? connected(st, c)
        : [fact("off", "Not connected", "You use this app without a HyperC account. Sign in to use HyperC's models and Market Store, and to choose HyperC's engine. Your businesses stay."),
          h("a", { class: "btn", href: "#/login" }, "Sign in to HyperC")]);
    if (typing && form.input.isConnected) form.input.focus({ preventScroll: true });
  }
  draw(true);
  whileHere(() => { if (box.isConnected) draw(); });
  return h("section", { class: "card", "aria-label": "HyperC connection" }, h("h3", null, "HyperC connection"), box);
}
