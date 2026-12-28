// What the member's own models cost, on the app's pages. The app counts HyperC's credits: a model of the member's own is
// 0 there. Here the app's prices and caps in credits give way to who is paid, and the ledger's dollars (GET
// community/models, spend) stand beside the app's running costs.
import { api, h, onBus } from "../../static/js/core.js";
import { S, out, ownOnly } from "./shared.js";

export const dollars = v => (v > 0 && v < 0.01 ? "under $0.01" : `$${(v || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
export const price = v => `$${Number(v).toLocaleString("en-US", { maximumFractionDigits: 4 })}`;
export const LOCAL = new Set(["ollama", "lmstudio", "vllm"]);          // on the member's own hardware: no price
export const FREE = p => p.plan || LOCAL.has(p.kind);                // no price per call: a server of one's own, or a plan
const AGAIN_MS = 15000;

let V = null, asked = 0, asking = null;

/** The member's models and their costs, at most AGAIN_MS old. */
function known() {
  if (V && Date.now() - asked < AGAIN_MS) return Promise.resolve(V);
  if (!asking) asking = api("community/models").then(v => { asked = Date.now(); return keep(v); }).finally(() => { asking = null; });
  return asking;
}

/** The Models page read them just now. */
export function keep(v) { V = v; asked = Date.now(); paint(); return v; }

const any = () => !!(S.state && S.state.own_models) || !!(V && V.spend.week_usd > 0);
const providerOf = mid => V && V.providers.find(p => mid.startsWith(`own/${p.id}/`));
/** Who is paid: the one provider there is, or "their providers". A plan is paid already. */
const paid = () => {
  const by = V.providers.filter(p => !p.plan);
  return !by.length && V.providers.length ? "covered by your ChatGPT plan" : `paid to ${by.length === 1 ? by[0].label : "their providers"}`;
};

/** "You pay OpenAI: …" for an own model, and what the member has not entered yet. */
export function payLine(mid) {
  const p = providerOf(mid), m = p && p.models.find(x => x.id === mid);
  if (!m) return "You pay the model's provider.";
  if (p.plan) return "It uses your ChatGPT plan, without a price per call.";
  if (LOCAL.has(p.kind)) return `It runs on your own server (${p.label}), without a price.`;
  const limit = p.daily_usd_limit === null ? "There is no daily limit." : `Daily limit ${dollars(p.daily_usd_limit)}.`;
  return m.prices ? `You pay ${p.label}: ${price(m.prices.miss)} in, ${price(m.prices.out)} out per 1M tokens. ${limit}`
    : `You pay ${p.label}. You have not entered its price, so its cost shows as $0. ${limit}`;
}

// ---- lines that follow the figures -------------------------------------------------------------------------------
// Each has data-hcbc-own: "" for all businesses, or one business's id. They are written again when new figures come.

const line = (el, bid, say) => { el.dataset.hcbcOwn = bid; el._say = say; return el; };

function paint() {
  if (!V) return;
  for (const el of document.querySelectorAll("[data-hcbc-own]")) {
    const b = (V.spend.by_business || {})[el.dataset.hcbcOwn] || { today_usd: 0, total_usd: 0 };
    el._say(el, b);
  }
}
const follow = () => { known().then(paint).catch(() => { /* the app's own figures stand alone */ }); };

let timer = 0;
onBus("state", ev => {
  if (!["usage", "runs"].includes(ev.text) || timer || !document.querySelector("[data-hcbc-own]")) return;
  timer = setTimeout(() => { timer = 0; if (!document.hidden) follow(); }, Math.max(1000, asked + AGAIN_MS - Date.now()));
});

const here = () => (location.hash.match(/^#\/b\/([\w-]+)/) || [])[1] || "";

/** Home, "Running costs". */
function tile(el) {
  if (!any() || el.querySelector(".hcbc-own-cost")) return;
  el.append(line(h("div", { class: "small hcbc-own-cost" }), "", x => {
    x.replaceChildren(`Your own models: ${dollars(V.spend.today_usd)} today, ${dollars(V.spend.week_usd)} in 7 days, ${paid()}. Not counted here. `, h("a", { href: "#/models" }, "See Models"));
  }));
  follow();
}

/** A business's Overview, "Allowance & spend": "This business" is followed by what its own models cost. */
function spend(card) {
  const rows = [...card.querySelectorAll(":scope > dl.kv > dt")], at = rows.find(x => x.textContent === "This business"), bid = here();
  if (!at || !bid || !any() || card.querySelector(".hcbc-own-cost")) return;
  if (ownOnly()) for (const dt of rows.filter(x => ["This business", "Daily cap"].includes(x.textContent))) { dt.classList.add("hcbc-gone"); dt.nextElementSibling.classList.add("hcbc-gone"); }
  at.nextElementSibling.after(h("dt", null, "Own models"), line(h("dd", { class: "hcbc-own-cost" }), bid, (x, b) => {
    x.replaceChildren(`${dollars(b.today_usd)} today · ${dollars(b.total_usd)} total, ${paid()}. `, h("a", { href: "#/models" }, "See Models"));
  }));
  follow();
}

/** Home's card of a business, "Spend": credits that are 0 give way to the dollars. */
function cell(card) {
  const bid = card.dataset.k, at = [...card.querySelectorAll(".mstrip > *")].find(x => x.firstChild.textContent === "Spend"), v = at && at.querySelector(".v");
  if (!bid || !v || !any() || !/^0\.00\b/.test(v.textContent)) return;
  const was = v.textContent;
  line(v, bid, (x, b) => { x.textContent = b.today_usd > 0 ? dollars(b.today_usd) : ownOnly() ? "$0" : was; });
  follow();
}

/** The top bar without an account: the dollars of today in place of a cap in credits that nothing reaches. */
function meter(el) {
  if (!ownOnly() || el.classList.contains("hcbc-gone")) return;
  el.classList.add("hcbc-gone");
  const sum = line(h("b", { class: "mtr-r" }), "", x => { x.textContent = dollars(V.spend.today_usd); });
  el.after(h("a", { class: "meter hcbc-today", href: "#/models", tip: "What your own models cost today, by the prices you entered. You pay their providers. Press to see more." },
    h("span", { class: "mtr-l" }, "Models today"), sum));
  if (V) paint();
  follow();
}

// ---- a model's price -------------------------------------------------------------------------------------------------

const ZERO = /^0 in, 0 cached, 0 out credits per 1M tokens(?: · ([^\n]*))?/;

/** Under a choice of model: its price in credits. An own model's is 0, which reads as free. */
export function long(el) {
  const t = el.textContent, hit = ZERO.exec(t);
  if (!hit) return;
  const sel = el.parentElement && el.parentElement.querySelector("select"), mid = (sel && sel.value) || (V && V.roles.robot) || "";
  if (!mid.startsWith("own/")) return;
  const say = () => {
    el.replaceChildren(h("span", null, [hit[1], V ? payLine(mid) : "You pay the model's provider."].filter(Boolean).join(" · ") + " "), h("a", { href: "#/models" }, "See Models"));
  };
  say();
  const mine = el.firstChild;
  known().then(() => { if (el.firstChild === mine) say(); }).catch(() => {});
}

function option(o) {
  const t = o.textContent.replace(/ — 0 in, 0 cached, 0 out credits per 1M tokens/, "");
  if (t !== o.textContent) o.textContent = t;
}

/** Settings after a sign-out: robots stay set to HyperC's model and wait. The list has own models only, and a <select>
 *  without the chosen one shows its first. */
function chosen(sel) {
  if (sel.getAttribute("aria-label") !== "Execution robot model") return;
  known().then(v => {
    const now = v.roles.robot;
    if (!out() || !now || now.startsWith("own/") || [...sel.options].some(o => o.value === now)) return;
    sel.prepend(h("option", { value: now, disabled: true }, "HyperC's model, which needs your account"));
    sel.value = now;
    sel.parentElement.querySelector(".rm-long").textContent = "Robots wait until you choose a model of your own here, or sign in.";
  }).catch(() => {});
}

/** The account card's meter of the cap in credits. */
const cap = m => { if (ownOnly() && m.querySelector(".mtr-l").textContent === "Robots today") m.classList.add("hcbc-gone"); };

/** Settings, "Robot spending this week by model". */
function week(row) {
  const name = row.querySelector(".rm-name"), amount = row.querySelector(".rm-amt");
  if (!name || !amount || !/^0\.00\b/.test(amount.textContent)) return;
  known().then(v => {
    const c = v.choices.find(x => x.own && x.label === name.textContent), p = c && providerOf(c.id);
    if (p) amount.textContent = LOCAL.has(p.kind) ? "no price" : `you pay ${p.label}`;
  }).catch(() => {});
}

export const PARTS = [['.dsh-tile[data-tile="costs"]', tile], [".card:has(> dl.kv)", spend], [".bizcard", cell], [".meter.robots", meter], [".rm-row", week],
  ['option[value^="own/"]', option], [".rm-select", chosen], [".mtr.lg", cap]];

// ---- the console -----------------------------------------------------------------------------------------------------

/** A run on an own model: "run total 0.0000 credits" and "0.000 credits" in its head line name who is paid instead. */
export function run(node, head) {
  const mid = (/ · (own\/[^\s·]+) · /.exec(head ? head.textContent : "") || [])[1];
  if (!mid) return;
  const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT), p = providerOf(mid);
  const who = p ? (LOCAL.has(p.kind) ? `runs on ${p.label}, no price` : `you pay ${p.label}`) : "you pay the model's provider";
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const t = n.data.replace(/ · (?:run total )?0\.0+ credits(?= · |$)/, ` · ${who}`);
    if (t !== n.data) n.data = t;
  }
}
/** The names are wanted before the first run is shown. */
export const start = () => { if (any()) known().catch(() => {}); };
