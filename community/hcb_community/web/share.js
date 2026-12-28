// What the member agrees to send to HyperC: its part of the first-run page (section), its card on Settings (card). One switch,
// off, for all of it, and below it what that is; an example made from this computer's real data before any yes;
// what waits and what was sent, to read and to remove. The backend is share.py.
import { api, h, ago, modal, sw, toast, untilCoarse } from "../../static/js/core.js";
import { S, loadState, press, put, setState, spinner, whileHere, wordsOf } from "./shared.js";

const SWITCH = "Help HyperC improve trading models";
const VERSION = 2;                                              // of the words here: share.py's CONSENT_VERSION. A yes is to these

/** The app's own words for its older switch. */
export const RULES = [
  [/^Off by default while the app's telemetry switch \(Settings\) is off\.$/, `Off by default while “${SWITCH}” (Settings) is off.`],
  [/\(your telemetry switch is off\)/, `(“${SWITCH}” is off)`],
  [/\(Settings → Improvement proposals to HyperC\)/, `(Settings → “${SWITCH}”)`],
  [/^Change it in Settings → Improvement proposals to HyperC\. .*$/, `Change it with “${SWITCH}” in Settings. It holds back agents that follow their guide. It is not a lock.`],
  [/ — and never results from before sharing was on\.$/, `. If “${SWITCH}” turned sharing on, results from before that are sent too.`],
];
/** The app's switches for single parts of it: ours stands for all of them, so they are not shown a second time. */
const SINGLE = /^(?:Send market telemetry|Escalate repeated P34-side failures|Your agents send improvement proposals)/;
export const PARTS = [["label.switch", el => {
  if (!SINGLE.test(el.textContent) || el.matches(".hcbc-gone")) return;
  const field = el.closest(".field"), hint = el.nextElementSibling;
  (field || el).classList.add("hcbc-gone");
  if (/^Your agents/.test(el.textContent)) el.after(h("p", { class: "small dim" }, `Whether they are sent at once belongs to “${SWITCH}” at the top of this page.`));
  if (/^Send market telemetry/.test(el.textContent) && hint && hint.matches(".hint")) hint.textContent = `Market figures belong to “${SWITCH}” at the top of this page.`;
}]];

const API = "community/share";
// [its key, its name, what it is]. The first three are made, shown and held back by share.py; the app sends the others itself. The trades
// on other members' markets follow the switch for market figures.
const WHAT = [
  ["description", "Business descriptions", "what your businesses buy and sell, with the limits and budgets written there"],
  ["code", "Code robots wrote", "the programs that collect data, prepare it and watch your orders, with their instructions and how often they run. The collected data is not sent"],
  ["conversation", "Robots' conversations", "the robots' instructions, their thinking, the commands they ran and what they said, with what you told them. Your Business chat and HyperC Bot are never sent"],
  ["telemetry", "Market figures", "which markets you run, with the names of your own; when you add, start, pause, publish or delete a business, when it begins to collect data or to buy, and once a day that it runs; and every hour each market's totals: how many businesses and for how long, the trades with real money, the money in them, the profit made and expected"],
  ["trades", "Trades on other members' markets", "the member whose market it is gets, for each finished trade, the day, the money in it, and the quantity, prices and result of each item, also for trades that finished before you turned this on. It goes through HyperC and without your name. You can turn it off for each business on its Settings tab"],
  ["improvements_send", "Your agents' ideas for the product", "the text of an idea and later comments on it, with the name, market and stage of the business it is about"],
  ["auto_escalate", "Problems with P34", "when it keeps failing, or when a robot asks HyperC to look at a calculation: the error, what P34 answered, the size of the request, the name, market and state of the business, the titles of your open questions about it, and the robot's notes. Your data files are not sent"],
];
const KINDS = WHAT.slice(0, 3);
const NAMES = Object.fromEntries(WHAT.map(([k, name]) => [k, name]));
const TAKEN = { secret: "passwords and keys", email: "e-mail addresses", path: "folder names", phone: "phone numbers", bank: "card and account numbers",
  address: "internet addresses", account: "account names", name: "your names", person: "id numbers" };
const INTRO = "HyperC uses descriptions, code and conversations to train and improve its models, and may publish those models. People at HyperC who work on them can read them. HyperC keeps these three for one year at most and does not sell or publish them. The totals of a market can be shown on its card in the Market Store, also when you are the only one who runs it, and HyperC uses them to set prices. The app works the same if you leave this off.";
const HELD = "What ChatGPT or Claude made is not sent. The terms of OpenAI and Anthropic restrict training other companies' models on what their models write. If a business used one of them, its description and code are not sent either. The same holds when the app does not know who wrote them, as in a business that an agent made or that is older than this version.";
const CANNOT = ["Before descriptions, code and conversations are sent, the app removes your saved keys and passwords, e-mail addresses and the names of your folders. ", ["b", "It cannot find everything."],
  " Names of people and companies, addresses, and a password in an unusual place can remain. Do not turn this on if your businesses handle other people's private data or anything you must keep secret."];
const STAYS = "When you turn this off, HyperC is asked to delete the totals of your markets, which works only while you are signed in. The record of which markets you ran and when stays there, and so do ideas and reports that were sent. Trades that were shared with other members stay until you press “Forget my shared trades” on the business's Settings tab.";
const HOW = ["Descriptions, code and conversations are sent without your name or account, under a random number. HyperC does not keep your internet address with them, but its web server's log has the address and the time for about two weeks. A description can still show who you are.",
  "Each of them waits 24 hours on this computer. You can read it and remove it. You can turn this off at any time, and delete what was sent. HyperC moves it to a storage server, and deleting it there can take a few days. Copies in backups can stay longer. What a model has already learned from it cannot be taken back. If you delete this app's folder first, the app can no longer ask HyperC to delete it, and it stays until its year is over.",
  "The others do not wait. When you are signed in, HyperC knows which account they come from. When you are not, only the events of your markets and ideas go, with a fixed number of this installation, and ideas also with the e-mail address and name you gave in Support.",
  STAYS,
  "While this is off, each idea waits on the Support page until you send it, and you are told of problems with P34 and can report them yourself."];

const mine = () => (S.state && S.state.share) || {};
const told = view => { setState({ ...S.state, share: { ...mine(), switch: view.switch, left_out: view.left_out, kinds: view.kinds, on: view.on, words: view.words, own_switch: view.own_switch, offered: view.offered, ask_again: view.ask_again, forget: view.forget } }); return view; };
const size = n => (n < 1000 ? `${n} bytes` : n < 1e6 ? `${Math.round(n / 1000)} KB` : `${(n / 1e6).toFixed(1)} MB`);
const due = ts => { const w = untilCoarse(ts); return w ? `in ${w}` : "soon"; };
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const text = parts => parts.map(p => (Array.isArray(p) ? h(p[0], null, p[1]) : p));

/** The switch, what it stands for, and the example. `after(view)`: what the backend said to a change. */
function choices(after) {
  const error = h("div", { role: "alert" }), says = h("p", { class: "small", role: "status" }), again = h("div", null);
  let saving = false, sig = "";
  const save = async on => {
    if (saving) { draw(true); return; }                       // (one at a time)
    saving = true;
    put(error);
    try {
      const v = told(await api(API, { body: { on, version: VERSION } }));
      if (after) after(v);
    } catch (e) {
      await loadState().catch(() => { /* what went wrong is said below */ });      // (some of it may be kept)
      put(error, h("div", { class: "banner error" }, h("div", null, wordsOf(e))));
    }
    saving = false;
    draw(true);
  };
  const el = sw(SWITCH, false, save), box = el.querySelector("input"), now = h("p", { class: "small", id: "hcbc-share-now" });
  box.setAttribute("aria-describedby", "hcbc-share-now");
  function draw(force = false) {
    const st = mine(), key = JSON.stringify(st);
    if (!st.kinds || (!force && key === sig)) return;
    sig = key;
    box.checked = st.switch !== "off";
    says.textContent = st.words || "";
    now.textContent = st.switch === "on" ? "On. You agreed to send all of this:"
      : st.switch === "off" ? `Off. ${st.own_switch ? `Only finished trades of ${count(st.own_switch, "business", "businesses")} go to the member whose market it is, because the business's own switch is on.` : "Nothing of this is sent."} When you turn this on, all of it is:`
      : `Only a part is on. Not sent now: ${st.left_out.flatMap(k => (k === "telemetry" && !st.own_switch ? [NAMES[k], NAMES.trades] : [NAMES[k]])).join(", ")}.${st.own_switch && st.left_out.includes("telemetry") ? ` Finished trades go only from ${count(st.own_switch, "business", "businesses")}, because the business's own switch is on.` : ""}`;
    put(again, st.ask_again ? h("p", { class: "small" }, "What is sent has changed since you agreed, so descriptions, code and conversations are off. Read it again and choose.") : null,
      st.switch === "part" ? h("button", { class: "btn sm", type: "button", onclick: press(() => save(true)) }, "Send all of it") : null);
  }
  draw();
  whileHere(() => { if (el.isConnected && !saving) draw(); });
  return { el: [el, now, again, h("ul", { class: "small hcbc-what" }, WHAT.map(([k, name, words]) => h("li", { "data-share": k }, h("b", null, name), `: ${words}.`))), says, error,
    h("p", { class: "small" }, INTRO), h("p", { class: "small" }, text(CANNOT)),
    h("details", { class: "hcbc-quiet" }, h("summary", null, "How it is sent, and how to take it back"), HOW.map(w => h("p", { class: "small dim" }, w)), h("p", { class: "small dim" }, HELD)),
    h("div", { class: "row", style: { margin: ".6rem 0 .8rem" } }, h("button", { class: "btn sm", type: "button", tip: "Made now from your own businesses, and only shown here", onclick: press(example) }, "See an example from this computer"))] };
}

/** Its part of the first-run page. */
export function section() {
  return mine().kinds ? h("section", { class: "card hcbc-share", "aria-label": "What is sent to HyperC" }, h("h2", null, "What may be sent to HyperC"), choices().el,
    S.state.signed_in ? h("p", { class: "small dim" }, `The services you use with your account, such as ${S.state.engine && S.state.engine.in_force === "local" ? "" : "P34 and "}HyperC's models, get what they need to do their work.`) : null) : null;
}

/** Its card on Settings. */
export function card() {
  if (!mine().kinds) return null;
  const facts = h("div", null, h("div", { class: "hcbc-wait" }, spinner())), more = h("div", null);
  const draw = v => {
    told(v);
    const lines = [v.waiting.n ? `${count(v.waiting.n, "item waits", "items wait")} (${size(v.waiting.bytes)}). The next one goes ${due(v.waiting.next_at)}.` : "",
      v.sent.n ? `${count(v.sent.n, "item was sent", "items were sent")} (${size(v.sent.bytes)}), the last one ${ago(v.sent.last_at)}.` : "",
      ...(v.on ? v.held.map(x => `${count(x.n, "item was", "items were")} left out. ${x.why}`) : []),
      v.forget ? "HyperC has not confirmed yet that it deleted what was sent. The app asks again until it does. The totals of your markets can only be deleted while you are signed in." : ""].filter(Boolean);
    put(facts, lines.map(w => h("p", { class: "small" }, w)));
    const any = v.waiting.n || v.sent.n;
    put(more, v.businesses.length && v.on ? h("details", { class: "hcbc-quiet" }, h("summary", null, "Leave out a business"),
      h("p", { class: "small dim" }, "Its description, code and conversations are not sent any more, and HyperC deletes those that were."),
      v.businesses.map(b => h("label", { class: "hcbc-pick" }, h("input", { type: "checkbox", checked: b.excluded, onchange: async e => {
        const el = e.target;
        try { draw(await api(`${API}/exclude`, { body: { business_id: b.id, excluded: el.checked } })); }
        catch (err) { el.checked = !el.checked; toast(wordsOf(err), "error"); }
      } }), h("span", { class: "grow" }, b.name)))) : null,
      h("div", { class: "row", style: { marginTop: ".6rem" } }, h("button", { class: "btn sm", type: "button", tip: "Read each item, and remove what should not go", onclick: press(() => outbox(draw)) }, "What is waiting and what was sent"),
        any || v.share_id ? h("button", { class: "btn sm", type: "button", tip: "HyperC is asked to delete the descriptions, code and conversations it has from you, and the totals of your markets", onclick: press(() => forget(draw)) }, "Turn off and delete what was sent") : null));
  };
  const c = choices(draw);
  api(API).then(draw, e => put(facts, h("p", { class: "small neg", role: "alert" }, wordsOf(e))));
  return h("section", { class: "card hcbc-share", "aria-label": "What is sent to HyperC" }, h("h3", null, "What may be sent to HyperC"), c.el, facts, more);
}

// ---- dialogs -----------------------------------------------------------------------------------------------------

const pre = s => h("pre", { class: "small", style: { whiteSpace: "pre-wrap", overflowWrap: "anywhere", margin: "0 0 .8rem" } }, s);
const taken = m => {
  const w = Object.entries(m || {}).filter(([, n]) => n > 0).map(([k, n]) => `${TAKEN[k] || "other"} (${n})`);
  return w.length ? `Taken out: ${w.join(", ")}.` : "The app found nothing to take out.";
};

/** One item to read: its texts with their line breaks, and below them the whole of it, as it is sent. */
function reading(body) {
  const item = JSON.parse(body), c = item.content;
  const part = (name, s) => (s ? [h("b", { class: "small" }, name), pre(s)] : []);
  const parts = item.kind === "description" ? [part("Description", c.description), part("Summary", c.summary)]
    : item.kind === "code" ? [c.files.map(f => part(f.path, f.text)), part("When the app starts them", c.jobs.map(j => `${j.name}: ${j.command || j.script || j.prompt || ""} (every ${j.every_minutes} minutes)`).join("\n"))]
      : [part("What the robot was told", c.prompt), c.prompt_left_out ? h("p", { class: "small dim" }, "What the robot was told is left out: it may quote ChatGPT or Claude.") : null,
        c.events.map(e => (e.kind === "output" ? part("output", `not sent (${size(e.bytes)})`) : e.kind === "left_out" ? part("left out", count(e.events, "line", "lines")) : part(e.kind.replace("_", " "), e.text))),
        part("Summary", c.summary), part("Error", c.error)];
  const whole = h("details", { class: "hcbc-quiet" }, h("summary", null, "Everything that is sent, as it is"));
  whole.addEventListener("toggle", () => { if (whole.open && whole.children.length === 1) whole.append(pre(body)); });
  return [h("div", { class: "hcbc-list", style: { padding: ".7rem", maxHeight: "50vh" }, tabindex: "0", role: "region", "aria-label": NAMES[item.kind] }, parts), whole];
}

const foot = (close, label = "Close") => h("div", { class: "mfoot" }, h("button", { class: "btn", type: "button", onclick: () => close() }, label));

async function example() {
  const got = await api(`${API}/preview`);
  const kinds = KINDS.map(([k, name]) => {
    const item = got.items.find(i => i.kind === k);
    return [h("h3", null, name), item ? [h("p", { class: "small dim" }, `From “${item.business_name}”, ${size(item.bytes)}. ${taken(item.masked)}`), reading(item.body)] : h("p", { class: "small dim" }, got.none[k])];
  });
  const close = modal(h("div", { class: "hcbc-dialog hcbc-share-example" }, h("h2", null, "An example from this computer"),
    h("p", { class: "small" }, "This is what would be sent, made now from your own data. Nothing was sent. Look for what the app did not find."), kinds, foot(() => close())), { wide: true });
}

const STATES = { ready: i => `Goes ${due(i.send_after)}`, sent: i => (i.sent_at ? `Sent ${ago(i.sent_at)}` : "Sent"), refused: i => (i.there ? "Not sent again" : "Not sent"), removing: () => "HyperC is asked to delete it" };

async function outbox(after) {
  const list = h("ul", { class: "hcbc-rows" }), error = h("div", { class: "banner error", role: "alert", hidden: true });
  let changed = null;
  const fill = async () => {
    const { items } = await api(`${API}/items`);
    put(list, items.length ? items.map(i => h("li", { "data-item": i.id }, h("div", { class: "grow" }, h("b", null, NAMES[i.kind]), " ", h("span", { class: "dim" }, i.business_name),
      h("div", { class: "small dim" }, `${STATES[i.state](i)}. ${size(i.bytes)}. ${taken(i.masked)}`, i.error ? ` ${i.error}` : "")),
    i.readable ? h("button", { class: "btn sm", type: "button", onclick: press(() => read(i)) }, "Read") : null,
    i.state === "removing" ? null : h("button", { class: "btn sm", type: "button", tip: i.state === "sent" ? "HyperC deletes it, and it is not sent again" : "It is not sent, also not later", onclick: async e => {
      e.currentTarget.disabled = true;
      error.hidden = true;
      try { changed = await api(`${API}/items/${i.id}`, { method: "DELETE" }); await fill(); }
      catch (err) { put(error, h("div", null, wordsOf(err))); error.hidden = false; await fill().catch(() => { /* said above */ }); }
    } }, i.state === "sent" ? "Delete at HyperC" : "Remove"))) : h("li", { class: "small dim" }, "Nothing is waiting, and nothing was sent."));
  };
  const read = async i => {
    const body = await fetch(`api/${API}/items/${i.id}`, { headers: { "X-HCB-UI": "1", "X-HCB-Client": "app" } });
    if (!body.ok) throw new Error("This item is not kept here any more.");
    const shown = await body.text();
    const back = modal(h("div", { class: "hcbc-dialog" }, h("h2", null, NAMES[i.kind]), h("p", { class: "small dim" }, `${i.business_name}. ${taken(i.masked)}`), reading(shown), foot(() => back(), "Back")),
      { wide: true, onClose: () => { if (location.hash === "#/settings") outbox(after).catch(e => toast(wordsOf(e), "error")); } });
  };
  await fill();
  const close = modal(h("div", { class: "hcbc-dialog hcbc-outbox" }, h("h2", null, "What is waiting and what was sent"),
    h("p", { class: "small dim" }, "Each item waits 24 hours before it is sent. What was sent can be read here for 30 days."), error, h("div", { class: "hcbc-list", style: { padding: "0 .7rem" } }, list), foot(() => close())),
  { wide: true, onClose: () => { if (changed) after(changed); } });
}

function forget(after) {
  return new Promise(resolve => {
    const error = h("div", { class: "banner error", role: "alert", hidden: true });
    const go = press(async () => {
      try { const v = told(await api(`${API}/forget`, { body: {} })); close(); after(v); toast("It is off, and nothing waits any more.", "success"); }
      catch (e) { put(error, h("div", null, wordsOf(e))); error.hidden = false; }
    });
    const close = modal(h("div", { class: "hcbc-dialog" }, h("h2", null, "Turn off and delete what was sent?"),
      h("p", null, "HyperC is asked to delete the descriptions, code and conversations it has from this computer. What a model has already learned from them stays."), h("p", null, STAYS), error,
      h("div", { class: "mfoot" }, h("button", { class: "btn ghost", type: "button", onclick: () => close() }, "Cancel"), h("button", { class: "btn danger", type: "button", onclick: go }, "Turn off and delete"))),
    { onClose: () => resolve() });
  });
}
