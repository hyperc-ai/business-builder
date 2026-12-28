// The first-run page (#/welcome), once after the first sign-in or skip: what robots can reach on this computer, what the
// app may send to HyperC (one switch, off), the robots' browser. Settings has all of it later.
import { api, h, busyButton } from "../../static/js/core.js";
import * as engine from "./engine.js";
import * as plans from "./plans.js";
import * as share from "./share.js";
import * as unrestricted from "./unrestricted.js";
import { S, browserFact, isolationFact, loadState, needsSecond, noModel, press, put, setState, spinner, takeNext, whileHere, wordsOf } from "./shared.js";

export function draw(page) {
  const body = h("div", { class: "hcbc-front-box" });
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
    const error = h("div", { class: "banner error", role: "alert", hidden: true });
    const last = h("button", { class: "btn primary hcbc-big", onclick: e => go(e) });
    const label = () => { last.textContent = needsSecond() ? "Next: choose a second model" : noModel() ? "Next: choose a model" : "Open Business Builder"; };
    label();
    whileHere(label);
    const tell = err => { put(error, h("div", null, wordsOf(err))); error.hidden = false; };
    const go = async e => {
      const btn = e.currentTarget;
      await busyButton(btn, async () => {
        try { setState(await api("community/welcome", { body: {} })); }
        catch (err) { tell(err); return; }
        location.replace(noModel() || needsSecond() ? "#/setup" : takeNext() || "#/");
      });
    };
    put(body, h("h1", null, "Before you start"),
      h("p", { class: "dim" }, "Choose what your robots think with. You can leave the rest as it is and change it in Settings."),
      h("section", { class: "card", "aria-label": "This computer" }, h("h2", null, "Robots on this computer"), isolationFact(), browserFact()),
      plans.section(), engine.section(), unrestricted.section(),
      share.section(),
      error,
      h("div", { class: "row spread" }, h("span", { class: "small dim" }, "You can change all of this in Settings."),
        last));
  }
  paint();
  whileHere(paint);
  put(page, body);
}
