// The first-run page (#/welcome), once after the first sign-in or skip: what robots can reach on this computer, what the
// app may send to HyperC (three choices, all off), the robots' browser. Settings has all of it later.
import { api, h, busyButton, sw } from "../../static/js/core.js";
import * as engine from "./engine.js";
import * as plans from "./plans.js";
import * as share from "./share.js";
import * as unrestricted from "./unrestricted.js";
import { S, browserFact, isolationFact, loadState, needsSecond, noModel, press, put, setState, spinner, takeNext, whileHere, wordsOf } from "./shared.js";

/** The three choices: the setting's name in the app, and exactly what goes to HyperC when it is on. */
export const PRIVACY = [
  ["telemetry", "Send market figures to HyperC",
    "HyperC learns which markets you run, and when you claim, pause or delete one. Every hour it gets each market's totals for real-money trades: how many, the money in them, the profit made and expected. A new business on another member's market also shares the results of its finished trades with that member, without your name."],
  ["improvements_send", "Send my robots' ideas for the product at once",
    "When a robot proposes an improvement, its text goes to HyperC, with the name, market and stage of the business it is about. When this is off, each idea waits on the Support page until you send it."],
  ["auto_escalate", "Report repeated P34 failures to HyperC",
    "When P34 keeps failing on its side, HyperC gets the business's name, its market, the error, and the robot's notes about it. Your data files are not sent. When this is off, you are told and can send it yourself."],
];

export function draw(page) {
  const body = h("div", { class: "hcbc-front-box" });
  const choice = {};
  let built = false;
  const paint = () => {
    if (built || !page) return;
    if (!S.state) {
      put(body, S.error ? [h("div", { class: "banner error", role: "alert" }, h("div", null, S.error)), h("button", { class: "btn", onclick: press(() => loadState()) }, "Try again")]
        : h("div", { class: "hcbc-wait", role: "status" }, spinner(), h("span", { class: "dim" }, "Looking at this computer")));
      return;
    }
    built = true;
    build();
  };
  function build() {
    const st = S.state, error = h("div", { class: "banner error", role: "alert", hidden: true });
    for (const [k] of PRIVACY) choice[k] = !!(st.privacy && st.privacy[k]);
    const last = h("button", { class: "btn primary hcbc-big", onclick: e => go(e) });
    const label = () => { last.textContent = needsSecond() ? "Next: choose a second model" : noModel() ? "Next: choose a model" : "Open Business Builder"; };
    label();
    whileHere(label);
    // a switch is saved when it is pressed: the page may be left by another way than its button
    const save = async (k, v) => {
      choice[k] = v;
      say();
      try { await api("settings", { body: { [k]: v } }); st.privacy = { ...st.privacy, [k]: v }; }
      catch (err) { tell(err); }
    };
    const sent = h("p", { class: "small dim" });
    const say = () => { sent.textContent = (PRIVACY.some(([k]) => choice[k]) ? "Only what is turned on below is sent." : "All three are off. Nothing below is sent unless you turn it on.")
      + (st.signed_in ? ` The services you use with your account, such as ${st.engine && st.engine.in_force === "local" ? "" : "P34 and "}HyperC's models, get what they need to do their work.` : ""); };
    say();
    const tell = err => { put(error, h("div", null, wordsOf(err))); error.hidden = false; };
    const go = async e => {
      const btn = e.currentTarget;
      await busyButton(btn, async () => {
        try { setState(await api("community/welcome", { body: choice })); }
        catch (err) { tell(err); return; }
        location.replace(noModel() || needsSecond() ? "#/setup" : takeNext() || "#/");
      });
    };
    put(body, h("h1", null, "Before you start"),
      h("p", { class: "dim" }, "Choose what your robots think with. You can leave the rest as it is and change it in Settings."),
      h("section", { class: "card", "aria-label": "This computer" }, h("h2", null, "Robots on this computer"), isolationFact(), browserFact()),
      plans.section(), engine.section(), unrestricted.section(),
      h("section", { class: "card", "aria-label": "What is sent to HyperC" }, h("h2", null, "What may be sent to HyperC"),
        sent,
        PRIVACY.map(([k, label, words]) => {
          const el = sw(label, choice[k], v => save(k, v));
          el.querySelector("input").setAttribute("aria-describedby", `hcbc-${k}`);
          return h("div", { class: "hcbc-choice" }, el, h("div", { class: "small dim", id: `hcbc-${k}` }, words));
        })),
      share.section(),
      error,
      h("div", { class: "row spread" }, h("span", { class: "small dim" }, "You can change all of this in Settings."),
        last));
  }
  paint();
  whileHere(paint);
  put(page, body);
}
