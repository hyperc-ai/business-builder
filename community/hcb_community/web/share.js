// What the member agrees to send, to improve HyperC's models: its part of the first-run page (section), its card on
// Settings (card). Three switches of their own, all off; an example made from this computer's real data before any yes;
// what waits and what was sent, to read and to remove. The backend is share.py.
import { api, h, ago, modal, sw, toast, untilCoarse } from "../../static/js/core.js";
import { S, press, put, setState, spinner, whileHere, wordsOf } from "./shared.js";

export const RULES = [];
export const PARTS = [];

const API = "community/share";
const KINDS = [
  ["description", "Business descriptions", "What your businesses buy and sell, with the limits and budgets written there."],
  ["code", "Code robots wrote", "The programs that collect data and prepare it. The collected data is not sent."],
  ["conversation", "Robots' conversations", "The robots' instructions, their thinking, the commands they ran and what they said. This includes what you told them. Your Business chat and HyperC Bot are never sent."],
];
const NAMES = Object.fromEntries(KINDS.map(([k, name]) => [k, name]));
const TAKEN = { secret: "passwords and keys", email: "e-mail addresses", path: "folder names", phone: "phone numbers", bank: "card and account numbers",
  address: "internet addresses", account: "account names", name: "your names", person: "id numbers" };
const INTRO = "You can send HyperC parts of what your robots work with. HyperC uses them to train and improve its models, and may publish those models. People at HyperC who work on them can read what you send. HyperC keeps it for one year at most and does not sell or publish it. The app works the same if you leave this off.";
const HELD = "What ChatGPT or Claude made is not sent. The terms of OpenAI and Anthropic restrict training other companies' models on what their models write. If a business used one of them, its description and code are not sent either. The same holds when the app does not know who wrote them, as in a business that an agent made or that is older than this version.";
const CANNOT = ["Before anything is sent, the app removes your saved keys and passwords, e-mail addresses and the names of your folders. ", ["b", "It cannot find everything."],
  " Names of people and companies, addresses, and a password in an unusual place can remain. Do not turn this on if your businesses handle other people's private data or anything you must keep secret."];
const HOW = ["It is sent without your name or account, under a random number. HyperC does not keep your internet address with the data, but its web server's log has the address and the time for about two weeks. A description can still show who you are.",
  "Each item waits 24 hours on this computer. You can read it and remove it. You can turn this off at any time, and delete what was sent. HyperC moves it to a storage server, and deleting it there can take a few days. Copies in backups can stay longer. What a model has already learned from it cannot be taken back. If you delete this app's folder first, the app can no longer ask HyperC to delete it, and it stays until its year is over."];

const mine = () => (S.state && S.state.share) || {};
const told = view => { setState({ ...S.state, share: { ...mine(), kinds: view.kinds, on: view.on, offered: view.offered, ask_again: view.ask_again, forget: view.forget } }); return view; };
const size = n => (n < 1000 ? `${n} bytes` : n < 1e6 ? `${Math.round(n / 1000)} KB` : `${(n / 1e6).toFixed(1)} MB`);
const due = ts => { const w = untilCoarse(ts); return w ? `in ${w}` : "soon"; };
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const text = parts => parts.map(p => (Array.isArray(p) ? h(p[0], null, p[1]) : p));

/** The text, the three switches and the example. `after(view)`: what the backend said to a change. */
function choices(after) {
  const error = h("div", { role: "alert" }), says = h("p", { class: "small", role: "status" });
  const box = h("div", null);
  let saving = false, sig = "";
  const say = v => { says.textContent = v.words || (v.on ? "Only what is turned on is sent, each item after 24 hours." : ""); };
  const save = async (kind, on) => {
    if (saving) { draw(true); return; }                       // (one at a time: each answer has all three)
    saving = true;
    put(error);
    try {
      const v = told(await api(API, { body: { ...mine().kinds, [kind]: on, version: mine().version } }));
      say(v);
      if (after) after(v);
    } catch (e) { put(error, h("div", { class: "banner error" }, h("div", null, wordsOf(e)))); }
    saving = false;
    draw(true);
  };
  function draw(force = false) {
    const st = mine(), now = JSON.stringify(st);
    if (!st.kinds || (!force && now === sig)) return;
    sig = now;
    const had = box.contains(document.activeElement) ? document.activeElement.closest("[data-share]") : null;
    put(box, st.ask_again ? h("p", { class: "small" }, "What is sent has changed since you agreed, so all three are off. Read it again and choose.") : null,
      KINDS.map(([k, label, words]) => {
        const el = sw(label, !!st.kinds[k], v => save(k, v));
        el.querySelector("input").setAttribute("aria-describedby", `hcbc-share-${k}`);
        return h("div", { class: "hcbc-choice", "data-share": k }, el, h("div", { class: "small dim", id: `hcbc-share-${k}` }, words));
      }));
    if (had) { const el = box.querySelector(`[data-share="${had.dataset.share}"] input`); if (el) el.focus({ preventScroll: true }); }
  }
  draw();
  whileHere(() => { if (box.isConnected && !saving) draw(); });
  return { el: [h("p", { class: "small" }, INTRO), box, says, error, h("p", { class: "small" }, text(CANNOT)),
    h("details", { class: "hcbc-quiet" }, h("summary", null, "How it is sent, and how to take it back"), HOW.map(w => h("p", { class: "small dim" }, w)), h("p", { class: "small dim" }, HELD)),
    h("div", { class: "row", style: { margin: ".6rem 0 .8rem" } }, h("button", { class: "btn sm", type: "button", tip: "Made now from your own businesses, and only shown here", onclick: press(example) }, "See an example from this computer"))],
  say };
}

/** Its part of the first-run page. */
export function section() {
  return mine().kinds ? h("section", { class: "card hcbc-share", "aria-label": "What you agree to send" }, h("h2", null, "Help improve HyperC's models"), choices().el) : null;
}

/** Its card on Settings. */
export function card() {
  if (!mine().kinds) return null;
  const facts = h("div", null, h("div", { class: "hcbc-wait" }, spinner())), more = h("div", null);
  const draw = v => {
    c.say(v);
    const lines = [v.waiting.n ? `${count(v.waiting.n, "item waits", "items wait")} (${size(v.waiting.bytes)}). The next one goes ${due(v.waiting.next_at)}.` : "",
      v.sent.n ? `${count(v.sent.n, "item was sent", "items were sent")} (${size(v.sent.bytes)}), the last one ${ago(v.sent.last_at)}.` : "",
      ...(v.on ? v.held.map(x => `${count(x.n, "item was", "items were")} left out. ${x.why}`) : []),
      v.forget ? "HyperC has not confirmed yet that it deleted what was sent. The app asks again until it does." : ""].filter(Boolean);
    put(facts, lines.map(w => h("p", { class: "small" }, w)));
    const any = v.waiting.n || v.sent.n;
    put(more, v.businesses.length && v.on ? h("details", { class: "hcbc-quiet" }, h("summary", null, "Leave out a business"),
      h("p", { class: "small dim" }, "Nothing of it is sent any more, and HyperC deletes what was sent."),
      v.businesses.map(b => h("label", { class: "hcbc-pick" }, h("input", { type: "checkbox", checked: b.excluded, onchange: async e => {
        const el = e.target;
        try { draw(await api(`${API}/exclude`, { body: { business_id: b.id, excluded: el.checked } })); }
        catch (err) { el.checked = !el.checked; toast(wordsOf(err), "error"); }
      } }), h("span", { class: "grow" }, b.name)))) : null,
      h("div", { class: "row", style: { marginTop: ".6rem" } }, h("button", { class: "btn sm", type: "button", tip: "Read each item, and remove what should not go", onclick: press(() => outbox(draw)) }, "What is waiting and what was sent"),
        any || v.share_id ? h("button", { class: "btn sm", type: "button", tip: "All three off, nothing waits any more, and HyperC deletes what it has from you", onclick: press(() => forget(draw)) }, "Turn off and delete everything") : null));
  };
  const c = choices(draw);
  api(API).then(draw, e => put(facts, h("p", { class: "small neg", role: "alert" }, wordsOf(e))));
  return h("section", { class: "card hcbc-share", "aria-label": "What you agree to send" }, h("h3", null, "Help improve HyperC's models"), c.el, facts, more);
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
      try { const v = told(await api(`${API}/forget`, { body: {} })); close(); after(v); toast("All three are off, and nothing waits any more.", "success"); }
      catch (e) { put(error, h("div", null, wordsOf(e))); error.hidden = false; }
    });
    const close = modal(h("div", { class: "hcbc-dialog" }, h("h2", null, "Turn off and delete everything?"),
      h("p", null, "Nothing more is sent. HyperC is asked to delete everything it has from this computer. What a model has already learned from it stays."), error,
      h("div", { class: "mfoot" }, h("button", { class: "btn ghost", type: "button", onclick: () => close() }, "Cancel"), h("button", { class: "btn danger", type: "button", onclick: go }, "Delete everything"))),
    { onClose: () => resolve() });
  });
}
