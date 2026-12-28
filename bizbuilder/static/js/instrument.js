import { api, h, toast, failed, busy, PAGE, stale, confirmAction, modal, md } from "./core.js";
import { policyItem } from "./policylines.js";
import { sheet } from "./sheet.js";

const SAVE_MS = 600;
const RETRY_MS = 1000;
const KEEP = 4;
const P34_DECIDES = new Set(["q"]);
const SESS = new Map();
let PAY = null;
let TIPN = 0;
const HIDERS = new Set();

const MORE = {
  day: "day", days: "days", day_h: "day {h}", day_dash: "Day-{h}", and: " and ", or: " or ", then: ", then ",
  verb_leg: "Source the purchase leg", verb_cover: "Source the cover", verb_customer: "Route the customer leg",
  verb_selling: "Route the selling leg", steps_order: "The selected steps occur in this order. ",
  steps_include: "The policy must include {list}.", buy_inventory: "Buy inventory", one_venue: "on one buying venue",
};
const ew = k => (EW && EW[k] != null ? EW[k] : MORE[k]);
const lw = k => (WU && WU.lines && WU.lines[k] != null ? WU.lines[k] : LWORDS[k]);
const lwords = () => ({ ...LWORDS, ...((WU && WU.lines) || {}) });
const fill = (t, o) => String(t ?? "").replace(/\{(\w+)\}/g, (m, k) => (k in o ? String(o[k]) : m));

const SYMBOLS = {
  book: '<path d="M3 5.5c3-.9 6.1-.5 9 1.1 2.9-1.6 6-2 9-1.1v13c-3-.9-6-.5-9 1.1-3-1.6-6-2-9-1.1zM12 6.6v13"/>',
  reset: '<path d="M4 10a8 8 0 1 1 .6 6M4 4v6h6"/>',
  undo: '<path d="m8 4-5 5 5 5M4 9h10a6 6 0 0 1 0 12"/>',
  copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  grid: '<rect x="3.5" y="3.5" width="6.5" height="6.5" rx="1.2"/><rect x="14" y="3.5" width="6.5" height="6.5" rx="1.2"/><rect x="3.5" y="14" width="6.5" height="6.5" rx="1.2"/><rect x="14" y="14" width="6.5" height="6.5" rx="1.2"/>',
  asset: '<path d="m12 2.5 9 4.7v9.6l-9 4.7-9-4.7V7.2zM3 7.2l9 4.8 9-4.8M12 12v9.5M7.5 4.9l9 4.7"/>',
  attempt: '<circle cx="11" cy="13" r="8.4"/><circle cx="11" cy="13" r="4.6"/><path d="m11 13 9-9m-3 1 .3-3 2 2 2 2-3 .3"/>',
  account: '<ellipse cx="10" cy="6" rx="7" ry="3"/><path d="M3 6v4c0 1.7 3.1 3 7 3M3 10v4c0 1.7 3.1 3 7 3M17 6v2"/><ellipse cx="15" cy="13" rx="6" ry="2.7"/><path d="M9 13v5c0 1.5 2.7 2.7 6 2.7s6-1.2 6-2.7v-5"/>',
  cover: '<path d="M3 7h16m-4-4 4 4-4 4M21 17H5m4-4-4 4 4 4"/>',
  route: '<circle cx="5" cy="6" r="2.2"/><circle cx="19" cy="18" r="2.2"/><path d="M7.2 6h7a3 3 0 0 1 0 6H9a3 3 0 0 0 0 6h7.8"/>',
  tag: '<path d="M3 3h8l10 10-8 8L3 11z"/><circle cx="7.6" cy="7.6" r="1"/>',
  steps: '<path d="M3 18h5v-6h6V6h7"/>',
  sliders: '<path d="M3 6h6m4 0h8M3 12h11m4 0h3M3 18h3m4 0h11"/><circle cx="11" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="8" cy="18" r="2"/>',
  pulse: '<path d="M2 13h5l3-8 4 15 3-10 2 3h3"/>',
  closeout: '<path d="M5 3v18m0-16h14l-3 4 3 4H5"/>',
  doc: '<path d="M5 3h9l5 5v13H5zM14 3v6h5M8.5 13h7m-7 3.5h7"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  download: '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>',
  rivals: '<circle cx="8.5" cy="8" r="3"/><path d="M3 20a5.5 5.5 0 0 1 11 0"/><circle cx="16.5" cy="9.5" r="2.5"/><path d="M14.4 14.4A5 5 0 0 1 21.5 19"/>',
  ceiling: '<path d="M3 4.5h18M6 20v-8m6 8V8.5m6 11.5v-5"/>',
};

const CSS_V = "7";
function stylesheet() {
  sheet("instrument", CSS_V);
}

function explorer() {
  if (!PAY) PAY = api("instruments/explorer").then(prepare).catch(e => { PAY = null; throw e; });
  return PAY;
}

let catalog, recipes, baseIds, baseInfo, fieldNames, groups, valueLabels, topics, buySource, buyer, buyMethod,
  sellMethod, buyWhere, sellWhere, sizing, lotText, actions, TBL, values, ungroundedUnknown, spec, engine,
  familyMap, buyMap, sellMap, names, allGroups, allValues, EW, UI, SUP, CM, WU, BEST, LIFTED;
let XP = null, XR = null, XW = {}, XU = {};
let LR = null;
let CR = null;
let OB = null;
const EX_OWNERS = { terminal: "member", residual: "member", source: "data", max_age_min: "data",
  missing_reference: "data", fallback_source: "data", lookback_days: "data", policy_revision: "app" };
const exOwner = id => ((XP && XP.owners) || {})[id] || EX_OWNERS[id] || "agent";
const grounding = new Set(["lot_size", "divisibility", "sell_liquidity", "order_book", "market_liquidity", "market_impact",
  "impact_pattern", "impact_actor"]);

function prepare(P) {
  const W = P.words;
  catalog = P.catalog;
  recipes = catalog.recipes;
  baseIds = Object.keys(catalog.bases);
  ({ baseInfo, fieldNames, groups, valueLabels, topics, buySource, buyer, buyMethod, sellMethod, buyWhere, sellWhere,
    sizing, lotText, actions } = W);
  TBL = { capacity: W.capacity, turnover: W.turnover, book: W.book, impact: W.impact, actor: W.actor };
  EW = P.explorer_words;
  UI = EW.ui;
  SUP = P.support;
  CM = P.cycle_meta;
  WU = P.ui;
  XP = P.exit_policy && P.exit_policy.registry && (P.exit_policy.registry.profiles || []).length ? P.exit_policy : null;
  XR = XP ? XP.registry : null;
  XW = XP ? XP.words : {};
  XU = WU.exit || {};
  LR = P.line_items && Array.isArray(P.line_items.methods) && P.line_items.methods.length ? P.line_items : null;
  CR = P.competition && Array.isArray(P.competition.modes) && P.competition.modes.length ? P.competition : null;
  OB = P.bounds && Array.isArray(P.bounds.proceeds) && P.bounds.proceeds.length && Array.isArray(P.bounds.tails) ? P.bounds : null;
  for (const row of recipes) {
    row.key = row.base + "/" + row.variant;
    row.steps = row.params.operations.split(" > ");
  }
  values = { base: baseIds, step: Object.keys(catalog.fields.operations.values) };
  for (const [field, dictionary] of Object.entries(catalog.fields)) {
    values[field] = field === "operations" ? [...new Set(recipes.map(r => r.params.operations))] : Object.keys(dictionary.values);
  }
  values.H_days = [...new Set(recipes.map(row => row.params.H_days))].sort((a, b) => Number(a) - Number(b));
  ungroundedUnknown = new Set(Object.keys(catalog.fields).filter(field =>
    Object.hasOwn(catalog.fields[field].values, "unknown") && !recipes.some(row => row.params[field] === "unknown")));
  spec = P.spec;
  engine = createGeneratedCatalog(spec);
  [familyMap, buyMap, sellMap] = engine.maps;
  names = { ...fieldNames, ...EW.names };
  allGroups = groups.map(group => {
    const fields = group.id === "variants" ? ["family", "buy_bundle", "sell_bundle"] : group.fields.slice();
    if (group.id === "sizing") fields.push("q");
    return { ...group, fields };
  });
  allValues = {};
  for (const f of engine.structural) {
    if (f === "family") allValues[f] = engine.families.map(v => v.id);
    else if (f === "buy_bundle" || f === "sell_bundle") allValues[f] = [...(f === "buy_bundle" ? buyMap : sellMap).keys()];
    else {
      const present = new Set([...engine.rows.values()].map(row => row[f]));
      allValues[f] = [...(values[f] || []).filter(v => present.has(v)), ...[...present].filter(v => !values[f]?.includes(v))];
    }
  }
  allValues.step = Object.keys(catalog.fields.operations.values);
  for (const f of grounding) allValues[f] = Object.keys(catalog.fields[f].values);
  BEST = bestOver(null);
  LIFTED = {};
  const fams = Object.entries(SUP.families || {}), lifts = new Map();
  for (const u of new Set(fams.flatMap(([, f]) => (f.policy_lift || {}).update || []))) {
    const key = fams.filter(([, f]) => ((f.policy_lift || {}).update || []).includes(u)).map(([id]) => id).join(" ");
    if (!lifts.has(key)) lifts.set(key, bestOver({ update: u }));
    LIFTED[u] = lifts.get(key);
  }
  return P;
}
function bestOver(pol) {
  const best = Object.fromEntries([...engine.structural, "step"].map(f => [f, new Map()]));
  const keep = (f, v, lv) => { const m = best[f]; if (!m.has(v) || lv < m.get(v)) m.set(v, lv); };
  for (const row of engine.eligible) {
    const lv = rank(supportOf(row, null, null, pol).level);
    for (const f of engine.structural) keep(f, row[f], lv);
    for (const s of row.step) keep("step", s, lv);
  }
  return best;
}

const human = value => String(value).replace(/_/g, " ").replace(/^./, c => c.toUpperCase());
const isOverride = ({ f, v }) => v === "unknown" && ungroundedUnknown.has(f);
function label(f, v) {
  if (f === "base") return baseInfo[v].title;
  if (f === "H_days") return v + " " + (v === "1" ? ew("day") : ew("days"));
  if (f === "operations") return v.split(" > ").map(human).join(" → ");
  return valueLabels[f]?.[v] || human(v);
}
function meaning(f, v) {
  if (f === "base") return catalog.bases[v].unit + " " + catalog.bases[v].opening;
  if (f === "operations") return v.split(" > ").map(token => catalog.fields.operations.values[token]).join(" ");
  if (f === "H_days") return fill(EW.h_meaning, { label: label(f, v).toLowerCase() });
  const d = catalog.fields[f === "step" ? "operations" : f].values[v];
  return isOverride({ f, v }) ? d + EW.override_meaning : d;
}
const slug = value => String(value).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
function makeShortname(pins, list, state) {
  if (!pins.length) return "";
  if (list.length === 1) {
    const row = list[0];
    const tags = pins.filter(isOverride).map(p => topics[p.f]).sort();
    return [baseInfo[row.base].slug, row.variant, row.params.H_days + "d", ...tags.map(t => t + "_unknown")].join("_");
  }
  const order = Object.keys(fieldNames);
  const sorted = pins.slice().sort((a, b) => order.indexOf(a.f) - order.indexOf(b.f) || String(a.v).localeCompare(String(b.v)));
  const pieces = state.base ? [baseInfo[state.base].slug] : [];
  for (const p of sorted) {
    if (p.f === "base") continue;
    pieces.push(p.f === "H_days" ? p.v + "d" : topics[p.f] + "_" + slug(p.v));
  }
  if (pieces.length <= 3) return pieces.join("_");
  let hash = 2166136261;
  for (const ch of pieces.join("|")) hash = Math.imul(hash ^ ch.charCodeAt(0), 16777619);
  return pieces.slice(0, 3).join("_") + "_" + (hash >>> 0).toString(36).padStart(6, "0");
}
const cap = text => text ? text[0].toUpperCase() + text.slice(1) : "";
function actionSentence(chain) {
  const verbs = chain.split(" > ").map(a => actions[a]);
  if (verbs.length === 1) return cap(verbs[0]) + ".";
  return cap(verbs.slice(0, -1).join(", ")) + ew("then") + verbs.at(-1) + ".";
}
const reEsc = s => String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
function withH(text, days) {
  if (!days) return text;
  return text.replace(/\bH-date\b/g, () => fill(ew("day_dash"), { h: days })).replace(/\bH\b/g, () => fill(ew("day_h"), { h: days }))
    .replace(/\bq\b/g, () => EW.the_quantity);
}
function terms(s, side, verb, force = false) {
  const buy = side === "buy";
  const channel = buy ? buySource[s.buy_from] : buyer[s.sell_to];
  const price = buy ? buyMethod[s.buy_price] : sellMethod[s.sell_price];
  const where = buy ? buyWhere[s.buy_venues] : sellWhere[s.sell_venues];
  const main = channel || price || force ? [verb, channel, price].filter(Boolean).join(" ") + "." : "";
  return [main, where].filter(Boolean).join(" ");
}
function fieldContext(s) {
  const { capacity, turnover, book, impact, actor } = TBL;
  const sentences = [];
  for (const pair of [[capacity[s.sell_liquidity], turnover[s.market_liquidity]], [book[s.order_book], impact[s.market_impact]]]) {
    const clauses = pair.filter(Boolean);
    if (clauses.length) sentences.push(cap(clauses.join(ew("and"))) + ".");
  }
  if (s.impact_pattern && s.impact_pattern !== "none") {
    const origin = actor[s.impact_actor];
    sentences.push(fill(EW.context_pattern, { pattern: s.impact_pattern.replaceAll("_", " "),
      origin: origin ? fill(EW.context_origin, { actor: origin }) : "" }));
  } else if (actor[s.impact_actor]) sentences.push(fill(EW.context_initiates, { actor: cap(actor[s.impact_actor]) }));
  if (s.impact_actor === "unknown") sentences.push(EW.context_actor_unknown);
  if (!sentences.length && s.impact_pattern === "none") sentences.push(EW.context_none);
  if (!sentences.length && s.impact_actor === "none") sentences.push(EW.context_no_actor);
  return sentences.join(" ");
}
function phases(row) {
  if (!row.operateFrom) return { opening: "", operating: row.policy };
  const leading = row.policy.slice(0, row.operateFrom).trim().replace(/[, ]*(?:and|then)$/, "").replace(/[, .]+$/, "");
  const rest = cap(row.policy.slice(row.operateFrom)).replace(/ and close at H\./g, ".").replace(/ Close (?:unsold stock )?at H\.$/, "");
  return { opening: leading + ".", operating: rest };
}
function buildNarrative(list, pins, s) {
  if (!pins.length) return { stages: ["", "", ""], context: "", economics: "" };
  const recipe = list.length === 1 ? list[0] : null;
  const open = [], operate = [], close = [];
  const isShort = s.base === "short.cover";
  const vb = EW.verbs;
  if (s.base === "long.asset") open.push(terms(s, "buy", vb.asset, true));
  else if (s.base === "long.attempt") {
    open.push(EW.base_attempt);
    open.push(terms(s, "buy", vb.attempt));
  } else if (s.base === "long.account") {
    open.push(EW.base_account);
    open.push(terms(s, "buy", vb.account));
  } else if (isShort) {
    open.push(EW.base_short);
    open.push(terms(s, "sell", vb.short));
  } else {
    const buy = terms(s, "buy", ew("verb_leg"));
    if (buy) open.push(buy);
  }
  const phase = recipe ? phases(recipe) : null;
  if (phase?.opening) {
    open.length = 0;
    let opening = withH(phase.opening, s.H_days);
    if (s.base === "long.asset" && /^(Buy (inventory|stock|now)|Buy from a supplier on the designated marketplace)\.$/.test(opening)) {
      const venue = s.buy_venues === "one" ? ew("one_venue") : "";
      opening = [ew("buy_inventory"), buySource[s.buy_from], buyMethod[s.buy_price], venue].filter(Boolean).join(" ") + ".";
    }
    open.push(opening);
  }
  if (s.lot_size && !(recipe && s.lot_size === "single" && s.divisibility === "whole_unit")) open.push(lotText[s.lot_size]);
  if (s.divisibility) open.push(sizing[s.divisibility]);
  if (recipe) {
    operate.push(withH(phase.operating, s.H_days));
  } else {
    if (s.leg_sequence) operate.push(catalog.fields.leg_sequence.values[s.leg_sequence]);
    if (s.operations) {
      operate.push(actionSentence(s.operations));
    } else {
      const selected = pins.filter(p => p.f === "step").map(p => p.v);
      if (selected.length) {
        const sorted = list.length ? list[0].steps.filter(t => selected.includes(t)) : [];
        const ordered = sorted.length > 0 && list.every(r => r.steps.filter(t => selected.includes(t)).join("|") === sorted.join("|"));
        if (ordered && sorted.length > 1) operate.push(ew("steps_order") + actionSentence(sorted.join(" > ")));
        else operate.push(fill(ew("steps_include"), { list: new Intl.ListFormat("en", { style: "long", type: "conjunction" })
          .format(selected.map(t => t.replaceAll("_", " "))) }));
      }
    }
    const leg = isShort ? terms(s, "buy", ew("verb_cover")) : terms(s, "sell", s.base ? ew("verb_customer") : ew("verb_selling"));
    if (leg) operate.push(leg);
  }
  if (recipe) {
    close.push(withH(recipe.binding.terminal, s.H_days));
    if (!new RegExp("\\b" + reEsc(fill(ew("day_h"), { h: s.H_days })) + "\\b", "i").test(close[0]))
      close.push(fill(EW.example_horizon, { label: label("H_days", s.H_days).toLowerCase() }));
  } else {
    if (s.close_rule) close.push(withH(catalog.fields.close_rule.values[s.close_rule], s.H_days));
    if (s.H_days) close.push(fill(EW.horizon_line, { h: s.H_days }));
    if (s.cash_return) close.push(withH(catalog.fields.cash_return.values[s.cash_return], s.H_days));
  }
  const stages = [open, operate, close].map(lines => lines.filter(Boolean).join(" "));
  const context = fieldContext(s);
  const economics = recipe ? withH(recipe.binding.profit, s.H_days) : "";
  return { stages, context, economics };
}

function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const E = escapeHTML;
const icon = id => '<svg class="gx-icon" viewBox="0 0 24 24" aria-hidden="true">' + (SYMBOLS[id] || "") + "</svg>";
const iconEl = (id, cls = "") => h("span", { class: "ins-ico " + cls, html: icon(id) });

function createGeneratedCatalog(spec) {
  const families = spec.families, buys = spec.buy_bundles, sells = spec.sell_bundles;
  const maps = [families, buys, sells].map(items => new Map(items.map(item => [item.id, item])));
  const structural = ["base", "buy_venues", "sell_venues", "buy_from", "sell_to", "buy_price", "sell_price",
    "operations", "leg_sequence", "close_rule", "cash_return", "family", "buy_bundle", "sell_bundle"];
  const ordinals = [families, buys, sells].map(items => new Map(items.map((item, i) => [item.id, i])));
  const orig = spec.orig_counts || [families.length, buys.length, sells.length];
  function shortname(row) {
    const fi = ordinals[0].get(row.family), bi = ordinals[1].get(row.buy_bundle), si = ordinals[2].get(row.sell_bundle);
    const tail = fi < orig[0] && bi < orig[1] && si < orig[2] ? ((fi * orig[1] + bi) * orig[2] + si).toString(36) : `x${fi}_${bi}_${si}`;
    const role = key => ({ retail_marketplace: "retail", auction_market: "auction", market_spot: "spot", service_provider: "provider" })[key] || key;
    return [row.family, role(row.buy_from), role(row.sell_to), tail].join("-");
  }
  const steps = new Map(families.map(f => [f.id, f.structural_choices.operations.split(" > ")]));
  const rows = new Map();
  function candidate(f, b, s) {
    const id = [f.id, b.id, s.id].join(".");
    return { id, family: f.id, buy_bundle: b.id, sell_bundle: s.id, ...f.structural_choices,
      buy_from: b.role, buy_price: b.price, buy_venues: b.scope, sell_to: s.role, sell_price: s.price,
      sell_venues: s.scope, step: steps.get(f.id) };
  }
  function sideFits(bundle, requirements) {
    return Object.entries(requirements).every(([field, allowed]) => allowed.includes(bundle[field]));
  }
  function routeFits(family, buy, sell) {
    if (sell.scope === "one_of_buy_venues" && buy.scope !== "multiple") return false;
    if (sell.scope === "same_as_buy" && buy.scope === "internal") return false;
    if (family.routing_rule === "outside_buy_set") return sell.scope === "different_from_buy";
    if (family.routing_rule === "single_shared_market") return sell.scope === "same_as_buy" && buy.scope === "one";
    return family.routing_rule === "as_selected";
  }
  for (const family of families) {
    const buyOptions = buys.filter(bundle => sideFits(bundle, family.buy_requires));
    const sellOptions = sells.filter(bundle => sideFits(bundle, family.sell_requires) &&
      (!family.sell_any || family.sell_any.some(req => sideFits(bundle, req))));
    for (const buy of buyOptions) for (const sell of sellOptions) {
      if (!routeFits(family, buy, sell)) continue;
      const row = candidate(family, buy, sell);
      rows.set(row.id, row);
    }
  }
  const eligible = [...rows.values()];
  const resolve = id => rows.get(id) || null;
  function facets(eligible, pins, requiredSteps) {
    const entries = Object.entries(pins);
    const counters = Object.fromEntries([...structural, "step"].map(field => [field, new Map()]));
    const matches = [], matchedFamilies = new Set();
    function add(field, value) {
      const m = counters[field];
      m.set(value, (m.get(value) || 0) + 1);
    }
    for (const row of eligible) {
      if (!requiredSteps.every(step => row.step.includes(step))) continue;
      let failed = "", skip = false;
      for (const [field, value] of entries) {
        if (row[field] === value) continue;
        if (failed) { skip = true; break; }
        failed = field;
      }
      if (skip) continue;
      if (failed) { add(failed, row[failed]); continue; }
      matches.push(row);
      matchedFamilies.add(row.family);
      for (const field of structural) add(field, row[field]);
      for (const step of row.step) add("step", step);
    }
    return { matches, counters, matchedFamilies };
  }
  return { families, buys, sells, maps, structural, rows, eligible, resolve, shortname, sideFits, routeFits, facets };
}

const fmt = n => n.toLocaleString("en-US");
function bundleLabel(side, id) {
  const isBuy = side === "buy_bundle", obj = (isBuy ? buyMap : sellMap).get(id);
  const kind = ["seller_lead", "media_placement"].includes(obj.kind) ? " · " + human(obj.kind) : "";
  return [label(isBuy ? "buy_from" : "sell_to", obj.role), label(isBuy ? "buy_price" : "sell_price", obj.price),
    label(isBuy ? "buy_venues" : "sell_venues", obj.scope)].join(" · ") + kind;
}
function display(f, v) {
  if (f === "family") return familyMap.get(v)?.title || v;
  if (f === "buy_bundle" || f === "sell_bundle") return bundleLabel(f, v);
  if (f === "q" || f === "H_days") return String(v);
  return label(f, v);
}
function definition(f, v) {
  if (f === "route") {
    const r = engine.resolve(v), buy = buyMap.get(r.buy_bundle), sell = sellMap.get(r.sell_bundle);
    return [familyMap.get(r.family).policy, UI.buy + buy.terms + " " + buy.routing, UI.sell + sell.terms + " " + sell.routing].join("\n\n");
  }
  if (f === "family") return familyMap.get(v).policy;
  if (f === "buy_bundle" || f === "sell_bundle") {
    const b = (f === "buy_bundle" ? buyMap : sellMap).get(v); return b.terms + " " + b.routing;
  }
  if (spec.parameters[f]) return spec.parameters[f].definition;
  if (grounding.has(f)) return (((EW.definitions || {})[f] || {})[v] || catalog.fields[f].values[v]) + EW.applies;
  return meaning(f, v);
}
const cleanState = () => ({ pins: {}, steps: [], context: {}, params: {}, id: "" });
function validParam(f, v) {
  if ((typeof v !== "number" && typeof v !== "string") || String(v).trim() === "" || !Number.isFinite(Number(v))) return false;
  if (spec.parameters[f]?.type === "integer" && !Number.isInteger(Number(v))) return false;
  if (f === "q" && Number(v) <= 0 || f === "H_days" && Number(v) < 0) return false;
  return true;
}
function validated(raw) {
  const out = cleanState();
  if (!raw || typeof raw !== "object") return out;
  for (const [f, v] of Object.entries(raw.pins || {})) if (engine.structural.includes(f) && allValues[f].includes(v)) out.pins[f] = v;
  out.steps = Array.isArray(raw.steps) ? [...new Set(raw.steps.filter(v => allValues.step.includes(v)))] : [];
  for (const [f, v] of Object.entries(raw.context || {})) if (grounding.has(f) && allValues[f].includes(v)) out.context[f] = v;
  for (const [f, v] of Object.entries(raw.params || {})) if (!P34_DECIDES.has(f) && Object.hasOwn(spec.parameters, f) && validParam(f, v)) out.params[f] = Number(v);
  if (typeof raw.id === "string" && engine.resolve(raw.id)) out.id = raw.id;
  const pol = exCleanDraft(raw.exit);
  const li = LR ? liClean(raw.line_items) : null;
  if (li) out.line_items = li;
  if (pol) out.exit = pol;
  const co = coClean(raw.competition);
  if (co) out.competition = co;
  const bo = obClean(raw.bounds);
  if (bo) out.bounds = bo;
  return out;
}
const coClean = raw => (CR && raw && typeof raw === "object" && CR.modes.some(m => m.id === raw.mode) ? { mode: raw.mode } : null);
function coChanges(st, cv) {
  const m = st && st.competition && st.competition.mode;
  return !!m && (!cv || m !== cv.mode || cv.mode_by === "default");
}
const cw = k => ((CR && CR.words) || {})[k] || "";
const OB_KEYS = ["max_unit_proceeds", "sell_fee_rate", "sell_fee_per_unit", "outcome_tail"];
const OB_OWNERS = ["member", "agent"];
const obNum = v => ((typeof v === "number" || (typeof v === "string" && v.trim() !== "")) && Number.isFinite(Number(v)) ? Number(v) : null);
const obPlain = n => Number(Number(n).toPrecision(12));
const obGiven = v => v !== undefined && v !== null && v !== "";
function obClean(raw) {
  if (OB && raw === "instrument") return raw;
  if (!OB || !raw || typeof raw !== "object" || Array.isArray(raw) || Object.keys(raw).some(k => !OB_KEYS.includes(k))) return null;
  const out = {};
  const p = raw.max_unit_proceeds, r = raw.sell_fee_rate, f = raw.sell_fee_per_unit, t = raw.outcome_tail;
  if (obGiven(p)) {
    if (typeof p === "string" && p.trim().toLowerCase() === "unit_price") out.max_unit_proceeds = "unit_price";
    else { const n = obNum(p); if (n === null || n <= 0) return null; out.max_unit_proceeds = obPlain(n); }
  }
  if (obGiven(r)) { const n = obNum(r); if (n === null || n < 0 || n >= 1) return null; if (n) out.sell_fee_rate = obPlain(n); }
  if (obGiven(f)) { const n = obNum(f); if (n === null || n < 0) return null; if (n) out.sell_fee_per_unit = obPlain(n); }
  if (obGiven(t)) {
    const s = typeof t === "string" ? t.trim().toLowerCase() : "";
    if (!OB.tails.some(x => x.id && x.id === s)) return null;
    out.outcome_tail = s;
  }
  if ((out.sell_fee_rate || out.sell_fee_per_unit) && out.max_unit_proceeds === undefined) return null;
  if (typeof out.max_unit_proceeds === "number" && out.max_unit_proceeds * (1 - (out.sell_fee_rate || 0)) - (out.sell_fee_per_unit || 0) <= 0) return null;
  return out;
}
const obCanon = v => (v === "instrument" ? v : v ? JSON.stringify(OB_KEYS.filter(k => Object.hasOwn(v, k)).map(k => [k, v[k]])) : "");
function obChanges(st, bv) {
  const v = st && st.bounds;
  if (!v) return false;
  if (!bv) return true;
  if (v === "instrument") return !(OB_OWNERS.includes(bv.by) && bv.source === "instrument");
  return obCanon(v) !== obCanon(bv.values) || bv.by === "robot";
}
const bw = k => ((OB && OB.words) || {})[k] || "";
function obWords(v) {
  if (!v || typeof v !== "object") return "";
  const parts = [];
  const kind = v.max_unit_proceeds === undefined ? "" : v.max_unit_proceeds === "unit_price" ? "unit_price" : "amount";
  const o = OB.proceeds.find(x => x.id === kind);
  if (kind && o) parts.push(bw("proceeds_field") + ": " + o.label + (kind === "amount" ? " (" + v.max_unit_proceeds + ")" : ""));
  const fees = [];
  if (v.sell_fee_rate) fees.push(obPlain(v.sell_fee_rate * 100) + bw("rate_label"));
  if (v.sell_fee_per_unit) fees.push(v.sell_fee_per_unit + " " + bw("per_unit_label"));
  if (fees.length) parts.push(bw("fees_field") + ": " + fees.join(" + "));
  const t = OB.tails.find(x => x.id === (v.outcome_tail || ""));
  if (v.outcome_tail && t) parts.push(bw("tail_field") + ": " + t.label);
  return parts.filter(Boolean).join(" · ");
}
function hint(text) {
  return ' data-hint="' + E(text) + '"';
}
function routeCaption(row) {
  const b = buyMap.get(row.buy_bundle), s = sellMap.get(row.sell_bundle);
  const tag = ["seller_lead", "media_placement"].includes(b.kind) ? " (" + human(b.kind) + ")" : "";
  return label("buy_from", b.role) + tag + " → " + label("sell_to", s.role);
}

const LEVELS = ["production", "testing", "unsupported"];
const rank = level => (LEVELS.includes(level) ? LEVELS.indexOf(level) : LEVELS.length);
function supportOf(row, obs, hDays, pol) {
  const fam = (SUP.families || {})[row.family] || {};
  let level = LEVELS.includes(fam.level) ? fam.level : "unsupported";
  const notes = [fam.note || ""];
  const lift = fam.policy_lift || {}, lifted = !!pol && (lift.update || []).includes(pol.update);
  for (const arr of [row.buy_bundle, row.sell_bundle]) {
    let c = (SUP.caps || {})[arr];
    if (c && lifted && (lift.arrangements || []).includes(arr)) c = { max: lift.max, why: lift.why || "" };
    if (c && rank(c.max) > rank(level)) { level = c.max; notes.push(c.why || ""); }
  }
  if (hDays != null && hDays < CM.min_days) { level = "unsupported"; notes.push(WU.cycle_unsupported); }
  return { level, note: notes.filter(Boolean).join(" ").trim(), not_allowed: notAllowed(obs) };
}
function notAllowed(obs) {
  const rule = SUP.not_allowed || {}, o = obs || {};
  return (rule.patterns || []).includes(o.impact_pattern) && (rule.actors || []).includes(o.impact_actor);
}
function levelWord(level) { return level === "unsupported" ? WU.unsupported_badge : (SUP.levels || {})[level] || level; }
function levelTip(level, note) { return [(SUP.tips || {})[level], note].filter(Boolean).join(" — "); }
const bestMaps = pol => (pol && LIFTED && LIFTED[pol.update]) || BEST;
function bestLevel(f, v, pol = null) {
  const m = bestMaps(pol) && bestMaps(pol)[f];
  return m && m.has(v) ? LEVELS[m.get(v)] : "";
}
function optionLift(f, v, pol) {
  const base = rank(bestLevel(f, v));
  for (const fam of Object.values(SUP.families || {})) {
    const lift = fam.policy_lift, ups = (lift && lift.update) || [];
    const on = !!pol && ups.includes(pol.update), u = on ? pol.update : ups[0];
    if (u && rank(bestLevel(f, v, { update: u })) < base) return { lift, on };
  }
  return null;
}
function optionSupport(f, v, how = "hint", pol = null) {
  if (f === "family") return "";
  const say = (lv, why) => how === "hint" ? levelTip(lv, why) : levelWord(lv) + (why ? " — " + why : "");
  const c = (f === "buy_bundle" || f === "sell_bundle") ? (SUP.caps || {})[v] : null, capped = !!c && LEVELS.includes(c.max);
  const lf = optionLift(f, v, pol);
  if (lf && lf.on) {
    const why = [lf.lift.why, capped ? fill(WU.lift_others, { level: levelWord(c.max), why: c.why || "" }) : ""];
    const lv = bestLevel(f, v, pol), text = why.filter(Boolean).join(" ");
    return capped ? say(lv, text) : levelTip(lv, text);
  }
  const note = lf ? lf.lift.listed || "" : "";
  if (capped) return say(c.max, [c.why, note].filter(Boolean).join(" "));
  const lv = bestLevel(f, v);
  return lv && lv !== "production" ? levelTip(lv, note) : "";
}
function levelBadge(level, note = "", how = "tip") {
  return h("span", { class: `ins-lvl ins-lvl-${level}`, [how === "hint" ? "data-hint" : "tip"]: levelTip(level, note) || null },
    levelWord(level));
}
const EX_SEL = ["reference", "update", "execution"];
const EX_CTRL = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/;
const exFields = () => (XR && XR.fields) || [];
const exField = id => exFields().find(f => f.id === id) || null;
const exProfile = id => ((XR && XR.profiles) || []).find(p => p.id === id) || null;
const exOption = (kind, id) => ((XR && XR[kind]) || []).find(x => x.id === id) || null;
const exNumeric = f => f.type === "number" || f.type === "integer";
function exHolds(clause, choices, active) {
  return Object.entries(clause).every(([k, vals]) => (k === "profile" || EX_SEL.includes(k))
    ? vals.includes(choices[k]) : Object.hasOwn(active, k) && vals.includes(active[k]));
}
function exActive(pol, settings) {
  const out = [], seen = {};
  for (const f of exFields()) {
    if ((f.when || []).every(c => exHolds(c, pol, seen))) {
      out.push(f);
      if (Object.hasOwn(settings, f.id)) seen[f.id] = settings[f.id];
    }
  }
  return out;
}
const exOrder = s => Object.fromEntries(exFields().filter(f => Object.hasOwn(s, f.id)).map(f => [f.id, s[f.id]]));
function exDefaults(pol, skip = null) {
  const out = { ...pol, settings: { ...(pol.settings || {}) } }, defs = (XR && XR.enum_defaults) || {};
  for (let i = 0; i <= exFields().length; i++) {
    const add = exActive(out, out.settings).filter(f => f.type === "enum" && Object.hasOwn(defs, f.id)
      && !Object.hasOwn(out.settings, f.id) && !(skip && skip.has(f.id)));
    if (!add.length) break;
    for (const f of add) out.settings[f.id] = defs[f.id];
  }
  out.settings = exOrder(out.settings);
  return out;
}
function exCarry(draft, cur, data = cur) {
  if (!draft) return null;
  const of = p => (p && typeof p === "object" && p.settings && typeof p.settings === "object" ? p.settings : {});
  const ds = of(draft), settings = {};
  const refOf = p => (p && typeof p === "object" ? p.reference || ((exProfile(p.profile) || {}).defaults || {}).reference || "" : "");
  const sameRef = refOf(draft) === refOf(data);
  for (const [k, v] of Object.entries(of(cur))) if (exOwner(k) === "agent") settings[k] = v;
  for (const [k, v] of Object.entries(of(data))) if (exOwner(k) === "app" || (sameRef && exOwner(k) === "data")) settings[k] = v;
  for (const [k, v] of Object.entries(ds)) if (exOwner(k) === "member") settings[k] = v;
  return exCleanDraft({ version: draft.version, profile: draft.profile, reference: draft.reference, update: draft.update,
    execution: draft.execution, settings });
}
function exBaseOf(v, off = false) {
  v = v || {};
  const cur = (v.current && v.current.state && v.current.state.exit) || null;
  const fp = !off && v.draft && v.draft.from_proposal;
  return { pol: fp && typeof fp === "object" && Object.hasOwn(fp, "exit_policy") ? fp.exit_policy || null : cur, data: cur };
}
function exMineOf(pol, v, off = false) {
  const b = exBaseOf(v, off);
  return exCarry(pol, b.pol, b.data);
}
function exResync(st, v) {
  if (!st || !st.exit || !(v && v.draft)) return st;
  const ex = exMineOf(st.exit, v);
  return ex ? { ...st, exit: ex } : st;
}
function exPreset(pid) {
  const p = exProfile(pid);
  return p ? exDefaults({ version: XP.version, profile: pid, ...p.defaults, settings: {} }) : null;
}
function exCleanDraft(raw) {
  if (!XP || !raw || typeof raw !== "object" || Array.isArray(raw) || !Object.keys(raw).length) return null;
  const v = Object.hasOwn(raw, "version") ? raw.version : XP.version;
  if (typeof v !== "number" || v !== XP.version) return null;
  const prof = typeof raw.profile === "string" ? exProfile(raw.profile) : null;
  if (!prof) return null;
  const pol = { version: XP.version, profile: prof.id };
  for (const k of EX_SEL) pol[k] = typeof raw[k] === "string" && prof[k].includes(raw[k]) ? raw[k] : prof.defaults[k];
  const got = raw.settings && typeof raw.settings === "object" && !Array.isArray(raw.settings) ? raw.settings : {};
  const settings = {};
  for (const f of exFields()) {
    if (!(f.when || []).every(c => exHolds(c, pol, settings))) continue;
    const val = got[f.id];
    if (exNumeric(f)) { if (typeof val === "number" && Number.isFinite(val)) settings[f.id] = val; }
    else if (f.type === "enum") { if (typeof val === "string" && f.options.some(o => o.id === val)) settings[f.id] = val; }
    else if (typeof val === "string" && val && val.length <= XP.text_max && !EX_CTRL.test(val)) settings[f.id] = val;
  }
  pol.settings = settings;
  return pol;
}
function exNeed(pol) {
  return ((XR && XR.arrangement) || []).find(a => Object.entries(a.when).every(([k, vals]) => vals.includes(pol[k]))) || null;
}
function exFamilyAccepts(fam, pol) {
  const sc = fam.structural_choices || {};
  if (sc.base === "short.cover") return XW.short;
  const rule = sc.close_rule, words = (exNeed(pol) || {}).words || "";
  if (rule === "exit_policy_h") return "";
  const timing = fill(XW.timing, { family: fam.id, rule, need: words });
  if (sc.base !== "long.asset") return timing;
  if (rule === "through_h" && sc.leg_sequence === "acquire_exit" && pol.execution === "customer_orders") return "";
  if (rule === "at_h" && pol.profile === "deep_book" && pol.execution === "at_horizon") return "";
  if (rule === "immediate" && pol.profile === "deep_book" && pol.execution === "immediate") return "";
  return timing;
}
function exFits(fam, sell, pol) {
  if (!pol) return fam.requires_exit_policy ? fill(XW.required, { family: fam.id, title: fam.title || fam.id }) : "";
  const nd = exNeed(pol);
  if (nd && (sell.role !== nd.role || !nd.price.includes(sell.price)))
    return fill(XW.sell, { need: nd.words, role: nd.role, prices: nd.price.join(ew("or")), sell: sell.id });
  return exFamilyAccepts(fam, pol);
}
function exCheck(raw, fam = null, sell = null) {
  const rep = { binding_status: "", missing_bindings: [], validation_errors: [], conflict: "" }, bad = new Set();
  if (!raw) {
    if (fam && fam.requires_exit_policy) rep.validation_errors.push(fill(XW.required, { family: fam.id, title: fam.title || fam.id }));
    return { pol: null, rep, bad };
  }
  const errs = rep.validation_errors, settings = {}, got = raw.settings || {};
  const err = (k, t, o = {}) => { errs.push(fill(XW[t], { k, ...o })); bad.add(k); };
  for (const f of exFields()) {
    if (!(f.when || []).every(c => exHolds(c, raw, settings))) continue;
    const k = f.id, val = got[k];
    if (val == null || (typeof val === "string" && !val.trim())) { if (!f.optional && exOwner(k) !== "app") rep.missing_bindings.push(k); continue; }
    if (exNumeric(f)) {
      if (typeof val !== "number" || !Number.isFinite(val)) { err(k, "number"); continue; }
      if (f.type === "integer" && !Number.isInteger(val)) { err(k, "integer"); continue; }
      if (f.min != null && val < f.min) { if (f.min > 0 && f.min < 1e-3) err(k, "positive"); else err(k, "min", { lo: f.min }); continue; }
      if (f.max != null && val > f.max) { err(k, "max", { hi: f.max }); continue; }
      settings[k] = val;
    } else if (f.type === "enum") {
      if (!f.options.some(o => o.id === val)) { err(k, "enum", { v: val, ids: f.options.map(o => o.id).join(", ") }); continue; }
      settings[k] = val;
    } else {
      const t = String(val).trim();
      if (t.length > XP.text_max || EX_CTRL.test(t)) { err(k, "text", { n: XP.text_max }); continue; }
      settings[k] = t;
    }
  }
  if (Object.hasOwn(settings, "floor") && Object.hasOwn(settings, "cap") && settings.floor > settings.cap) {
    errs.push(fill(XW.floor_cap, { floor: settings.floor, cap: settings.cap })); bad.add("floor"); bad.add("cap");
  }
  if (Object.hasOwn(settings, "pulse_minutes") && Object.hasOwn(settings, "cycle_minutes") && settings.pulse_minutes >= settings.cycle_minutes) {
    errs.push(fill(XW.pulse_cycle, { pulse: settings.pulse_minutes, cycle: settings.cycle_minutes })); bad.add("pulse_minutes"); bad.add("cycle_minutes");
  }
  const pol = { version: raw.version, profile: raw.profile, reference: raw.reference, update: raw.update, execution: raw.execution, settings };
  if (fam && sell) rep.conflict = exFits(fam, sell, pol);
  rep.binding_status = rep.missing_bindings.length ? "draft" : "bound";
  return { pol, rep, bad };
}
function exExport(pol, rep) {
  return pol ? { ...pol, binding_status: rep.binding_status || "draft", missing_bindings: [...rep.missing_bindings],
    validation_errors: [...rep.validation_errors, ...(rep.conflict ? [rep.conflict] : [])] } : null;
}
function exSuggest(row, pol) {
  const nd = exNeed(pol);
  if (!nd) return null;
  const fams = [];
  if (row) { const fam = familyMap.get(row.family); if (fam && !exFamilyAccepts(fam, pol)) fams.push(fam); }
  const cf = familyMap.get("configured_exit");
  if (cf && !fams.includes(cf)) fams.push(cf);
  const buys = [];
  if (row && (buyMap.get(row.buy_bundle) || {}).ordinary_purchase) buys.push(row.buy_bundle);
  if (cf) buys.push(cf.representative_pair[0]);
  const scopes = [...(row ? [row.sell_venues] : []), ...XP.scopes.filter(sc => !row || sc !== row.sell_venues)];
  for (const fam of fams) for (const b of [...new Set(buys)]) for (const price of nd.price) for (const scope of scopes) {
    const sid = `${nd.role}-${price}-${scope}`;
    if (!sellMap.has(sid) || !buyMap.has(b)) continue;
    const r = engine.resolve([fam.id, b, sid].join("."));
    if (r && !exFits(fam, sellMap.get(sid), pol)) return r;
  }
  return null;
}
function exValue(f, v) {
  if (f && f.type === "enum") return (f.options.find(o => o.id === v) || {}).label || String(v);
  return String(v);
}
function exBrief(pol) {
  if (!pol) return "";
  const prof = exProfile(pol.profile) || {};
  const lab = Object.fromEntries(EX_SEL.map(k => [k, (exOption(k, pol[k]) || {}).label || String(pol[k] || "")]));
  let out = fill(XU.brief_head, { profile: prof.label || pol.profile, ...lab });
  const sets = Object.entries(pol.settings || {}).map(([k, v]) => fill(XU.brief_setting, { label: (exField(k) || {}).label || k, value: exValue(exField(k), v) }));
  if (sets.length) out += " " + sets.join(XU.brief_sep) + ".";
  const miss = exCheck(pol).rep.missing_bindings;
  if (miss.length) out += " " + fill(XU.brief_unbound, { names: miss.map(k => (exField(k) || {}).label || k).join(", ") });
  return out;
}
const EX_BLOCK = ["profile", "update", "execution", "terminal", "residual"];
const exName = k => ({ profile: XU.pricing, update: XU.update, execution: XU.execution })[k] || (exField(k) || {}).label || k;
function exChoices(kind, prof) {
  if (kind === "profile") return [{ id: "", label: XU.none_option, help: XU.none },
    ...((XR && XR.profiles) || []).map(p => ({ id: p.id, label: p.label, help: p.help || "" }))];
  if (kind === "update" || kind === "execution") {
    const ids = prof && (prof[kind] || []).length > 1 ? prof[kind] : [];
    return ids.map(v => { const o = exOption(kind, v) || {}; return { id: v, label: o.label || v, help: o.help || "" }; });
  }
  const f = exField(kind);
  return f && f.type === "enum" ? f.options.map(o => ({ id: o.id, label: o.label || o.id, help: f.help || "" })) : [];
}
function exMissing(rep) {
  const miss = (rep.missing_bindings || []).filter(k => exOwner(k) !== "app");
  return { member: miss.filter(k => exOwner(k) === "member"), robot: miss.filter(k => exOwner(k) !== "member") };
}
const canonExit = p => (p ? JSON.stringify([p.version, p.profile, p.reference, p.update, p.execution, canonObj(p.settings)]) : "");
export async function exitPort(cases) {
  await explorer();
  return cases.map(c => {
    const row = c.route ? engine.resolve(c.route) : null;
    const fam = row ? familyMap.get(row.family) : null, sell = row ? sellMap.get(row.sell_bundle) : null;
    const draft = exCleanDraft(c.raw);
    const { pol, rep } = exCheck(draft, fam, sell);
    const sug = draft && rep.conflict ? exSuggest(row, draft) : (draft && !row ? exSuggest(null, draft) : null);
    return { draft, report: rep, export: exExport(pol, rep), suggested: sug ? sug.id : "", brief: exBrief(draft),
      preset: c.preset ? exPreset(c.preset) : null, active: draft ? exActive(draft, draft.settings).map(f => f.id) : [] };
  });
}

const LI_METHODS = ["single_unit", "product_id", "features", "embedding"];
const LI_GROUPED = ["product_id", "features", "embedding"];
const LI_BUNDLING = ["none", "bundle", "unbundle"];
const LI_IDENT = ["yes", "some_venues", "no"];
const LI_GROUPING_KEYS = ["method", "within", "id", "features", "combine", "threshold", "widen_to", "sales_by", "embedding", "aggregate", "why"];
const LI_LEVEL_KEYS = ["name", "kind", "menu_column", "sales_column"];
const LI_FEATURE_KEYS = ["menu_column", "sales_column", "type", "scale", "tolerance", "weight", "as_of", "why"];
const LI_EMB_KEYS = ["model", "model_version", "dimensions", "store", "text", "sales_text", "distance", "threshold", "widen_to"];
const LI_AGG_KEYS = ["rule", "price", "max_options"];
const LI_BUNDLE_KEYS = ["mode", "units", "ratio", "note"];
const LI_VENUE_KEYS = ["venue", "side", "id_column", "item_id", "maps", "order"];
const LI_CTRL = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g;
const LI_MEMBER = ["grouping.method", "bundling.mode"];
const LWORDS = {
  title: "Line items",
  required: "Required",
  f_grouping: "Grouping",
  f_bundling: "Bundling",
  q_grouping: "How is line-item volume grouping established?",
  q_bundling: "How is bundling handled?",
  m_single_unit: "Single unit bought and sold (not supported by P34 yet)",
  m_product_id: "Product ID exact match (ticker, UPC, ASIN or another identifier)",
  m_features: "Selected features match + thresholds",
  m_embedding: "Embedding distance + threshold",
  b_none: "No bundling",
  b_bundle: "Bundling (not supported yet)",
  b_unbundle: "Unbundling (not supported yet)",
  badge_none: "Not recorded",
  badge_draft: "Draft — missing {names}",
  badge_invalid: "Draft — not valid yet",
  badge_robot: "The robot fills the details",
  badge_robot_tip: "Still to record: {names}. The robot records them when it builds for this rule; the check before the fit judges them.",
  badge_unsupported: "Not supported yet",
  badge_testing: "In testing",
  badge_recorded: "Recorded",
  badge_local: "Draft",
  badge_local_tip: "Its status is shown once the draft has a route.",
  badge_unsaved_tip: "Not saved yet: its status is shown once the draft is saved.",
  rule_line: "The rule: {summary}",
  card: "Line items",
  card_none: "Not recorded — the instrument does not say how units are grouped or how bundling is handled.",
  card_details: "The rule in detail",
  miss: {
    "grouping.method": "how the items are grouped", "grouping.id.levels": "the product ID", "grouping.features": "the features",
    "grouping.combine": "how the features are combined", "grouping.threshold": "the limit of one line",
    "grouping.widen_to": "how far the limit may be widened", "grouping.sales_by": "how sales are matched",
    "grouping.embedding": "the embedding model", "grouping.aggregate": "one line's options", "grouping.why": "why this grouping",
    "bundling.mode": "how bundling is handled", "bundling.units": "what is joined or split", "bundling.ratio": "how many per line",
    venues: "the venues", identifiable: "whether every venue can tell the item", identifiable_note: "which venues cannot, and why",
    name: "the ID name", kind: "the kind of ID", menu_column: "the menu column", sales_column: "the sales column", type: "the type",
    scale: "how it is compared", tolerance: "the tolerance", weight: "the weight", as_of: "the decision-time value", why: "the reason",
    venue: "the venue's name", side: "buys or sells", id_column: "the id column", item_id: "the venue's item id",
    maps: "how a line maps to it", order: "which items an order buys", model: "the model", model_version: "the model version",
    text: "the text columns", dimensions: "the vector width", store: "the vector store", sales_text: "the sales text columns",
    threshold: "the limit of one line", rule: "one line's options", price: "the sale price of a line",
  },
  miss_row: { levels: "ID {n}", features: "feature {n}", venues: "venue {n}" },
};
const liFill = (t, o) => String(t ?? "").replace(/\{(\w+)\}/g, (m, k) => (k in o ? String(o[k]) : m));
const liObj = o => !!o && typeof o === "object" && !Array.isArray(o);
const liStr = v => (typeof v === "string" ? v.replace(LI_CTRL, "").trim() : typeof v === "number" && Number.isFinite(v) ? String(v) : "");
const liNum = v => { const s = liStr(v); if (s === "") return undefined; const n = Number(s); return Number.isFinite(n) ? n : undefined; };
function liCols(v) {
  const parts = Array.isArray(v) ? v : typeof v === "string" ? v.split(/[\s,;]+/) : [];
  return [...new Set(parts.map(liStr).filter(Boolean))];
}
const liPick = (o, keys) => { const out = {}; if (liObj(o)) for (const k of keys) if (o[k] !== undefined && o[k] !== null) out[k] = o[k]; return out; };
const liRows = (a, keys, most) => (Array.isArray(a) ? a.slice(0, most).map(r => liPick(r, keys)) : []);
function liClean(raw) {
  if (!liObj(raw)) return null;
  const g = liPick(raw.grouping, LI_GROUPING_KEYS);
  if (g.within !== undefined) g.within = liCols(g.within);
  if (g.id !== undefined) { const id = liPick(g.id, ["level", "levels"]); id.levels = liRows(id.levels, LI_LEVEL_KEYS, 8); g.id = id; }
  if (g.features !== undefined) g.features = liRows(g.features, LI_FEATURE_KEYS, 24);
  if (g.embedding !== undefined) {
    g.embedding = liPick(g.embedding, LI_EMB_KEYS);
    for (const k of ["text", "sales_text"]) if (g.embedding[k] !== undefined) g.embedding[k] = liCols(g.embedding[k]);
  }
  if (g.aggregate !== undefined) g.aggregate = liPick(g.aggregate, LI_AGG_KEYS);
  const out = { version: 1, grouping: g, bundling: liPick(raw.bundling, LI_BUNDLE_KEYS), venues: liRows(raw.venues, LI_VENUE_KEYS, 24) };
  for (const k of ["identifiable", "identifiable_note"]) if (typeof raw[k] === "string") out[k] = raw[k];
  return out;
}
function liExport(sec) {
  if (!liObj(sec)) return null;
  const g = liObj(sec.grouping) ? sec.grouping : {}, method = LI_METHODS.includes(g.method) ? g.method : "";
  const texts = (row, keys) => { const o = {}; for (const k of keys) { const s = liStr(row[k]); if (s) o[k] = s; } return o; };
  const go = {};
  if (method) go.method = method;
  if (method && method !== "single_unit") { const w = liCols(g.within); if (w.length) go.within = w; }
  if (method === "product_id") {
    const src = liObj(g.id) && Array.isArray(g.id.levels) ? g.id.levels : [], want = liNum(liObj(g.id) ? g.id.level : 0) || 0;
    const levels = []; let level = 0;
    src.forEach((row, i) => {
      const o = texts(liObj(row) ? row : {}, LI_LEVEL_KEYS);
      if (!Object.keys(o).length) return;
      if (i === want) level = levels.length;
      levels.push(o);
    });
    if (levels.length) go.id = { level, levels };
  }
  if (method === "features") {
    const feats = [];
    for (const row of Array.isArray(g.features) ? g.features : []) {
      if (!liObj(row)) continue;
      const o = texts(row, ["menu_column", "sales_column", "type", "scale"]);
      if (o.scale !== "exact") for (const k of ["tolerance", "weight"]) { const n = liNum(row[k]); if (n !== undefined) o[k] = n; }
      if (o.type === "number" && liStr(row.as_of)) o.as_of = liStr(row.as_of);
      const why = liStr(row.why); if (why) o.why = why;
      if (Object.keys(o).length) feats.push(o);
    }
    if (feats.length) go.features = feats;
    for (const k of ["combine", "sales_by"]) { const s = liStr(g[k]); if (s) go[k] = s; }
    for (const k of ["threshold", "widen_to"]) { const n = liNum(g[k]); if (n !== undefined) go[k] = n; }
  }
  if (method === "embedding") {
    if (liObj(g.embedding)) {
      const e = texts(g.embedding, ["model", "model_version", "store"]);
      for (const k of ["text", "sales_text"]) { const cols = liCols(g.embedding[k]); if (cols.length) e[k] = cols; }
      for (const k of ["dimensions", "threshold", "widen_to"]) { const n = liNum(g.embedding[k]); if (n !== undefined) e[k] = n; }
      if (Object.keys(e).length) go.embedding = { ...e, distance: "cosine" };
    }
    const s = liStr(g.sales_by); if (s) go.sales_by = s;
  }
  if (method && method !== "single_unit" && liObj(g.aggregate)) {
    const a = texts(g.aggregate, ["rule", "price"]), n = liNum(g.aggregate.max_options);
    if (n !== undefined) a.max_options = n;
    if (Object.keys(a).length) go.aggregate = a;
  }
  const why = liStr(g.why); if (why) go.why = why;
  const b = liObj(sec.bundling) ? sec.bundling : {}, mode = LI_BUNDLING.includes(b.mode) ? b.mode : "", bo = {};
  if (mode) bo.mode = mode;
  if (mode === "bundle" || mode === "unbundle") { const u = liStr(b.units), n = liNum(b.ratio); if (u) bo.units = u; if (n !== undefined) bo.ratio = n; }
  const note = liStr(b.note); if (note) bo.note = note;
  const venues = [];
  for (const row of Array.isArray(sec.venues) ? sec.venues : []) {
    if (!liObj(row)) continue;
    const o = texts(row, ["venue", "side", "id_column", "item_id", "maps"]), order = liStr(row.order);
    if (order && (o.side === "buy" || o.side === "both") && LI_GROUPED.includes(method)) o.order = order;
    if (Object.keys(o).length) venues.push(o);
  }
  const ident = LI_IDENT.includes(sec.identifiable) ? sec.identifiable : "", inote = liStr(sec.identifiable_note);
  if (!Object.keys(go).length && !Object.keys(bo).length && !venues.length && !ident && !inote) return null;
  const out = { version: 1, grouping: go, bundling: bo, venues };
  if (ident) out.identifiable = ident;
  if (inote) out.identifiable_note = inote;
  return out;
}
const canonLines = sec => JSON.stringify(liExport(sec));
function liFromView(view) {
  if (!liObj(view) || !view.recorded) return null;
  return liClean({ grouping: view.grouping, bundling: view.bundling, venues: view.venues, identifiable: view.identifiable,
    identifiable_note: view.identifiable_note });
}
function liGet(sec, path) {
  let o = sec;
  for (const k of path.split(".")) { if (o == null || typeof o !== "object") return undefined; o = o[k]; }
  return o;
}
function liSet(sec, path, v) {
  const out = liClean(JSON.parse(JSON.stringify(sec || {}))) || { version: 1, grouping: {}, bundling: {}, venues: [] };
  const keys = path.split(".");
  let o = out;
  keys.slice(0, -1).forEach((k, i) => {
    if (o[k] == null || typeof o[k] !== "object") o[k] = /^\d+$/.test(keys[i + 1]) ? [] : {};
    o = o[k];
  });
  const last = keys[keys.length - 1];
  if (Array.isArray(o)) { while (o.length < Number(last)) o.push({}); }
  if (v === undefined) { if (Array.isArray(o)) o[last] = {}; else delete o[last]; } else o[last] = v;
  if (path === "grouping.method" && v && v !== "single_unit" && !Object.keys(out.grouping.aggregate || {}).length) {
    out.grouping.aggregate = { rule: "cheapest_first", price: "median" };
  }
  const m = /^grouping\.features\.(\d+)\.type$/.exec(path);
  if (m && v === "category") out.grouping.features[Number(m[1])].scale = "exact";
  return out;
}
function liMissing(path, words = LWORDS) {
  const W = words.miss || {}, p = String(path);
  if (W[p]) return W[p];
  const m = /(?:^|\.)(levels|features|venues)\[(\d+)\]\.(\w+)$/.exec(p);
  if (m) return liFill((words.miss_row || {})[m[1]] || "{n}", { n: Number(m[2]) + 1 }) + ": " + (W[m[3]] || m[3].replace(/_/g, " "));
  const last = p.split(".").pop().replace(/\[\d+\]/g, "");
  return W[last] || last.replace(/_/g, " ");
}
function liOwners(view) {
  const miss = liObj(view) && Array.isArray(view.missing) ? view.missing.map(String) : [];
  const member = liObj(view) && Array.isArray(view.missing_member) ? view.missing_member.map(String) : miss.filter(p => LI_MEMBER.includes(p));
  const agent = liObj(view) && Array.isArray(view.missing_agent) ? view.missing_agent.map(String) : miss.filter(p => !LI_MEMBER.includes(p));
  return { member, agent };
}
const LI_TONES = { none: "none", choose: "draft", invalid: "bad", unsupported: "unsupported", robot_fills: "robot",
  testing: "testing", recorded: "ok" };
function liBadge(view, words = LWORDS) {
  if (!liObj(view) || !view.recorded) return { text: words.badge_none, tone: "none", tip: "" };
  const sup = view.support || {}, own = liOwners(view), errs = (view.errors || []).length > 0;
  const robot = !errs && !own.member.length && view.status !== "complete" && (own.agent.length > 0 || !!view.robot_fills);
  const robotTip = () => { const n = own.agent.map(p => liMissing(p, words)); return n.length ? liFill(words.badge_robot_tip, { names: n.join(", ") }) : ""; };
  const tips = { unsupported: sup.why || "", testing: sup.why || "", robot: robot ? robotTip() : "" };
  const b = liObj(view.badge) && LI_TONES[view.badge.kind] && typeof view.badge.words === "string" && view.badge.words ? view.badge : null;
  if (b) return { text: b.words, tone: LI_TONES[b.kind], tip: tips[LI_TONES[b.kind]] || "" };
  if (errs) return { text: words.badge_invalid, tone: "bad", tip: "" };
  if (own.member.length) return { text: liFill(words.badge_draft, { names: own.member.map(p => liMissing(p, words)).join(", ") }), tone: "draft", tip: "" };
  if (sup.level === "unsupported") return { text: words.badge_unsupported, tone: "unsupported", tip: tips.unsupported };
  if (robot) return { text: words.badge_robot, tone: "robot", tip: tips.robot };
  if (view.status !== "complete") return { text: words.badge_invalid, tone: "draft", tip: "" };
  if (sup.level === "testing") return { text: words.badge_testing, tone: "testing", tip: tips.testing };
  return { text: words.badge_recorded, tone: "ok", tip: "" };
}
function liChoices(reg, words = LWORDS) {
  const R = reg || {}, q = R.questions || {};
  const opts = (list, ids, pre) => ids.map(id => {
    const o = (Array.isArray(list) ? list : []).find(x => x && x.id === id) || {};
    return { id, label: o.label || words[pre + id] || id, level: o.level || "", why: o.why || "" };
  });
  return [{ kind: "method", path: "grouping.method", name: words.f_grouping, question: q.grouping || words.q_grouping,
    options: opts(R.methods, LI_METHODS, "m_") },
  { kind: "bundling", path: "bundling.mode", name: words.f_bundling, question: q.bundling || words.q_bundling,
    options: opts(R.bundling, LI_BUNDLING, "b_") }];
}

function humanS(sec) {
  if (sec == null) return "";
  sec = Math.round(sec);
  for (const u of [...CM.units].reverse()) {
    if (sec >= u.seconds && (sec / u.seconds >= 1.5 || u.key === "s" || sec % u.seconds === 0)) {
      const x = sec / u.seconds;
      return Math.abs(x - Math.round(x)) < 0.05 ? `${Math.round(x)} ${u.key}` : `${x.toFixed(1)} ${u.key}`;
    }
  }
  return `${Math.round(sec)} s`;
}
function flowStrip(row, hDays, how = "tip") {
  const tipKey = how === "hint" ? "data-hint" : "tip";
  const bi = baseInfo[row.base] || {}, buy = buyMap.get(row.buy_bundle), sell = sellMap.get(row.sell_bundle);
  const short = row.base === "short.cover";
  const leg = (side, b, ico) => h("li", { class: `ins-fs ins-fs-${side}`, [tipKey]: b.terms + " " + b.routing },
    iconEl(ico), h("span", null, bundleLabel(side === "buy" ? "buy_bundle" : "sell_bundle", b.id)));
  const items = [h("li", { class: `ins-fs ins-fs-base ins-base-${bi.slug}`, [tipKey]: bi.blurb || null }, iconEl(bi.icon), h("span", null, bi.short)),
    short ? leg("sell", sell, "route") : leg("buy", buy, "route"),
    ...row.step.map(op => h("li", { class: "ins-fs ins-fs-op", [tipKey]: cap(actions[op] || "") || null }, iconEl("steps"), h("span", null, human(op)))),
    short ? leg("buy", buy, "cover") : leg("sell", sell, "tag"),
    h("li", { class: "ins-fs ins-fs-close", [tipKey]: catalog.fields.close_rule.values[row.close_rule] || null }, iconEl("closeout"),
      h("span", null, label("close_rule", row.close_rule) + (hDays != null ? " · " + humanS(Number(hDays) * 86400) : "")))];
  const steps = items.flatMap((li, i) => (i ? [h("li", { class: "ins-fsep", role: "presentation", "aria-hidden": "true" }, "→"), li] : [li]));
  return h("div", { class: "ins-flow", "data-route": row.id }, h("div", { class: "ins-flowh" }, WU.flow), h("ol", null, steps));
}

if (typeof window !== "undefined") {
  window.addEventListener("resize", () => { for (const f of HIDERS) f(); });
  document.addEventListener("scroll", () => { for (const f of HIDERS) f(); }, true);
}
function wireTooltips(root) {
  const tip = root.querySelector(".gx-tooltip");
  tip.id = "gx-tip-" + (++TIPN);
  let anchor = null;
  function hide() {
    if (anchor) {
      const ids = (anchor.getAttribute("aria-describedby") || "").split(/\s+/).filter(id => id && id !== tip.id);
      if (ids.length) anchor.setAttribute("aria-describedby", ids.join(" ")); else anchor.removeAttribute("aria-describedby");
    }
    anchor = null; tip.hidden = true;
  }
  function show(node) {
    if (!node || !root.contains(node) || node.hidden || !node.dataset.hint) { hide(); return; }
    if (node !== anchor) hide();
    anchor = node;
    tip.textContent = node.dataset.hint; tip.hidden = false;
    const ids = new Set((node.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean));
    ids.add(tip.id); node.setAttribute("aria-describedby", [...ids].join(" "));
    const rect = node.getBoundingClientRect(), box = tip.getBoundingClientRect();
    const left = Math.max(8, Math.min(rect.left, document.documentElement.clientWidth - box.width - 8));
    const below = rect.bottom + 5, top = below + box.height + 8 <= window.innerHeight ? below : Math.max(8, rect.top - box.height - 5);
    tip.style.left = left + "px"; tip.style.top = top + "px";
  }
  root.addEventListener("pointerover", e => { if (e.pointerType !== "touch") show(e.target.closest("[data-hint]")); });
  root.addEventListener("pointerout", e => { if (anchor && !anchor.contains(e.relatedTarget)) hide(); });
  root.addEventListener("focusin", e => show(e.target.closest("[data-hint]")));
  root.addEventListener("focusout", hide);
  root.addEventListener("click", hide, true);
  root.addEventListener("keydown", e => { if (e.key === "Escape" && !tip.hidden) { e.preventDefault(); e.stopPropagation(); hide(); } }, true);
  HIDERS.add(hide);
  return hide;
}

function fitAside(root) {
  let sc = root.parentElement;
  while (sc && sc !== document.body) {
    const o = getComputedStyle(sc).overflowY;
    if (o === "auto" || o === "scroll") break;
    sc = sc.parentElement;
  }
  if (!sc || sc === document.body) sc = document.documentElement;
  const set = () => root.style.setProperty("--gx-vh", `${sc.clientHeight}px`);
  set();
  if (typeof ResizeObserver === "undefined") return () => {};
  const ro = new ResizeObserver(set);
  ro.observe(sc);
  return () => ro.disconnect();
}

function template(uid) {
  const w = WU;
  const lead = w.explore_lead.startsWith(UI.intro) ? w.explore_lead.slice(UI.intro.length).trim() : w.explore_lead;
  const intro = '<header class="gx-intro"><div><h2 class="gx-h1">' + E(UI.title) + '</h2><p>' + E(UI.intro) + '</p><p class="ins-xlead">'
    + E(lead) + ' ' + E(w.draft_lead) + '</p></div>'
    + '<button type="button" class="gx-btn gx-rules">' + E(UI.rules) + '</button></header>';
  return '<div class="gx-page">'
    + '<div class="gx-summary" aria-live="polite"><p class="gx-totals"></p><p class="gx-coverage"></p></div>'
    + '<div class="gx-filters"><span class="gx-filter-label">' + E(UI.selections) + '</span><div class="gx-chips"></div>'
    + '<div class="gx-tools"><button class="gx-link gx-undo" disabled type="button">' + E(UI.undo) + '</button>'
    + '<button class="gx-link gx-clear" disabled type="button">' + E(UI.clear) + '</button></div></div>'
    + '<div class="gx-workspace"><div class="gx-controls"><div class="gx-groups"></div>' + intro + '</div>'
    + '<aside class="gx-side" aria-label="' + E([UI.inspector, UI.brief, UI.results].join(", ")) + '">'
    + '<section class="gx-inspector" aria-labelledby="' + uid + '-insp"><header><h2 id="' + uid + '-insp">' + E(UI.inspector) + '</h2>'
    + '<span class="gx-detail-field"></span></header><div class="gx-inspector-body" tabindex="0" role="region" aria-labelledby="'
    + uid + '-insp" aria-live="polite" aria-atomic="true"><strong class="gx-detail-title"></strong><p class="gx-detail-text"></p></div></section>'
    + '<section class="gx-brief"><header><h2>' + E(UI.brief) + '</h2><span class="gx-status gx-tag"></span></header>'
    + '<div class="gx-id"><small>' + E(UI.shortname) + '</small><code class="gx-name">—</code></div>'
    + '<div class="gx-story" tabindex="0" aria-label="' + E(UI.brief) + '"></div>'
    + '<div class="gx-brief-foot"><button class="gx-btn gx-full" type="button">' + E(UI.full) + '</button>'
    + '<button class="gx-link gx-copy" type="button">' + E(UI.copy) + '</button></div><div class="ins-hc"></div></section>'
    + '<section class="gx-results"><header><h2>' + E(UI.results) + '</h2><span class="gx-match-badge"></span></header>'
    + '<input class="gx-search" aria-label="' + E(UI.search_label) + '" type="search" placeholder="' + E(UI.search) + '">'
    + '<p class="gx-order">' + E(UI.order) + '</p><div class="gx-results-list" tabindex="0" aria-label="' + E(UI.results) + '"></div>'
    + '<footer><button class="gx-link gx-prev" type="button">' + E(UI.prev) + '</button><span class="gx-pagination"></span>'
    + '<button class="gx-link gx-next" type="button">' + E(UI.next) + '</button></footer></section></aside></div></div>'
    + '<div class="gx-tooltip" role="tooltip" hidden></div><div class="gx-message" role="status" aria-live="polite"></div>';
}

function mountExplorer(S) {
  const w = WU;
  const uid = "gx" + (++TIPN);
  const root = h("section", { class: "gx-app", "data-bid": S.bid, "aria-label": UI.title });
  root.innerHTML = template(uid);
  const el = n => root.querySelector(".gx-" + n);
  const exBox = () => root.querySelector('.gx-section[data-group="exit"]');
  const liBox = () => root.querySelector('.gx-section[data-group="lines"]');
  const coBox = () => root.querySelector('.gx-section[data-group="competition"]');
  const obBox = () => root.querySelector('.gx-section[data-group="bounds"]');
  const xq = n => { const b = exBox(); return b ? b.querySelector(".ins-ex" + n) : null; };
  let state = S.state;
  const undoStack = S.undo;
  let result, selected = null, shown, page = 0, visibleRows = [], summary = [];
  let briefParams = {}, lastDetail = null, messageTimer;
  const perPage = 18;
  let D = null;
  const shownSel = new Map();
  const exBuilt = { profile: null };
  const setState = s => { state = s; S.state = s; };
  function touched() { save.touch(S); }
  function checkpoint() {
    undoStack.push(JSON.stringify(state));
    if (undoStack.length > 60) undoStack.shift();
  }
  function change(f, v) {
    checkpoint();
    const editingRoute = state.id && engine.resolve(state.id);
    if (f === "step") state.steps = state.steps.includes(v) ? state.steps.filter(x => x !== v) : [...state.steps, v];
    else if (f === "q" || f === "H_days" || Object.hasOwn(spec.parameters, f)) {
      if (v === "" || v == null) delete state.params[f]; else state.params[f] = Number(v);
    } else {
      const obj = grounding.has(f) ? state.context : state.pins;
      if (obj[f] === v) delete obj[f]; else obj[f] = v;
    }
    if (!grounding.has(f) && !Object.hasOwn(spec.parameters, f)) {
      state.id = "";
      if (editingRoute) {
        const next = engine.facets(engine.eligible, state.pins, state.steps).matches;
        const side = ["buy_price", "buy_from", "buy_venues", "buy_bundle"].includes(f) ? "buy_bundle" : (["sell_price", "sell_to", "sell_venues", "sell_bundle"].includes(f) ? "sell_bundle" : "family");
        const keep = ["family", "buy_bundle", "sell_bundle"].filter(k => k !== side);
        const near = next.filter(r => keep.every(k => r[k] === editingRoute[k]));
        if (near.length === 1) state.id = near[0].id;
      }
    }
    lastDetail = v != null && v !== "" ? { f, v } : null;
    page = 0; touched(); render();
  }
  function sendFile(contents, name, type) {
    const url = URL.createObjectURL(new Blob([contents], { type }));
    const a = document.createElement("a"); a.href = url; a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }
  function message(text) {
    el("message").textContent = text; clearTimeout(messageTimer); messageTimer = setTimeout(() => { el("message").textContent = ""; }, 5000);
  }
  function showDialog(title, html, { focus = true } = {}) {
    if (D && D.content.isConnected) {
      D.title.textContent = title; D.body.innerHTML = html;
      return D.body;
    }
    const t = h("h2", { class: "gx-dialog-title" }, title);
    const body = h("div", { class: "gx-dialog-body", html });
    const content = h("div", { class: "ins-x gx-dialog", "data-bid": S.bid },
      h("header", null, t, h("button", { type: "button", class: "gx-link gx-dismiss", autofocus: focus ? true : null, onclick: () => closeDialog() }, UI.close)),
      body, h("div", { class: "gx-tooltip", role: "tooltip", hidden: true }));
    const hide = wireTooltips(content);
    wire(content);
    const mine = { title: t, body, content };
    mine.close = modal(content, { onClose: () => { hide(); HIDERS.delete(hide); if (D === mine) D = null; } });
    D = mine;
    return body;
  }
  function closeDialog() { if (D) D.close(); }
  const dq = n => (D ? D.body.querySelector(".gx-" + n) : null);
  function choice(f, v) {
    let marks = "", cls = "gx-option", extra = "";
    const level = f === "family" ? ((SUP.families || {})[v] || {}).level || "unsupported" : bestLevel(f, v, state.exit);
    if (level) extra = ' data-level="' + E(level) + '"';
    if (level === "unsupported") cls += " gx-gray";
    marks += levelMarks(level);
    if (f === "family") marks += '<em class="ins-mark ins-mark-cur" hidden>' + E(w.current_tag) + "</em>";
    return '<button class="' + cls + '" type="button" aria-pressed="false"' + hint(choiceHint(f, v)) + ' data-field="' + E(f) + '" data-value="'
      + E(v) + '"' + extra + '><span>' + E(display(f, v)) + marks + '</span><small aria-hidden="true"></small></button>';
  }
  function levelMarks(level) {
    return level === "unsupported" ? '<em class="ins-mark ins-mark-unsupported">' + E(w.unsupported_badge) + "</em>"
      : level === "testing" ? '<em class="ins-mark ins-mark-testing">' + E(levelWord("testing")) + "</em>" : "";
  }
  let paintedMaps = null;
  function paintLevels() {
    const maps = bestMaps(state.exit);
    if (maps === paintedMaps) return;
    const first = paintedMaps === null;
    paintedMaps = maps;
    if (first) return;
    for (const [f, options] of buttons) {
      if (f === "family") continue;
      for (const [v, node] of options) {
        const level = bestLevel(f, v, state.exit), span = node.firstElementChild;
        if (level) node.dataset.level = level; else delete node.dataset.level;
        node.classList.toggle("gx-gray", level === "unsupported");
        for (const m of span.querySelectorAll(".ins-mark-unsupported, .ins-mark-testing")) m.remove();
        span.insertAdjacentHTML("beforeend", levelMarks(level));
        node.dataset.hint = choiceHint(f, v);
      }
    }
  }
  function numberField(f, pre = uid) {
    const p = spec.parameters[f], step = p.type === "integer" ? "1" : "any";
    const min = f === "q" || f === "H_days" ? ' min="0"' : "";
    const p34 = P34_DECIDES.has(f), note = pre + "-p34-" + E(f);
    return '<div class="gx-num' + (p34 ? " ins-p34" : "") + '"><label for="' + pre + '-num-' + E(f) + '">' + E(names[f] || human(f)) + '</label><input id="' + pre + '-num-' + E(f)
      + '" type="number" step="' + step + '"' + min + ' placeholder="' + E(p34 ? "" : UI.unbound) + '" data-param="' + E(f) + '"'
      + (p34 ? ' disabled aria-describedby="' + note + '"' + hint(p.definition + "\n\n" + EW.q_p34) : hint(p.definition))
      + '><small>' + E(p.unit) + '</small>' + (p34 ? '<small class="ins-p34note" id="' + note + '">' + E(EW.q_p34) + "</small>" : "") + "</div>";
  }
  const buttons = new Map();
  function buildControls() {
    const blocks = allGroups.map(g => {
      const boxes = g.fields.map(f => {
        if (f === "H_days") return '<div class="ins-cycslot"></div>';
        if (f === "q") return numberField(f);
        const options = allValues[f].map(v => choice(f, v)).join("");
        return '<div class="gx-field">' + captionHTML(uid + "-title-" + f, f === "base" ? UI.opening_commitment : names[f], captionValues(f))
          + '<div class="gx-options" role="group" aria-labelledby="'
          + uid + '-title-' + f + '">' + options + '<p class="gx-empty" hidden>' + E(UI.no_matches) + "</p></div></div>";
      }).join("");
      const annotation = ["sizing", "response"].includes(g.id) ? '<span class="gx-note">' + E(UI.deployment_inputs) + "</span>" : "";
      return '<section class="gx-section" data-group="' + g.id + '"><header>' + icon(g.icon) + "<h2>" + E(g.name) + "</h2>" + annotation
        + '</header><div class="gx-fields" style="--cols:' + g.fields.length + '">' + boxes + "</div></section>";
    });
    const at = allGroups.findIndex(g => g.id === "variants");
    blocks.splice(at < 0 ? blocks.length : at, 0, (XR ? exBlockHTML() : "") + (CR ? coBlockHTML() : "") + (OB ? obBlockHTML() : "") + (LR ? liBlockHTML() : ""));
    el("groups").innerHTML = blocks.join("");
    for (const node of el("groups").querySelectorAll("button[data-field]")) {
      const f = node.dataset.field;
      if (!buttons.has(f)) buttons.set(f, []);
      buttons.get(f).push([node.dataset.value, node]);
    }
    el("groups").querySelector(".ins-cycslot").replaceWith(cyc.el);
    paintLevels();
  }
  let matchesById = new Set();
  function renderFields() {
    paintLevels();
    for (const [f, options] of buttons) {
      const counts = result.counters[f], ctx = grounding.has(f);
      let active = 0;
      const on = [];
      for (const [v, node] of options) {
        const pinned = f === "step" ? state.steps.includes(v) : (ctx ? state.context : state.pins)[f] === v;
        const count = counts?.get(v) || 0;
        const applied = !!selected && !ctx && (f === "step" ? selected.step.includes(v) : selected[f] === v);
        if (pinned || applied) on.push(display(f, v));
        node.hidden = !ctx && count === 0;
        if (node.hidden) continue;
        active++; node.setAttribute("aria-pressed", String(pinned));
        node.classList.toggle("gx-applied", applied && !pinned);
        const num = ctx ? "" : fmt(count);
        if (node.lastElementChild.textContent !== num) node.lastElementChild.textContent = num;
      }
      options[0][1].parentElement.lastElementChild.hidden = active > 0;
      caption(f, on);
    }
    const q = root.querySelector(`#${uid}-num-q`);
    if (q && document.activeElement !== q) q.value = state.params.q ?? "";
    cyc.paint();
    markCurrent();
    renderDetail();
  }
  function caption(f, vals) {
    const [blk, k] = /^(exit|lines|competition|bounds):/.test(f) ? f.split(":") : ["", f];
    const h3 = root.querySelector(blk === "exit" ? `#${uid}-ex-${k}` : blk === "lines" ? `#${uid}-li-${k}`
      : blk === "competition" ? `#${uid}-co-${k}` : blk === "bounds" ? `#${uid}-ob-${k}` : `#${uid}-title-${f}`);
    if (!h3) return;
    const live = h3.querySelector(".ins-cap") || h3;
    const name = blk === "exit" ? exName(k) : blk === "lines" ? liName(k) : blk === "competition" ? cw("field")
      : blk === "bounds" ? bw(k + "_field") : f === "base" ? UI.opening_commitment : names[f];
    const value = vals.filter(Boolean).join(WU.caption_sep);
    if (h3.dataset.cap === value && live.firstChild) return;
    h3.dataset.cap = value;
    if (!value) { live.textContent = name; return; }
    const [pre, post] = WU.caption.split("{value}");
    live.replaceChildren(fill(pre, { name }), h("span", { class: "ins-capv" }, value), fill(post || "", { name }));
  }
  function captionHTML(id, name, vals, others = []) {
    const [pre, post] = WU.caption.split("{value}");
    const one = (n, v) => "<span>" + E(fill(pre, { name: n })) + '<span class="ins-capv">' + E(v) + "</span>" + E(fill(post || "", { name: n })) + "</span>";
    return '<h3 id="' + id + '"><span class="ins-cap">' + E(name) + '</span><span class="ins-capsz" aria-hidden="true">'
      + [...new Set(vals)].map(v => one(name, v)).join("") + others.map(([n, v]) => one(n, v)).join("") + "</span></h3>";
  }
  function captionValues(f) {
    const vals = allValues[f].map(v => display(f, v));
    if (f !== "step") return vals;
    const seen = new Set();
    for (const row of engine.rows.values()) seen.add(row.step.join("\n"));
    const at = new Map(allValues.step.map((v, i) => [v, i]));
    for (const k of seen) {
      const steps = k.split("\n").filter(v => at.has(v)).sort((x, y) => at.get(x) - at.get(y));
      if (steps.length > 1) vals.push(steps.map(v => display("step", v)).join(WU.caption_sep));
    }
    return vals;
  }
  function markCurrent() {
    const fam = S.v && S.v.current ? S.v.current.family : "";
    for (const [v, node] of buttons.get("family") || []) {
      const on = v === fam;
      node.classList.toggle("gx-cur", on);
      const m = node.querySelector(".ins-mark-cur");
      if (m) m.hidden = !on;
    }
  }
  function chipList() {
    return [...Object.entries(state.pins), ...state.steps.map(v => ["step", v]), ...Object.entries(state.context), ...Object.entries(state.params)];
  }
  function renderChips() {
    const chips = chipList(), box = el("chips");
    box.innerHTML = chips.map(([f, v]) => '<button type="button" data-unpin="' + E(f) + '" data-value="' + E(v) + '"' + hint(UI.remove + definition(f, v)) + ">"
      + E(Object.hasOwn(spec.parameters, f) ? (names[f] || human(f)) + " = " + v : display(f, v)) + " ×</button>").join("")
      + (state.id ? '<button type="button" data-release' + hint(UI.release_hint) + ">" + E(UI.release) + "</button>" : "")
      + (state.exit ? '<button type="button" data-exremove' + hint(XU.remove + "\n\n" + exBrief(state.exit)) + ">"
        + E(fill(XU.chip, { profile: (exProfile(state.exit.profile) || {}).label || state.exit.profile })) + " ×</button>" : "");
    if (!box.childElementCount) box.textContent = UI.no_selections;
    el("clear").disabled = !chips.length && !state.id && !el("search").value && !state.exit;
    el("undo").disabled = !undoStack.length;
  }
  function consensus() {
    if (selected) return selected;
    const s = { ...state.pins };
    if (!result.matches.length || (!Object.keys(s).length && !state.steps.length)) return s;
    for (const f of engine.structural) {
      const counter = result.counters[f];
      if (!s[f] && counter.size === 1) s[f] = counter.keys().next().value;
    }
    return s;
  }
  function bindText(text, params) {
    return text.replace(/\bH\b/g, () => (params.H_days == null ? EW.the_horizon : fill(ew("day_h"), { h: params.H_days })))
      .replace(/\bq\b/g, () => (params.q == null ? EW.the_quantity : String(params.q)));
  }
  function makeBrief() {
    const s = consensus(), family = familyMap.get(s.family), buy = buyMap.get(s.buy_bundle), sell = sellMap.get(s.sell_bundle);
    const isShort = s.base === "short.cover", draftPins = chipList().map(([f, v]) => ({ f, v }));
    const draft = buildNarrative([], draftPins, { ...s, ...state.context, H_days: state.params.H_days?.toString() });
    const sec = EW.sections, sections = [];
    const intro = baseInfo[s.base]?.blurb;
    const first = isShort ? sell : buy, last = isShort ? buy : sell;
    const opening = first ? [intro, first.terms, first.routing].filter(Boolean).join(" ") : draft.stages[0];
    if (opening) sections.push([sec.opening, opening]);
    const venue = last ? last.terms + " " + last.routing : terms(s, isShort ? "buy" : "sell", isShort ? ew("verb_cover") : ew("verb_selling"));
    if (family) {
      sections.push([sec.policy, family.policy]);
      if (venue) sections.push([isShort ? sec.cover : sec.exit, venue]);
    } else if (draft.stages[1]) sections.push([sec.operation, draft.stages[1]]);
    if (draft.stages[2]) sections.push([sec.settlement, draft.stages[2]]);
    else if (selected) sections.push([sec.settlement, catalog.fields.close_rule.values[s.close_rule] + " " + catalog.fields.cash_return.values[s.cash_return]]);
    const context = [...Object.entries(state.context).map(([k, v]) => names[k] + " = " + display(k, v))];
    briefParams = Object.fromEntries(Object.entries(state.params).filter(([k]) => !family || family.parameter_names.includes(k)));
    const params = Object.entries(briefParams).map(([k, v]) => (names[k] || human(k)) + " = " + v);
    if (context.length || params.length) sections.push([sec.deployment, [...context, ...params].join(" · ") + "."]);
    if (!sections.length) {
      const prompt = !result.matches.length ? UI.release_prompt : UI.begin_prompt;
      sections.push([sec.opening, prompt]);
    }
    summary = sections.map(([k, v]) => [k, k === sec.deployment ? v : bindText(v, briefParams)]);

    const draftName = makeShortname(draftPins.filter(p => Object.hasOwn(topics, p.f)), [], s);
    const shortname = selected ? engine.shortname(selected) : (family?.id || draftName || [s.buy_bundle, s.sell_bundle].filter(Boolean).join("_") || "—");
    if (state.exit) summary.push([sec.exit_policy, exBrief(state.exit)]);
    return { family, buy, sell, shortname };
  }
  function briefText() {
    return [shown.shortname, ...summary.map(([title, body]) => title + "\n" + body)].filter(Boolean).join("\n\n");
  }
  function sameAsCurrent() {
    const cur = S.v && S.v.current;
    if (!cur || !selected || selected.id !== cur.route) return false;
    const fam = familyMap.get(selected.family);
    const p = Object.fromEntries(Object.entries(state.params).filter(([k]) => fam.parameter_names.includes(k)));
    return canonObj(p) === canonObj(cur.params) && canonObj(state.context) === canonObj(cur.observations)
      && (S.comment || "") === (cur.comment || "")
      && canonExit(state.exit) === canonExit(cur.state && cur.state.exit)
      && canonLines(state.line_items) === canonLines(linesOfCurrent(cur))
      && !coChanges(state, coView()) && !obChanges(state, obView());
  }
  function renderBrief() {
    shown = makeBrief();
    el("name").textContent = shown.shortname; el("name").title = shown.shortname;
    const kind = sameAsCurrent() ? "current" : (S.v && S.v.draft) || S.dirty || S.inflight ? "draft" : "own";
    el("status").textContent = kind === "current" ? UI.status_current : kind === "draft" ? w.draft_tag
      : selected ? UI.status_configured : UI.status_draft;
    el("status").dataset.tag = kind;
    el("story").innerHTML = summary.map(([k, v]) => "<p><b>" + E(k) + "</b> " + E(v) + "</p>").join("");
    el("copy").disabled = !selected && !chipList().length && !state.exit;
  }
  function exCaptions() {
    const out = [[exName("profile"), XU.none_cap], ...((XR && XR.profiles) || []).map(p => [exName("profile"), p.label])];
    for (const k of ["update", "execution"]) for (const o of (XR && XR[k]) || []) out.push([exName(k), o.label || o.id]);
    for (const k of ["terminal", "residual"]) for (const o of exChoices(k)) out.push([exName(k), o.label]);
    return out;
  }
  function exOptionHTML(kind, o) {
    return '<button class="gx-option" type="button" aria-pressed="false" data-exit="' + E(kind) + '" data-value="' + E(o.id) + '"'
      + hint(o.help || "") + "><span>" + E(o.label) + '</span><small aria-hidden="true"></small></button>';
  }
  function exBlockHTML() {
    const all = exCaptions();
    const field = k => {
      const id = uid + "-ex-" + k;
      return '<div class="gx-field" data-exf="' + k + '"' + (k === "profile" ? "" : " hidden") + ">" + captionHTML(id, exName(k), [], all)
        + '<div class="gx-options" role="group" aria-labelledby="' + id + '">'
        + (k === "update" || k === "execution" ? "" : exChoices(k).map(o => exOptionHTML(k, o)).join("")) + "</div></div>";
    };
    return '<section class="gx-section" data-group="exit" aria-labelledby="' + uid + '-exit"><header>' + icon("cover")
      + '<h2 id="' + uid + '-exit" tabindex="-1">' + E(XU.title) + '</h2><span class="gx-note ins-extag" hidden></span></header>'
      + '<div class="gx-fields" style="--cols:4">' + EX_BLOCK.map(field).join("") + "</div>"
      + '<div class="ins-exrep"><div class="ins-exrep-e" role="alert"></div><div class="ins-exrep-s" aria-live="polite"></div>'
      + '<div class="ins-exrep-c" role="alert"></div></div></section>';
  }
  const exRoute = () => (selected ? { fam: familyMap.get(selected.family), sell: sellMap.get(selected.sell_bundle) } : { fam: null, sell: null });
  function renderExit() {
    const box = XR ? exBox() : null;
    if (!box) return;
    const pol = state.exit || null, prof = pol ? exProfile(pol.profile) : null;
    const on = (k, v) => { for (const b of box.querySelectorAll(`[data-exit="${k}"]`)) b.setAttribute("aria-pressed", String(b.dataset.value === v)); };
    on("profile", pol ? pol.profile : "");
    caption("exit:profile", [prof ? prof.label : XU.none_cap]);
    const pid = pol ? pol.profile : "";
    if (exBuilt.profile !== pid) {
      for (const k of ["update", "execution"]) {
        box.querySelector(`[data-exf="${k}"] .gx-options`).innerHTML = exChoices(k, prof).map(o => exOptionHTML(k, o)).join("");
        shownSel.delete("exit:" + k);
      }
      exBuilt.profile = pid;
    }
    for (const k of EX_BLOCK.slice(1)) {
      const sel = k === "update" || k === "execution", shown = !!pol && (!sel || exChoices(k, prof).length > 1);
      box.querySelector(`[data-exf="${k}"]`).hidden = !shown;
      if (!shown) continue;
      const v = sel ? pol[k] : (pol.settings || {})[k];
      on(k, v == null ? null : String(v));
      const o = exChoices(k, prof).find(x => x.id === v);
      caption("exit:" + k, o ? [o.label] : []);
    }
    const { fam, sell } = exRoute();
    const { rep } = exCheck(pol, fam, sell);
    const miss = exMissing(rep), invalid = rep.validation_errors.length > 0 || !!rep.conflict;
    const tag = xq("tag"), label = k => exName(k);
    tag.hidden = !pol;
    const [text, tone, tip] = !pol ? ["", "", ""] : invalid ? [XU.status_invalid, "invalid", ""]
      : miss.member.length ? [fill(XU.status_choose, { names: miss.member.map(label).join(", ") }), "choose", ""]
        : miss.robot.length ? [fill(miss.robot.length === 1 ? XU.status_robot_1 : XU.status_robot, { n: miss.robot.length }), "robot", XU.robot_tip]
          : [XU.status_set, "set", ""];
    tag.textContent = text; tag.dataset.tag = tone;
    if (tip) tag.setAttribute("data-hint", tip); else tag.removeAttribute("data-hint");
    const errs = [], status = [], conf = [];
    if (rep.validation_errors.length) errs.push(h("ul", { class: "ins-exerr" }, rep.validation_errors.map(e => h("li", null, e))));
    if (pol && !selected) status.push(h("p", { class: "ins-exnoroute" }, XU.no_route));
    if (pol && rep.conflict) {
      const sug = exSuggest(selected, pol);
      conf.push(h("div", { class: "ins-exconf", "data-route": sug ? sug.id : "" },
        h("p", null, h("b", null, XU.conflict), " ", rep.conflict),
        h("p", { class: "ins-exprop" }, sug ? fill(sug.family !== selected.family ? XU.proposed_family : XU.proposed,
          { family: familyMap.get(sug.family).title, sell: bundleLabel("sell_bundle", sug.sell_bundle) }) : XU.proposed_none),
        sug ? h("button", { type: "button", class: "gx-btn", "data-exuse": sug.id, "data-hint": XU.use_route_tip }, XU.use_route) : null));
    }
    for (const [part, nodes] of [["rep-e", errs], ["rep-s", status], ["rep-c", conf]]) {
      const slot = xq(part), key = nodes.map(n => [n.className, n.dataset.route || "", n.textContent].join("\u0001")).join("\u0002");
      if (slot.dataset.key !== key) { slot.dataset.key = key; slot.replaceChildren(...nodes); }
    }
  }
  function exportBlock() {
    if (!selected) return "";
    const { fam, sell } = exRoute(), { rep } = exCheck(state.exit || null, fam, sell);
    return rep.validation_errors[0] || rep.conflict || "";
  }
  function chooseExit(pid) {
    if (!XR || !exProfile(pid)) return;
    checkpoint();
    if (state.exit && state.exit.profile === pid) { delete state.exit; lastDetail = { f: "exitp", v: "" }; touched(); render(); return; }
    const prev = state.exit, base = exPreset(pid);
    state.exit = exMine({ ...base, settings: { ...base.settings, ...(prev ? prev.settings : {}) } });
    if (!selected) {
      const sug = exSuggest(null, state.exit);
      if (sug && Object.entries(state.pins).every(([k, v]) => sug[k] === v) && state.steps.every(t => sug.step.includes(t))) state.id = sug.id;
    }
    lastDetail = { f: "exitp", v: pid }; page = 0;
    touched(); render(); pageToSelected();
  }
  function exMine(pol) { return exMineOf(pol, S.v, !!S.propOff); }
  function setExitChoice(kind, v) {
    if (!state.exit) return;
    if (state.exit[kind] === v) { lastDetail = { f: "exitc", v: kind + ":" + v }; renderDetail(); return; }
    checkpoint();
    state.exit = exMine({ ...state.exit, [kind]: v });
    lastDetail = { f: "exitc", v: kind + ":" + v };
    touched(); render();
  }
  function setExitSetting(kind, v) {
    if (!state.exit) return;
    if ((state.exit.settings || {})[kind] === v) { lastDetail = { f: "exits", v: kind + ":" + v }; renderDetail(); return; }
    checkpoint();
    state.exit = exMine({ ...state.exit, settings: { ...(state.exit.settings || {}), [kind]: v } });
    lastDetail = { f: "exits", v: kind + ":" + v };
    touched(); render();
  }
  function exitClick(kind, v) {
    if (kind === "profile") { if (v) chooseExit(v); else if (state.exit) removeExit(false); else { lastDetail = { f: "exitp", v: "" }; renderDetail(); } }
    else if (kind === "update" || kind === "execution") setExitChoice(kind, v);
    else setExitSetting(kind, v);
  }
  function refocus(node) { if (node && node.isConnected) node.focus({ preventScroll: true }); }
  function removeExit(back = true) {
    if (!state.exit) return;
    const pid = state.exit.profile, box = exBox();
    checkpoint(); delete state.exit; lastDetail = { f: "exitp", v: "" }; touched(); render();
    if (back) refocus(box && box.querySelector(`[data-exit="profile"][data-value="${pid}"]`));
  }
  function useExitRoute() {
    const sug = state.exit ? exSuggest(selected, state.exit) : null;
    if (!sug) return;
    checkpoint();
    state.pins = Object.fromEntries(Object.entries(state.pins).filter(([k, v]) => sug[k] === v));
    state.steps = state.steps.filter(t => sug.step.includes(t));
    state.id = sug.id;
    lastDetail = { f: "route", v: sug.id }; page = 0; el("search").value = "";
    touched(); render(); pageToSelected();
    refocus(root.querySelector(`#${uid}-exit`));
  }
  const liView = () => { const v = S.v || {}; return (v.draft && v.draft.line_items) || (v.current && v.current.line_items) || null; };
  const liNeeded = () => { const v = S.v || {}, c = v.current, d = v.draft; return !!(v.line_items_required || (c && c.line_items && c.line_items.required) || (d && d.line_items && d.line_items.required)); };
  const liName = k => (liChoices(LR, lwords()).find(c => c.kind === k) || {}).name || k;
  function liOptionHTML(c, o) {
    const level = LEVELS.includes(o.level) ? o.level : "";
    const tip = [c.question, level && level !== "production" ? levelTip(level, o.why) : ""].filter(Boolean).join("\n\n");
    return '<button class="gx-option' + (level === "unsupported" ? " gx-gray" : "") + '" type="button" aria-pressed="false" data-lines="'
      + E(c.kind) + '" data-value="' + E(o.id) + '"' + (level ? ' data-level="' + E(level) + '"' : "") + hint(tip) + "><span>" + E(o.label)
      + levelMarks(level) + '</span><small aria-hidden="true"></small></button>';
  }
  function liBlockHTML() {
    const ch = liChoices(LR, lwords());
    return '<section class="gx-section" data-group="lines" aria-labelledby="' + uid + '-lines"><header>' + icon("doc")
      + '<h2 id="' + uid + '-lines" tabindex="-1">' + E(lw("title")) + '</h2><span class="gx-note ins-lireq" hidden>' + E(lw("required"))
      + '</span><span class="gx-note ins-libadge"></span></header><div class="gx-fields" style="--cols:' + ch.length + '">'
      + ch.map(c => {
        const id = uid + "-li-" + c.kind;
        return '<div class="gx-field" data-lif="' + E(c.kind) + '">' + captionHTML(id, c.name, c.options.map(o => o.label))
          + '<div class="gx-options" role="group" aria-labelledby="' + id + '">' + c.options.map(o => liOptionHTML(c, o)).join("") + "</div></div>";
      }).join("") + '</div><p class="ins-lisum" hidden></p><div class="ins-lirep"><div class="ins-lirep-e" role="alert"></div></div>'
      + '<div class="ins-liregroup" hidden></div></section>';
  }
  function liShown() {
    const sec = state.line_items || null, view = liView(), W = lwords();
    const typed = (!view || !view.recorded) && !!liExport(sec);
    const vsec = view && view.recorded && (S.dirty || S.inflight > 0 || !!S.failed) ? liFromView(view) : null;
    const moved = !!vsec && liChoices(LR, W).some(c => (liGet(sec, c.path) || "") !== (liGet(vsec, c.path) || ""));
    return { sec, view, typed, moved };
  }
  function liLocalCard(ls) {
    const W = lwords(), tip = ls.moved ? W.badge_unsaved_tip : W.badge_local_tip;
    const picks = liChoices(LR, W).map(c => [c.name, (c.options.find(o => o.id === (liGet(ls.sec, c.path) || "")) || {}).label || ""])
      .filter(([, v]) => v);
    return h("div", { class: "ins-licard", "data-status": "local" },
      h("span", { class: "ins-litag", "data-tag": "draft", tip: tip || null }, W.badge_local),
      picks.length ? h("ul", { class: "ins-exul" }, picks.map(([k, v]) => h("li", null, h("b", null, k, ": "), v))) : null);
  }
  function renderLines() {
    const box = LR ? liBox() : null;
    if (!box) return;
    const { sec, view, typed, moved } = liShown(), W = lwords();
    for (const c of liChoices(LR, W)) {
      const v = liGet(sec, c.path) || "";
      for (const b of box.querySelectorAll(`[data-lines="${c.kind}"]`)) b.setAttribute("aria-pressed", String(b.dataset.value === v));
      const o = c.options.find(x => x.id === v);
      caption("lines:" + c.kind, o ? [o.label] : []);
    }
    box.querySelector(".ins-lireq").hidden = !(liNeeded() || (S.v || {}).line_items_expected);
    const badge = typed || moved ? { text: W.badge_local, tone: "draft", tip: moved ? W.badge_unsaved_tip : W.badge_local_tip }
      : liBadge(view, W), tag = box.querySelector(".ins-libadge");
    tag.textContent = badge.text; tag.dataset.tag = badge.tone;
    const tip = [badge.text, badge.tip].filter(Boolean).join("\n\n");
    if (tag.getAttribute("data-hint") !== tip) tag.setAttribute("data-hint", tip);
    const whole = !moved && !!view && view.recorded && view.status === "complete" && !!view.summary;
    const sum = box.querySelector(".ins-lisum"), words = whole ? fill(W.rule_line, { summary: view.summary }) : "";
    sum.hidden = !words;
    if (sum.textContent !== words) sum.textContent = words;
    const errs = view && (view.errors || []).length ? [h("ul", { class: "ins-exerr" }, view.errors.map(e => h("li", null, e)))] : [];
    const slot = box.querySelector(".ins-lirep-e"), key = errs.map(n => n.textContent).join("\u0002");
    if (slot.dataset.key !== key) { slot.dataset.key = key; slot.replaceChildren(...errs); }
    renderRegroup(box);
  }
  function renderRegroup(box) {
    const slot = box.querySelector(".ins-liregroup");
    if (!slot) return;
    const R = (S.v || {}).regroup || null;
    const key = R ? JSON.stringify([R.state, R.label, R.running || "", R.button ? R.button.label : ""]) : "";
    slot.hidden = !R;
    if (slot.dataset.key === key) return;
    slot.dataset.key = key;
    if (!R) { slot.replaceChildren(); return; }
    const btn = R.button ? h("button", { type: "button", class: "btn sm", tip: R.button.tip || null, onclick: async ev => {
      const ok = await confirmAction({ title: R.button.confirm_title, text: R.button.confirm, okText: R.button.label, steer: false });
      if (!ok) return;
      ev.target.disabled = true;
      try {
        const r = await api(`businesses/${S.bid}/instrument/regroup`, { body: {} });
        if (r && r.toast) toast(r.toast, "success", 7000);
      } catch (e) {
        toast(String((e && e.message) || e), "error", 9000);
      } finally {
        await redrawTab(S);
      }
    } }, R.button.label) : null;
    slot.replaceChildren(...[h("p", { class: "small ins-lirg", "data-state": R.state }, R.label),
      R.running ? h("p", { class: "small muted" }, R.running) : null, btn].filter(Boolean));
  }
  function chooseLines(kind, v) {
    const c = liChoices(LR, lwords()).find(x => x.kind === kind);
    if (!c || !c.options.some(o => o.id === v) || liGet(state.line_items, c.path) === v) { lastDetail = { f: "lines", v: kind + ":" + v }; renderDetail(); return; }
    checkpoint();
    state.line_items = liSet(state.line_items, c.path, v);
    lastDetail = { f: "lines", v: kind + ":" + v };
    touched(); renderLines(); renderChips(); renderBrief(); renderDetail(); paintHC(); revealSelected();
  }
  const coView = () => (S.v && S.v.competition) || null;
  function coPressed() {
    if (state.competition) return state.competition.mode;
    const cv = coView();
    return cv && cv.mode_by !== "default" ? cv.mode : "";
  }
  const coMode = id => CR.modes.find(m => m.id === id) || null;
  function coOptionHTML(m) {
    return '<button class="gx-option" type="button" aria-pressed="false" data-comp="mode" data-value="' + E(m.id) + '"'
      + hint(cap(m.how)) + "><span>" + E(m.label) + '<em class="ins-mark ins-mark-cur" hidden>' + E(w.current_tag) + "</em>"
      + '</span><small aria-hidden="true"></small></button>';
  }
  function coBlockHTML() {
    const id = uid + "-co-mode";
    return '<section class="gx-section" data-group="competition" aria-labelledby="' + uid + '-comp"><header>' + icon("rivals")
      + '<h2 id="' + uid + '-comp" tabindex="-1">' + E(cw("title")) + '</h2><span class="gx-note ins-cotag" hidden></span></header>'
      + '<div class="gx-fields" style="--cols:4"><div class="gx-field" data-cof="mode">'
      + captionHTML(id, cw("field"), CR.modes.map(m => m.label))
      + '<div class="gx-options" role="group" aria-labelledby="' + id + '">' + CR.modes.map(coOptionHTML).join("") + "</div></div>"
      + '<div class="ins-corep"></div></div></section>';
  }
  function renderCompetition() {
    const box = CR ? coBox() : null;
    if (!box) return;
    const cv = coView(), on = coPressed(), inForce = cv ? cv.mode : "";
    for (const node of box.querySelectorAll("[data-comp]")) {
      node.setAttribute("aria-pressed", String(node.dataset.value === on));
      const cur = node.dataset.value === inForce;
      node.classList.toggle("gx-cur", cur);
      const mark = node.querySelector(".ins-mark-cur");
      if (mark) mark.hidden = !cur;
    }
    const o = coMode(on);
    caption("competition:mode", o ? [o.label] : []);
    const tag = box.querySelector(".ins-cotag");
    tag.hidden = !cv;
    if (cv) {
      const [text, tone, tip] = cv.complete ? [cw("tag_set"), "set", fill(cw("tag_set_tip"), { fp: cv.fingerprint })]
        : [cw("tag_robot"), "robot", cw("tag_robot_tip")];
      tag.textContent = text; tag.dataset.tag = tone;
      if (tag.getAttribute("data-hint") !== tip) tag.setAttribute("data-hint", tip);
    }
    const lines = [];
    if (cv && cv.note) lines.push(["note", cv.note]);
    if (coChanges(state, cv)) lines.push(["draft", fill(cw("draft_line"), { mode: o ? o.label : on })]);
    if (cv) {
      if (cv.recommendation_line) lines.push(["rec", cv.recommendation_line]);
      if (cv.assessment_line) lines.push(["assess", cv.assessment_line]);
      const wn = cv.wins || {};
      if (wn.sentence || wn.app_sentence) lines.push(["wins", wn.sentence || wn.app_sentence]);
      if (wn.sentence && wn.app_sentence && wn.app_sentence !== wn.sentence) lines.push(["app", fill(cw("app_counts"), { s: wn.app_sentence })]);
      for (const d of wn.differs || []) lines.push(["warn", d]);
      for (const t of cv.warnings || []) lines.push(["warn", t]);
    }
    const said = box.querySelector(".ins-corep"), key = JSON.stringify(lines);
    if (said.dataset.key !== key) {
      said.dataset.key = key;
      said.replaceChildren(...lines.map(([k, t]) => h("p", { class: "ins-co-" + k }, t)));
    }
  }
  function chooseCompetition(v) {
    if (!coMode(v)) return;
    lastDetail = { f: "competition", v };
    if (coPressed() === v) { renderDetail(); return; }
    checkpoint();
    const cv = coView();
    if (cv && cv.mode === v && cv.mode_by !== "default") delete state.competition;
    else state.competition = { mode: v };
    touched(); renderCompetition(); renderBrief(); renderDetail(); paintHC(); revealSelected();
  }
  const obView = () => (S.v && S.v.bounds) || null;
  const obShown = () => (state.bounds === "instrument" ? (obView() || {}).derived || {} : state.bounds || (obView() || {}).values || {});
  const obDraftLine = () => (state.bounds === "instrument"
    ? fill(bw("draft_instrument"), { what: obWords((obView() || {}).derived) || bw("proceeds_none") })
    : fill(bw("draft_line"), { what: obWords(state.bounds) || bw("proceeds_none") }));
  const obKindOf = v => (v.max_unit_proceeds === undefined ? "" : v.max_unit_proceeds === "unit_price" ? "unit_price" : "amount");
  let obEdit = null;
  const obEditOf = v => ({ kind: obKindOf(v), amount: obKindOf(v) === "amount" ? String(v.max_unit_proceeds) : "",
    rate: v.sell_fee_rate ? String(obPlain(v.sell_fee_rate * 100)) : "", per: v.sell_fee_per_unit ? String(v.sell_fee_per_unit) : "",
    tail: v.outcome_tail || "", pending: false });
  function obCompose(e) {
    const out = {};
    if (e.kind === "unit_price") out.max_unit_proceeds = "unit_price";
    else if (e.kind === "amount") { if (e.amount.trim() === "") return null; out.max_unit_proceeds = e.amount; }
    if (e.kind && e.rate.trim() !== "") { const n = obNum(e.rate); if (n === null) return null; out.sell_fee_rate = n / 100; }
    if (e.kind && e.per.trim() !== "") out.sell_fee_per_unit = e.per;
    if (e.tail) out.outcome_tail = e.tail;
    return obClean(out);
  }
  function obOptionHTML(field, o) {
    return '<button class="gx-option" type="button" aria-pressed="false" data-bounds="' + field + '" data-value="' + E(o.id) + '"'
      + hint(o.how) + "><span>" + E(o.label) + '<em class="ins-mark ins-mark-cur" hidden>' + E(w.current_tag) + "</em>"
      + '</span><small aria-hidden="true"></small></button>';
  }
  function obNumHTML(k, label) {
    return '<div class="gx-num ins-obnum" data-obn="' + k + '"><label for="' + uid + "-obn-" + k + '">' + E(label) + "</label>"
      + '<input id="' + uid + "-obn-" + k + '" type="number" step="any" min="0" inputmode="decimal" data-bnum="' + k + '">'
      + '<small class="ins-oberr" hidden>' + E(bw("bad_number")) + "</small></div>";
  }
  function obBlockHTML() {
    const pid = uid + "-ob-proceeds", fid = uid + "-ob-fees", tid = uid + "-ob-tail";
    return '<section class="gx-section" data-group="bounds" aria-labelledby="' + uid + '-bounds"><header>' + icon("ceiling")
      + '<h2 id="' + uid + '-bounds" tabindex="-1">' + E(bw("title")) + '</h2><span class="gx-note ins-obtag" hidden></span></header>'
      + '<div class="gx-fields" style="--cols:4">'
      + '<div class="gx-field" data-obf="proceeds">' + captionHTML(pid, bw("proceeds_field"), OB.proceeds.map(o => o.label))
      + '<div class="gx-options" role="group" aria-labelledby="' + pid + '">' + OB.proceeds.map(o => obOptionHTML("proceeds", o)).join("") + "</div>"
      + obNumHTML("amount", bw("amount_label")) + "</div>"
      + '<div class="gx-field" data-obf="fees"><p class="ins-obh" id="' + fid + '">' + E(bw("fees_field")) + "</p>"
      + '<div class="ins-obfees" role="group" aria-labelledby="' + fid + '">' + obNumHTML("rate", bw("rate_label")) + obNumHTML("per", bw("per_unit_label"))
      + '</div><p class="ins-oboff">' + E(bw("fees_off")) + "</p></div>"
      + '<div class="gx-field" data-obf="tail">' + captionHTML(tid, bw("tail_field"), OB.tails.map(o => o.label))
      + '<div class="gx-options" role="group" aria-labelledby="' + tid + '">' + OB.tails.map(o => obOptionHTML("tail", o)).join("") + "</div></div>"
      + '<div class="ins-obrep"></div></div></section>';
  }
  function renderBounds() {
    const box = OB ? obBox() : null;
    if (!box) return;
    const bv = obView(), shownV = obShown(), inForce = (bv && bv.values) || {};
    if (!obEdit || (!obEdit.pending && !box.contains(document.activeElement))) obEdit = obEditOf(shownV);
    const e = obEdit;
    for (const node of box.querySelectorAll("[data-bounds]")) {
      const f = node.dataset.bounds, v = node.dataset.value;
      node.setAttribute("aria-pressed", String((f === "proceeds" ? e.kind : e.tail) === v));
      const cur = !!bv && (f === "proceeds" ? obKindOf(inForce) : inForce.outcome_tail || "") === v;
      node.classList.toggle("gx-cur", cur);
      const mark = node.querySelector(".ins-mark-cur");
      if (mark) mark.hidden = !cur;
    }
    const kindO = OB.proceeds.find(o => o.id === e.kind), tailO = OB.tails.find(o => o.id === e.tail);
    caption("bounds:proceeds", kindO ? [kindO.label] : []);
    caption("bounds:tail", tailO ? [tailO.label] : []);
    for (const [k, on] of [["amount", e.kind === "amount"], ["rate", !!e.kind], ["per", !!e.kind]]) {
      const wrap = box.querySelector(`[data-obn="${k}"]`), input = wrap.querySelector("input");
      if (k === "amount") wrap.hidden = !on; else input.disabled = !on;
      if (document.activeElement !== input && input.value !== e[k] && e[k] !== "?") input.value = e[k];
      const raw = e[k].trim(), n = obNum(raw);
      const bad = on && raw !== "" && (input.validity.badInput || n === null || n < 0 || (k === "amount" && n <= 0) || (k === "rate" && n >= 100));
      wrap.querySelector(".ins-oberr").hidden = !bad;
      input.toggleAttribute("aria-invalid", bad);
    }
    box.querySelector(".ins-oboff").hidden = !!e.kind;
    const tag = box.querySelector(".ins-obtag");
    tag.hidden = !bv;
    if (bv) {
      const [text, tone] = bv.source === "robot" ? [bw("tag_robot"), "robot"]
        : bv.source === "member" || bv.source === "agent" ? [bw("tag_member"), "member"]
        : Object.keys(inForce).length ? [bw("tag_instrument"), "instrument"] : [bw("tag_none"), "none"];
      tag.textContent = text; tag.dataset.tag = tone;
      if (tag.getAttribute("data-hint") !== bv.note) tag.setAttribute("data-hint", bv.note || "");
    }
    const lines = [];
    if (bv && bv.note) lines.push(["note", bv.note]);
    if (obChanges(state, bv)) lines.push(["draft", obDraftLine()]);
    else if (bv && bv.ceiling) lines.push(["ceiling", bv.ceiling]);
    if (bv && bv.source !== "instrument" && state.bounds !== "instrument") lines.push(["use", bw("use_instrument")]);
    const fd = bv && bv.findings;
    if (fd && Array.isArray(fd.lines)) { lines.push(["fhead", fd.head]); for (const t of fd.lines) lines.push(["finding", t]); }
    const said = box.querySelector(".ins-obrep"), key = JSON.stringify(lines);
    if (said.dataset.key !== key) {
      said.dataset.key = key;
      said.replaceChildren(...lines.map(([k, t]) => k === "use"
        ? h("p", { class: "ins-ob-use" }, h("button", { class: "gx-btn ins-obuse", type: "button", "data-obuse": "1" }, t))
        : h("p", { class: "ins-ob-" + k }, t)));
    }
  }
  function obApply() {
    const v = obCompose(obEdit);
    obEdit.pending = v === null;
    if (v !== null) {
      const bv = obView();
      const back = !!bv && bv.by !== "robot" && obCanon(v) === obCanon(bv.values);
      if (back ? !!state.bounds : obCanon(v) !== obCanon(state.bounds) || !state.bounds) {
        if (!obEdit.typing) checkpoint();
        if (back) delete state.bounds; else state.bounds = v;
        touched();
      }
    }
    renderBounds(); renderBrief(); paintHC();
  }
  function chooseBounds(field, v) {
    const list = field === "proceeds" ? OB.proceeds : OB.tails;
    if (!list.some(o => o.id === v)) return;
    lastDetail = { f: "bounds", v: field + ":" + v };
    const key = field === "proceeds" ? "kind" : "tail";
    if (!obEdit || obEdit[key] === v) { renderDetail(); return; }
    obEdit = { ...obEdit, [key]: v, typing: false };
    obApply(); renderDetail(); revealSelected();
    if (field === "proceeds" && v === "amount") { const n = obBox().querySelector('[data-bnum="amount"]'); if (n && !n.value) n.focus(); }
  }
  function typeBounds(node, done) {
    const k = node.dataset.bnum;
    if (!obEdit || !["amount", "rate", "per"].includes(k)) return;
    const was = obEdit.typing === k;
    obEdit = { ...obEdit, [k]: node.validity.badInput ? "?" : node.value, typing: done ? false : k };
    if (!was && !done) { const v = obCompose(obEdit); if (v !== null && obCanon(v) !== obCanon(state.bounds)) checkpoint(); }
    obApply();
  }
  function useInstrumentBounds() {
    const bv = obView();
    if (!bv || state.bounds === "instrument") return;
    checkpoint();
    state.bounds = "instrument";
    obEdit = { ...obEditOf(bv.derived || {}), typing: false };
    touched(); renderBounds(); renderBrief(); paintHC();
  }
  function longStory() {
    const long = dq("long-story");
    if (long) long.innerHTML = summary.map(([k, text]) => "<h3>" + E(k) + "</h3><p>" + E(text) + "</p>").join("");
  }
  function renderResults(resetScroll = true) {
    const query = el("search").value.trim().toLowerCase();
    const tokens = query.split(/\s+/).filter(Boolean);
    visibleRows = tokens.length ? result.matches.filter(r => {
      const text = (r.id + " " + familyMap.get(r.family).title + " " + routeCaption(r) + " " + r.id.replace(/[_\-.]/g, " ")).toLowerCase();
      return tokens.every(t => text.includes(t));
    }) : result.matches;
    const leadByFamily = new Map();
    for (const row of visibleRows) {
      const pair = familyMap.get(row.family).representative_pair;
      if (!leadByFamily.has(row.family) || (row.buy_bundle === pair[0] && row.sell_bundle === pair[1])) leadByFamily.set(row.family, row);
    }
    visibleRows = [...leadByFamily.values(), ...visibleRows.filter(row => leadByFamily.get(row.family) !== row)];
    const pages = Math.ceil(visibleRows.length / perPage);
    page = Math.max(0, Math.min(page, pages - 1)); const slice = visibleRows.slice(page * perPage, (page + 1) * perPage);
    el("match-badge").textContent = fmt(visibleRows.length);
    const cur = S.v && S.v.current ? S.v.current.route : "";
    el("results-list").innerHTML = slice.map(r => {
      const f = familyMap.get(r.family);
      const line = label("buy_price", r.buy_price) + " / " + label("sell_price", r.sell_price) + " · " + label("buy_venues", r.buy_venues) + " / " + label("sell_venues", r.sell_venues);
      const sup = supportOf(r, null, null, state.exit);
      const marks = (r.id === cur ? '<em class="ins-mark ins-mark-cur">' + E(w.current_tag) + "</em>" : "") + levelMarks(sup.level);
      return '<button type="button" class="gx-route' + (sup.level === "unsupported" ? " gx-gray" : "") + (r.id === cur ? " gx-cur" : "") + '" data-route="'
        + E(r.id) + '" data-level="' + sup.level + '" aria-pressed="' + (selected?.id === r.id) + '"'
        + hint([routeCaption(r), f.policy].join(". ") + (sup.level !== "production" ? "\n\n" + levelTip(sup.level, sup.note) : ""))
        + "><strong>" + E(f.title) + "</strong><span>" + E(routeCaption(r)) + "</span><span>" + E(line) + "</span>" + marks + "</button>";
    }).join("");
    if (!slice.length) {
      const guidance = query ? UI.try_search : UI.release_more;
      el("results-list").innerHTML = '<p class="gx-empty">' + E(guidance) + "</p>";
    }
    if (resetScroll) el("results-list").scrollTop = 0;
    el("pagination").textContent = pages ? fill(UI.page, { n: fmt(page + 1), pages: fmt(pages) }) : UI.zero_routes;
    el("prev").disabled = page === 0; el("next").disabled = page + 1 >= pages;
  }
  function render() {
    result = engine.facets(engine.eligible, state.pins, state.steps);
    matchesById = new Set(result.matches.map(r => r.id));
    selected = state.id ? result.matches.find(r => r.id === state.id) : null;
    if (state.id && !selected) { state.id = ""; touched(); }
    if (!selected && result.matches.length === 1) selected = result.matches[0];
    const n = result.matches.length, f = result.matchedFamilies.size;
    el("totals").innerHTML = fill(UI.totals, { n: E(fmt(n)), routes: E(n === 1 ? UI.route_1 : UI.route_n), f: E(fmt(f)),
      policies: E(f === 1 ? UI.policy_1 : UI.policy_n) });
    el("coverage").textContent = fill(UI.coverage, { buy: engine.buys.length, sell: engine.sells.length });
    renderFields(); renderExit(); renderCompetition(); renderBounds(); renderLines(); renderChips(); renderBrief(); renderResults(); paintHC();
    revealSelected();
  }
  function pageToSelected() {
    if (!selected) return;
    const i = visibleRows.findIndex(r => r.id === selected.id);
    if (i >= 0 && Math.floor(i / perPage) !== page) { page = Math.floor(i / perPage); renderResults(); shownSel.delete("route"); revealSelected(); }
  }
  function revealSelected(force = false) {
    if (!root.isConnected) return;
    const lists = [];
    for (const [f, opts] of buttons) {
      const first = opts.find(([, n]) => !n.hidden && (n.getAttribute("aria-pressed") === "true" || n.classList.contains("gx-applied")));
      lists.push([f, opts[0][1].parentElement, first ? first[1] : null, first ? first[0] : ""]);
    }
    for (const [blk, box] of [["exit", XR ? exBox() : null], ["competition", CR ? coBox() : null], ["bounds", OB ? obBox() : null],
      ["lines", LR ? liBox() : null]]) {
      if (box) for (const list of box.querySelectorAll(".gx-field:not([hidden]) > .gx-options")) {
        const n = list.querySelector('[aria-pressed="true"]'), first = list.querySelector("[data-exit], [data-lines], [data-comp], [data-bounds]");
        if (first) lists.push([blk + ":" + (first.dataset.exit || first.dataset.lines || first.dataset.comp || first.dataset.bounds), list, n, n ? n.dataset.value : ""]);
      }
    }
    const rid = selected ? selected.id : "", rl = el("results-list");
    if (rid && (force || shownSel.get("route") !== rid) && ![...rl.querySelectorAll(".gx-route")].some(n => n.dataset.route === rid)) {
      const i = visibleRows.findIndex(r => r.id === rid);
      if (i >= 0) { page = Math.floor(i / perPage); renderResults(); }
    }
    const rn = rid ? rl.querySelector('.gx-route[aria-pressed="true"]') : null;
    lists.push(["route", rl, rn, rid]);
    for (const [key, box, node, id] of lists) {
      if (!force && shownSel.get(key) === id) continue;
      if (node && !scrollInto(box, node)) continue;
      shownSel.set(key, id);
    }
  }
  function scrollInto(box, node) {
    const b = box.getBoundingClientRect(), r = node.getBoundingClientRect();
    if (!b.height || !r.height) return false;
    const top = r.top - b.top - box.clientTop + box.scrollTop;
    if (top < box.scrollTop || top + r.height > box.scrollTop + box.clientHeight)
      box.scrollTop = r.height >= box.clientHeight ? Math.round(top)
        : Math.max(0, Math.round(top - (box.clientHeight - r.height) / 2));
    return true;
  }

  function fullBrief() {
    const sections = summary.map(([k, v]) => "<h3>" + E(k) + "</h3><p>" + E(v) + "</p>").join("");
    const routeFacts = selected ? "<h3>" + E(UI.configured_route) + "</h3><p><code>" + E(selected.id) + "</code></p>"
      + "<p>" + E(bundleLabel("buy_bundle", selected.buy_bundle)) + " → " + E(bundleLabel("sell_bundle", selected.sell_bundle)) + "</p>"
      + '<div class="ins-dsup"></div><div class="ins-dflow"></div>' : "";
    const binding = shown.family ? "<h3>" + E(UI.deployment_parameters) + '</h3><div class="gx-params">'
      + shown.family.parameter_names.filter(f => f !== "q" && f !== "H_days").map(f => numberField(f, uid + "d")).join("")
      + "</div><p>" + E(UI.params_note) + "</p>" : "";
    const ls = LR ? liShown() : null, lv = ls ? ls.view : null, local = !!ls && (ls.typed || ls.moved);
    const lines = (lv && lv.recorded) || local ? '<div class="ins-dlines"><h3>' + E(lw("card")) + "</h3></div>" : "";
    const cv = CR ? coView() : null, cmo = CR ? coMode(coPressed() || (cv ? cv.mode : "")) : null;
    const comp = cmo ? '<div class="ins-dcomp"><h3>' + E(cw("title")) + "</h3><p>" + E(fill(WU.caption, { name: cw("field"), value: cmo.label }))
      + "</p>" + (coChanges(state, cv) ? "<p>" + E(fill(cw("draft_line"), { mode: cmo.label })) + "</p>" : cv && cv.note ? "<p>" + E(cv.note) + "</p>" : "")
      + "</div>" : "";
    const bv = OB ? obView() : null, bshown = OB && (state.bounds || bv) ? obWords(obShown()) : "";
    const bnd = OB && (state.bounds || bv) ? '<div class="ins-dbounds"><h3>' + E(bw("title")) + "</h3><p>" + E(bshown || bw("proceeds_none"))
      + "</p>" + (obChanges(state, bv) ? "<p>" + E(obDraftLine()) + "</p>" : bv && bv.note ? "<p>" + E(bv.note) + "</p>" : "")
      + "</div>" : "";
    const blocked = exportBlock();
    const body = showDialog(shown.family?.title || UI.brief, routeFacts + '<div class="gx-long-story">' + sections + "</div>" + comp + bnd + lines + binding
      + (selected ? '<button type="button" class="gx-btn gx-json"' + (blocked ? " disabled" : "") + ">" + E(UI.download) + "</button>"
        + (blocked ? '<p class="ins-exoff">' + E(fill(XU.export_off, { why: blocked })) + "</p>" : "") : ""));
    if (selected) {
      const sup = supportOf(selected, state.context, state.params.H_days, state.exit);
      body.querySelector(".ins-dsup").replaceChildren(levelBadge(sup.level, sup.note, "hint"), sup.note ? h("span", { class: "ins-supnote" }, sup.note) : "");
      body.querySelector(".ins-dflow").replaceChildren(flowStrip(selected, state.params.H_days, "hint"));
    }
    if (lines) body.querySelector(".ins-dlines").append(local ? liLocalCard(ls) : linesCard(lv));
    for (const input of body.querySelectorAll("[data-param]")) input.value = state.params[input.dataset.param] ?? "";
    const json = dq("json");
    if (json) json.onclick = () => {
      const row = selected, f = familyMap.get(row.family), b = buyMap.get(row.buy_bundle), s = sellMap.get(row.sell_bundle);
      const choices = { ...f.structural_choices, buy_from: b.role, buy_price: b.price, buy_venues: b.scope, sell_to: s.role, sell_price: s.price, sell_venues: s.scope };
      const obj = { candidate_id: row.id, instrument_shortname: shown.shortname, family_id: f.id, buy_bundle: b.id, sell_bundle: s.id,
        choices, policy: f.policy, facts: { purchase_arrangement: b.terms, sale_arrangement: s.terms, purchase_routing: b.routing, sale_routing: s.routing },
        parameters: briefParams, observations: state.context, parameter_names: f.parameter_names,
        combined_description: summary.map(p => p[1]).join("\n\n") };
      if (exportBlock()) return;
      if (state.exit) { const c = exCheck(state.exit, f, s); obj.exit_policy = exExport(c.pol, c.rep); }
      const li = LR ? liExport((!S.dirty && !S.inflight && liFromView(liView())) || state.line_items) : null;
      if (li) obj.line_items = li;
      sendFile(JSON.stringify(obj, null, 2) + "\n", "HyperC_" + row.id + ".json", "application/json");
    };
  }
  function renderDetail() {
    const detail = lastDetail || (selected ? { f: "route", v: selected.id } : null);
    const f = detail?.f, v = detail?.v;
    if (f === "competition" && CR) {
      const m = coMode(String(v)) || {};
      el("detail-field").textContent = cw("field"); el("detail-title").textContent = m.label || String(v);
      el("detail-text").textContent = [cap(m.how || ""), cw("lead"), cw("later")].filter(Boolean).join("\n\n");
      el("detail-text").parentElement.scrollTop = 0;
      return;
    }
    if (f === "bounds" && OB) {
      const [kind, id] = String(v).split(":"), o = (kind === "tail" ? OB.tails : OB.proceeds).find(x => x.id === id) || {};
      el("detail-field").textContent = bw(kind + "_field"); el("detail-title").textContent = o.label || id;
      el("detail-text").textContent = [o.how || "", bw("lead")].filter(Boolean).join("\n\n");
      el("detail-text").parentElement.scrollTop = 0;
      return;
    }
    if (f === "exitp" || f === "exitc" || f === "exits" || f === "lines") {
      const [kind, id] = f === "exitp" ? ["profile", String(v || "")] : String(v).split(":");
      let field, title = id, text = "";
      if (f === "lines") {
        const c = liChoices(LR, lwords()).find(x => x.kind === kind) || { options: [] }, o = c.options.find(x => x.id === id) || {};
        const lv = LEVELS.includes(o.level) && o.level !== "production" ? levelWord(o.level) + (o.why ? " — " + o.why : "") : "";
        field = c.name || kind; title = o.label || id; text = [c.question, lv].filter(Boolean).join("\n\n");
      } else {
        const o = (f === "exitc" ? exChoices(kind, exProfile((state.exit || {}).profile)) : exChoices(kind)).find(x => x.id === id)
          || (f === "exitc" ? exOption(kind, id) : null) || {};
        field = exName(kind); title = o.label || id; text = o.help || "";
      }
      el("detail-field").textContent = field; el("detail-title").textContent = title; el("detail-text").textContent = text;
      el("detail-text").parentElement.scrollTop = 0;
      return;
    }
    let title = UI.choose, text = UI.choose_text;
    if (detail) {
      title = f === "route" ? familyMap.get(engine.resolve(v).family).title
        : spec.parameters[f] ? (names[f] || human(f)) : display(f, v);
      text = definition(f, v);
      if (f === "base") {
        const base = catalog.bases[v]; text = [text, base.close, base.examples].filter(Boolean).join("\n\n");
      } else if (f === "family") {
        const family = familyMap.get(v), s = family.structural_choices;
        text += "\n\n" + display("operations", s.operations) + " · " + display("close_rule", s.close_rule) + ". " + spec.routing_rules[family.routing_rule];
        const lv = ((SUP.families || {})[v] || {});
        if (lv.level) text += "\n\n" + levelWord(lv.level) + (lv.note ? " — " + lv.note : "");
      } else if (Object.hasOwn(spec.parameters, f)) {
        text += "\n\n" + UI.unit + spec.parameters[f].unit;
        if (f === "H_days") text += "\n\n" + w.cycle + " — " + w.cycle_lead;
        if (P34_DECIDES.has(f)) text += "\n\n" + EW.q_p34;
      }
      const sup = f === "route" ? "" : optionSupport(f, v, "detail", state.exit);
      if (sup) text += "\n\n" + sup;
    }
    el("detail-field").textContent = detail ? (f === "route" ? UI.matching_route : Object.hasOwn(spec.parameters, f) ? UI.deployment_parameter : names[f] || human(f)) : "";
    el("detail-title").textContent = title;
    el("detail-text").textContent = text;
    el("detail-text").parentElement.scrollTop = 0;
  }
  function choiceHint(f, v) {
    const sup = optionSupport(f, v, "hint", state.exit), more = sup ? "\n\n" + sup : "";
    if (f === "buy_bundle" || f === "sell_bundle") {
      const bundle = (f === "buy_bundle" ? buyMap : sellMap).get(v);
      return bundle.terms + " " + bundle.routing + more;
    }
    if (f === "operations") return actionSentence(v) + more;
    if (f === "family") {
      const lv = (SUP.families || {})[v] || {};
      return definition(f, v) + (lv.level && lv.level !== "production" ? "\n\n" + levelTip(lv.level, lv.note) : "");
    }
    return definition(f, v) + more;
  }

  let editingNumber = null;
  function updateNumber(node, commit) {
    const f = node.dataset.param;
    if (!f) return;
    const raw = node.value;
    if (node.validity.badInput || (raw !== "" && (!validParam(f, raw) || !node.validity.valid))) {
      if (commit) {
        node.value = state.params[f] ?? "";
        message(fill(spec.parameters[f].type === "integer" ? UI.valid_whole : UI.valid_number, { name: names[f] || human(f) }));
      }
      return;
    }
    const v = raw === "" ? undefined : Number(raw);
    if (v === state.params[f]) return;
    if (editingNumber !== node) checkpoint();
    editingNumber = node;
    if (v == null) delete state.params[f]; else state.params[f] = v;
    lastDetail = v == null ? null : { f, v }; touched(); renderChips(); renderBrief();
    renderDetail(); paintHC(); longStory();
  }
  function inspectParameter(e) {
    const f = e.target.dataset && e.target.dataset.param;
    if (f) { lastDetail = { f, v: e.target.value }; renderDetail(); }
  }
  function wire(node) {
    node.addEventListener("click", event => {
      const b = event.target.closest("button");
      if (!b || !node.contains(b)) return;
      if (b.dataset.exit) exitClick(b.dataset.exit, b.dataset.value);
      else if (b.hasAttribute("data-exremove")) removeExit();
      else if (b.dataset.exuse) useExitRoute();
      else if (b.dataset.lines) chooseLines(b.dataset.lines, b.dataset.value);
      else if (b.dataset.comp) chooseCompetition(b.dataset.value);
      else if (b.dataset.bounds) chooseBounds(b.dataset.bounds, b.dataset.value);
      else if (b.dataset.obuse) useInstrumentBounds();
      else if (b.dataset.field) change(b.dataset.field, b.dataset.value);
      else if (b.dataset.unpin) {
        const f = b.dataset.unpin; change(f, Object.hasOwn(spec.parameters, f) ? "" : b.dataset.value);
      } else if (b.hasAttribute("data-release") || b.dataset.route) {
        checkpoint(); state.id = b.dataset.route && b.dataset.route !== state.id ? b.dataset.route : "";
        lastDetail = b.dataset.route ? { f: "route", v: b.dataset.route } : null;
        touched(); render();
      }
    });
    node.addEventListener("focusin", inspectParameter);
    node.addEventListener("click", inspectParameter);
    node.addEventListener("keydown", event => {
      const b = event.target.closest("button[data-field], button[data-exit], button[data-lines], button[data-comp], button[data-bounds]");
      if (!b || !["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      const siblings = [...b.parentElement.querySelectorAll(".gx-option:not([hidden])")], pos = siblings.indexOf(b);
      const index = event.key === "Home" ? 0 : event.key === "End" ? siblings.length - 1 : Math.max(0, Math.min(siblings.length - 1, pos + (event.key === "ArrowDown" ? 1 : -1)));
      event.preventDefault(); siblings[index].focus();
    });
    node.addEventListener("input", e => { if (e.target.dataset.param) updateNumber(e.target, false); });
    node.addEventListener("change", e => { if (e.target.dataset.param) updateNumber(e.target, true); });
    node.addEventListener("focusout", e => { if (e.target.dataset.param) { updateNumber(e.target, true); editingNumber = null; } });
    node.addEventListener("input", e => { if (e.target.dataset.bnum) typeBounds(e.target, false); });
    node.addEventListener("change", e => { if (e.target.dataset.bnum) typeBounds(e.target, true); });
    for (const t of ["input", "change"]) node.addEventListener(t, e => { e.target._typed = false; });
  }
  function rulesDialog() {
    const family = shown.family;
    function ruleText(side, req) {
      const parts = Object.entries(req).map(([k, vs]) => {
        const key = { role: side === "buy" ? "buy_from" : "sell_to", price: side === "buy" ? "buy_price" : "sell_price", scope: side === "buy" ? "buy_venues" : "sell_venues" }[k];
        if (key) return names[key] + " · " + vs.map(v => display(key, v)).join(ew("or"));
        if (k === "ordinary_purchase") return UI.ordinary;
        return human(k) + " · " + vs.map(v => human(v)).join(ew("or"));
      });
      return parts.join(". ") || UI.any_side;
    }
    const specifics = family ? "<h3>" + E(family.title) + "</h3><p>" + E(family.policy) + "</p><p><b>" + E(UI.buy_req) + "</b> " + E(ruleText("buy", family.buy_requires))
      + "</p><p><b>" + E(UI.sell_req) + "</b> " + E(ruleText("sell", family.sell_requires)) + "</p><p><b>" + E(UI.venue_rule) + "</b> "
      + E(spec.routing_rules[family.routing_rule]) + "</p>" : "";
    showDialog(UI.rules_title, "<p>" + E(UI.rules_1) + "</p><p>" + fill(E(UI.rules_2), { f: engine.families.length, b: engine.buys.length,
      s: engine.sells.length, n: fmt(engine.rows.size) }).replace(/&lt;b&gt;/g, "<b>").replace(/&lt;\/b&gt;/g, "</b>") + "</p><p>" + E(UI.rules_3)
      + "</p><p>" + E(UI.rules_4) + "</p>" + specifics);
  }

  const cyc = (() => {
    const floor = CM.floor_s, min = CM.min_s, max = CM.max_s, k = CM.write_off_k;
    const units = CM.units, ok = units.filter(u => u.supported);
    const L = Math.log(max / floor);
    const toX = s => Math.round(1000 * Math.log(Math.max(floor, Math.min(max, s)) / floor) / L);
    const toS = x => floor * Math.pow(max / floor, x / 1000);
    const minX = toX(min);
    const unitS = key => (units.find(u => u.key === key) || {}).seconds || 86400;
    const unitFor = s => { s = Math.round(s); for (const u of [...ok].reverse()) if (s >= u.seconds * 1.5 || (s >= u.seconds && s % u.seconds === 0)) return u.key; return ok[0].key; };
    const show = x => +x.toFixed(x >= 10 ? 0 : x >= 1 ? 1 : 2);
    const exact = (sec, u) => +((Math.round(sec * 10) / 10) / unitS(u)).toPrecision(6);
    const okUnit = key => ok.some(x => x.key === key);
    const nm = names.H_days;
    const range = h("input", { type: "range", min: 0, max: 1000, step: 1, class: "ins-range", "aria-label": w.cycle });
    const num = h("input", { type: "number", min: 0, step: "any", class: "ins-hnum", "aria-label": nm, placeholder: UI.unbound,
      id: `${uid}-num-H_days`, "data-hint": spec.parameters.H_days.definition });
    const sel = h("select", { class: "ins-hunit", "aria-label": nm },
      units.map(u => h("option", { value: u.key, disabled: u.supported ? null : true, title: u.supported ? null : w.cycle_unsupported }, u.label)));
    const warn = h("p", { class: "ins-hwarn", role: "status", hidden: true }, w.cycle_unsupported);
    const wo = h("p", { class: "ins-hwo" });
    const track = h("div", { class: "ins-rangebox", style: { "--ins-off": String(minX / 1000) } }, range);
    const ends = h("div", { class: "ins-ends", "aria-hidden": "true" }, h("span", null, humanS(floor)),
      h("span", { class: "ins-endmin", style: { left: `calc(8px + (100% - 16px) * ${minX / 1000})` } }, humanS(min)), h("span", null, humanS(max)));
    const presets = h("div", { class: "ins-hpresets", role: "group", "aria-label": w.cycle },
      CM.presets.map(s => h("button", { type: "button", class: "ins-hchip", "data-hs": s }, humanS(s))));
    const box = h("div", { class: "gx-num ins-cycf", "data-hparam": "H_days" },
      h("label", { for: `${uid}-num-H_days`, "data-hint": w.cycle_lead }, w.cycle, h("small", { class: "ins-hname" }, " · ", nm)),
      track, ends, h("div", { class: "ins-hin" }, num, sel), presets, warn, wo);
    let editing = false;
    let pref = null;
    const prefFor = sec => (pref && okUnit(pref.unit) && (pref.sec == null ? sec == null : sec != null && Math.abs(pref.sec - sec) < 1)
      ? pref.unit : null);
    const secOf = () => (state.params.H_days != null ? Number(state.params.H_days) * 86400 : null);
    function paint({ keepNum = false } = {}) {
      const sec = secOf(), has = sec != null;
      const est = S.v && S.v.cycle && S.v.cycle.seconds >= min && S.v.cycle.seconds <= max ? S.v.cycle.seconds : null;
      const rest = has ? sec : est || 86400;
      const inside = box.contains(document.activeElement);
      const u = inside && okUnit(sel.value) ? sel.value : prefFor(sec) || unitFor(rest);
      if (!keepNum && document.activeElement !== num) num.value = has ? String(exact(sec, u)) : "";
      if (!inside) sel.value = u;
      if (document.activeElement !== range) range.value = String(toX(rest));
      range.setAttribute("aria-valuetext", has ? humanS(sec) : UI.unbound);
      track.classList.toggle("unset", !has);
      const woOn = has && sec >= min;
      wo.textContent = woOn ? fill(w.cycle_write_off, { value: humanS(sec * k) }) : "\u00a0";
      wo.style.visibility = woOn ? "" : "hidden";
      if (has && sec < min) warn.hidden = false;
      else if (!inside) warn.hidden = true;
      for (const c of presets.children) c.classList.toggle("on", has && Math.abs(Number(c.dataset.hs) - sec) < 1);
    }
    function set(sec, { unit = null, from = "" } = {}) {
      let clamped = false;
      if (sec != null) {
        if (sec < min) { sec = min; clamped = true; }
        if (sec > max) sec = max;
        if (from === "range") {
          const ru = unitFor(sec);
          sec = Math.max(min, Math.min(max, show(sec / unitS(ru)) * unitS(ru)));
        }
        pref = unit && okUnit(unit) ? { unit, sec } : null;
        const u = prefFor(sec) || unitFor(sec);
        if (from !== "num") num.value = String(exact(sec, u));
        sel.value = u;
      } else pref = null;
      warn.hidden = !clamped;
      const days = sec == null ? undefined : Math.round(sec / 86400 * 1e6) / 1e6;
      if (days === state.params.H_days) { paint({ keepNum: from === "num" }); if (clamped) warn.hidden = false; return; }
      if (!editing) checkpoint();
      editing = true;
      if (days == null) delete state.params.H_days; else state.params.H_days = days;
      lastDetail = days == null ? null : { f: "H_days", v: days };
      touched(); renderChips(); renderBrief(); renderDetail(); paintHC();
      paint({ keepNum: from === "num" });
      if (clamped) warn.hidden = false;
    }
    range.addEventListener("input", () => {
      const x = Number(range.value);
      if (x <= minX) { range.value = String(minX); set(min, { from: "range" }); if (x < minX) warn.hidden = false; return; }
      set(toS(x), { from: "range" });
    });
    const typed = () => {
      const x = Number(num.value), s = x * unitS(sel.value);
      if (!num.value.trim()) return { empty: true };
      if (num.validity.badInput || !isFinite(s) || s < 0) return { bad: true };
      return { s };
    };
    num.addEventListener("input", () => {
      const t = typed();
      if (t.empty || t.bad || t.s === 0) return;
      if (t.s < min) { warn.hidden = false; return; }
      set(t.s, { unit: sel.value, from: "num" });
    });
    num.addEventListener("change", () => {
      const t = typed();
      if (t.empty) { set(null); return; }
      if (t.bad) {
        const sec = secOf();
        num.value = sec != null ? String(exact(sec, okUnit(sel.value) ? sel.value : unitFor(sec))) : "";
        paint(); message(fill(UI.valid_number, { name: nm })); return;
      }
      set(t.s || min, { unit: sel.value });
    });
    sel.addEventListener("change", () => {
      const sec = secOf();
      pref = okUnit(sel.value) ? { unit: sel.value, sec } : null;
      if (sec != null) { num.value = String(exact(sec, sel.value)); warn.hidden = sec >= min; }
    });
    presets.addEventListener("click", e => { const b = e.target.closest("[data-hs]"); if (b) { editing = false; set(Number(b.dataset.hs), { from: "chip" }); editing = false; } });
    box.addEventListener("focusin", () => { lastDetail = { f: "H_days", v: state.params.H_days ?? "" }; renderDetail(); });
    box.addEventListener("focusout", e => { if (!box.contains(e.relatedTarget)) editing = false; });
    range.addEventListener("pointerup", () => { editing = false; });
    return { el: box, paint };
  })();

  const hc = {
    sup: h("div", { class: "ins-hc-sup" }),
    na: h("p", { class: "ins-hc-na", hidden: true, role: "alert" }),
    comment: h("textarea", { rows: 3, class: "ins-hc-ta", "aria-label": w.comment }),
    status: h("div", { class: "ins-hc-status" }),
  };
  hc.comment.value = S.comment || "";
  hc.comment.addEventListener("input", () => { S.comment = hc.comment.value; touched(); renderBrief(); });
  root.querySelector(".ins-hc").append(hc.sup, hc.na,
    h("label", { class: "ins-hc-c" }, h("span", null, w.comment), hc.comment, h("small", null, w.comment_hint)), hc.status);
  function paintHC() {
    const sup = selected ? supportOf(selected, state.context, state.params.H_days, state.exit) : null;
    hc.sup.dataset.level = sup ? sup.level : "";
    hc.sup.replaceChildren(...(sup ? [levelBadge(sup.level, sup.note, "hint"), sup.note ? h("span", { class: "ins-supnote" }, sup.note) : ""] : []));
    const na = notAllowed(state.context);
    hc.na.hidden = !na;
    hc.na.replaceChildren(...(na ? [h("b", null, levelWord("not_allowed"), " "), (SUP.tips || {}).not_allowed || ""] : []));
    hc.status.replaceChildren(...statusPart(S, !!selected).filter(Boolean));
  }

  const hideTip = wireTooltips(root);
  wire(root);
  el("rules").onclick = rulesDialog;
  el("undo").onclick = () => {
    if (!undoStack.length) return;
    const e = JSON.parse(undoStack.pop()), withComment = !!(e && e.state && typeof e.comment === "string");
    setState(validated(withComment ? e.state : e));
    if (withComment) { S.comment = e.comment; hc.comment.value = e.comment; }
    if (withComment && Object.hasOwn(e, "propOff")) { S.propOff = !!e.propOff; S.propBack = !e.propOff; }
    page = 0; lastDetail = null; touched(); render();
  };
  el("clear").onclick = () => {
    checkpoint();
    const li = state.line_items, co = state.competition, bo = state.bounds;
    setState(cleanState());
    if (li) state.line_items = li;
    if (co) state.competition = co;
    if (bo) state.bounds = bo;
    el("search").value = ""; page = 0; lastDetail = null; touched(); render();
  };
  el("search").oninput = () => { page = 0; renderResults(); renderChips(); };
  el("prev").onclick = () => { page--; renderResults(); }; el("next").onclick = () => { page++; renderResults(); };
  el("full").onclick = fullBrief;
  el("copy").onclick = async () => {
    try { await navigator.clipboard.writeText(briefText()); message(UI.copied); }
    catch {
      const body = showDialog(UI.copy_title, '<textarea aria-label="' + E(UI.brief) + '" readonly rows="12" style="width:100%">' + E(briefText()) + "</textarea>");
      body.querySelector("textarea").select();
    }
  };

  buildControls();
  render();
  pageToSelected();

  return {
    el: root,
    render,
    paintHC,
    reload() {
      state = S.state; lastDetail = null; page = 0; obEdit = null;
      if (document.activeElement !== hc.comment) hc.comment.value = S.comment || "";
      render(); pageToSelected();
    },
    update() { markCurrent(); cyc.paint(); renderCompetition(); renderBounds(); renderLines(); renderBrief(); renderResults(false); paintHC(); },
    load(raw, comment) {
      const carried = !S.propOff && (!!S.propBack || !!(S.v && S.v.draft && S.v.draft.from_proposal));
      undoStack.push(JSON.stringify({ state, comment: S.comment || "", propOff: !carried }));
      if (undoStack.length > 60) undoStack.shift();
      S.propOff = true; S.propBack = false;
      setState(validated(raw)); S.comment = comment || ""; hc.comment.value = S.comment;
      lastDetail = null; page = 0; el("search").value = ""; touched(); render(); pageToSelected();
    },
    sameAsCurrent: () => sameAsCurrent(),
    remember() {
      const a = document.activeElement, focus = a && root.contains(a) ? a : null;
      const scrolls = [...root.querySelectorAll(".gx-side, .gx-options, .gx-results-list, .gx-story, .gx-inspector-body")].map(e => [e, e.scrollTop]);
      const shown = new Map(shownSel);
      return () => {
        for (const [e, t] of scrolls) if (e.scrollTop !== t) e.scrollTop = t;
        shownSel.clear(); for (const [k, x] of shown) shownSel.set(k, x);
        if (focus && focus.isConnected && (!document.activeElement || document.activeElement === document.body)) focus.focus({ preventScroll: true });
      };
    },
    hideTip,
    reveal: force => revealSelected(force),
  };
}

const canonObj = o => JSON.stringify(Object.keys(o || {}).sort().map(k => [k, o[k]]));
const canon = s => JSON.stringify([canonObj(s.pins), [...(s.steps || [])].sort(), canonObj(s.context), canonObj(s.params), s.id || "",
  canonExit(s.exit), canonLines(s.line_items), s.competition ? s.competition.mode : "", obCanon(s.bounds)]);
function linesOfCurrent(cur) {
  if (!cur) return null;
  return liClean(cur.state && cur.state.line_items) || liFromView(cur.line_items);
}
function withLines(state, part) {
  if (!LR || !state) return state;
  const li = liClean(state.line_items) || liFromView(part && part.line_items);
  return li ? { ...state, line_items: li } : state;
}
function serverState(v) {
  if (v.draft && v.draft.draft_state) return { state: withLines(v.draft.draft_state, v.draft), comment: v.draft.comment || "" };
  if (v.current && v.current.state) return { state: withLines(v.current.state, v.current), comment: v.current.comment || "" };
  return { state: cleanState(), comment: "" };
}
const save = {
  touch(S) {
    const fresh = !S.dirty || S.savedNote;
    S.dirty = true;
    S.savedNote = false;
    clearTimeout(S.timer);
    S.timer = setTimeout(() => save.flush(S), SAVE_MS);
    if (fresh && S.x) S.x.paintHC();
  },
  flush(S) {
    clearTimeout(S.timer);
    if (S.dirty) {
      S.dirty = false;
      S.chain = S.chain.then(() => save.send(S)).catch(() => {  });
    }
    return S.chain;
  },
  async send(S) {
    const body = { state: JSON.parse(JSON.stringify(S.state)), route: S.state.id || "", comment: S.comment || "" };
    if (LR) {
      const li = liExport(S.state.line_items);
      delete body.state.line_items;
      if (li) { body.state.line_items = li; body.line_items = li; }
    }
    const fp = S.propOff ? false : S.propBack ? true : undefined;
    if (fp !== undefined) body.from_proposal = fp;
    S.inflight++; S.saveSeq++;
    let v;
    try { v = await api(`businesses/${S.bid}/instrument/draft`, { method: "PUT", body }); }
    catch (e) {
      S.dirty = true;
      const errs = e && e.status === 422 && e.body && e.body.detail && e.body.detail.errors;
      const lost = !e || !e.status || e.status >= 500 || e.status === 408 || e.status === 429;
      if (errs) S.failed = errs;
      else if (!lost) S.failed = [String((e && e.message) || e)];
      else {
        if (!S.retries) failed(e);
        S.retries = (S.retries || 0) + 1;
        clearTimeout(S.timer);
        S.timer = setTimeout(() => save.flush(S), Math.min(60000, RETRY_MS * 2 ** S.retries));
      }
      return;
    } finally {
      S.inflight--;
      if (S.x) S.x.paintHC();
    }
    S.failed = null;
    S.retries = 0;
    if (fp === false && S.propOff) S.propOff = false;
    if (fp === true && S.propBack) S.propBack = false;
    S.v = v;
    S.savedNote = !S.dirty && S.inflight === 0;
    if (S.x) S.x.update();
  },
};

function redrawTab(S) {
  const V = S.V;
  if (V && !V.left && !V.gone && V.tab === "instrument" && V.redraw) return V.redraw();
  return null;
}
function statusPart(S, hasRoute) {
  const w = WU, v = S.v || {}, d = v.draft;
  const local = S.dirty || S.inflight > 0;
  const bad = S.failed;
  const errs = bad ? [...bad, ...((d && d.errors) || []).filter(e => !bad.includes(e))] : (d && !local && d.route ? d.errors || [] : []);
  const a = d && d.assessment;
  const doing = S.doing;
  const fresh = !!a && !a.stale && !local;
  const canAssess = !doing && !bad && (local || !d ? hasRoute : !!d.can_assess);
  const canCommit = !doing && !bad && !local && !!(d && d.can_commit);
  const hasDraft = !!d || local;
  const why = !canCommit && d && !local && !doing ? d.commit_why || "" : "";
  return [
    errs.length ? h("div", { class: "ins-hc-errors", "data-refused": bad ? "1" : null, role: "alert" }, h("ul", null, errs.map(e => h("li", null, e)))) : null,
    d && d.by_label ? h("p", { class: "ins-hc-by" }, d.by_label) : null,
    d && d.from_proposal && d.from_proposal.why && !S.propOff ? h("p", { class: "ins-hc-why" }, d.from_proposal.why) : null,
    doing === "assess" ? h("p", { class: "ins-hc-assessing", role: "status" }, w.assessing) : null,
    a ? assessmentBlock(a, local) : null,
    h("div", { class: "ins-hc-acts" },
      h("button", { type: "button", class: "gx-btn", "data-act": "assess", disabled: canAssess ? null : true, "data-hint": w.assess_tip,
        onclick: busy(() => assessDraft(S, fresh)) }, fresh ? w.assess_again : w.assess),
      h("button", { type: "button", class: "gx-btn gx-primary", "data-act": "commit", disabled: canCommit ? null : true,
        "data-hint": canCommit ? w.commit_tip : why || null, onclick: busy(() => commitDraft(S)) }, w.commit),
      h("button", { type: "button", class: "gx-link", "data-act": "discard", disabled: hasDraft && !doing ? null : true,
        onclick: busy(() => discardDraft(S)) }, w.discard),
      h("span", { class: "ins-hc-saved", "aria-live": "polite" }, S.savedNote ? w.saved : S.retries ? w.not_saved : "")),
    why ? h("p", { class: "ins-hc-whynot" }, why) : null,
    canCommit && d.plan_words ? h("p", { class: "ins-hc-plan" }, d.plan_words) : null,
  ];
}
function assessmentBlock(a, local) {
  const w = WU, old = a.stale || local;
  const list = (k, items) => ((items || []).length ? h("div", { class: `ins-al ins-al-${k}` }, h("h4", null, w[k]),
    h("ul", null, items.map(x => h("li", null, x)))) : null);
  return h("div", { class: `ins-assess t-${a.tone}` + (old ? " stale" : ""), "data-verdict": a.verdict, tabindex: "0" },
    h("div", { class: "ins-ahead" }, h("span", { class: "ins-alabel" }, w.verdict), h("span", { class: `ins-verdict t-${a.tone}` }, a.verdict_label),
      h("span", { class: "ins-aat" }, a.at_label)),
    old ? h("p", { class: "ins-stale" }, w.assessment_stale) : null,
    a.headline ? h("p", { class: "ins-headline" }, a.headline) : null,
    a.meaning ? h("div", { class: "md ins-meaning", html: md(a.meaning) }) : null,
    list("fits", a.fits), list("risks", a.risks), list("changes", a.changes), list("data_needed", a.data_needed),
    a.p34 ? h("p", { class: "ins-p34" }, h("b", null, w.p34, " "), a.p34) : null);
}
async function assessDraft(S, again) {
  if (S.doing) return;
  S.doing = "assess";
  if (S.x) S.x.paintHC();
  let asked = false;
  try {
    if (!(S.v && S.v.draft)) S.dirty = true;
    await save.flush(S);
    if (S.failed) { toast(S.failed.join("\n"), "error", 9000); return; }
    if (S.dirty) { if (S.retries) toast(WU.not_saved, "error", 9000); return; }
    const d = S.v && S.v.draft;
    if (!d || !d.can_assess) { if (d && d.commit_why) toast(d.commit_why, "error", 9000); return; }
    asked = true;
    await api(`businesses/${S.bid}/instrument/assess`, { body: again ? { again: true } : {} });
  } finally {
    S.doing = null;
    if (asked) await redrawTab(S);
    if (S.x) S.x.paintHC();
  }
}
async function commitDraft(S) {
  const w = WU, nav = PAGE.nav;
  const gone = () => stale(nav) || !(S.x && S.x.el.isConnected);
  await save.flush(S);
  if (gone()) return;
  if (S.failed) { toast(S.failed.join("\n"), "error", 9000); if (S.x) S.x.paintHC(); return; }
  if (S.dirty) { if (S.retries) toast(WU.not_saved, "error", 9000); if (S.x) S.x.paintHC(); return; }
  const v = await api(`businesses/${S.bid}/instrument`);
  if (gone()) return;
  const d = v.draft;
  if (!d) return;
  if (!d.can_commit) { toast(d.commit_why || w.commit, "error"); await redrawTab(S); return; }
  const name = `${d.title} (${d.shortname})`;
  const coOnly = ["competition", "bounds", "blocks"].includes(d.plan);
  const title = d.plan === "competition" ? cw("commit_title") : d.plan === "bounds" ? bw("commit_title")
    : d.plan === "blocks" ? bw("commit_both_title") : fill(w.commit_confirm_title, { name });
  const ok = await confirmAction({ title, text: coOnly ? d.plan_words : fill(w.commit_confirm, { name, route: d.route, how: d.plan_words }),
    okText: w.commit, okTip: w.commit_tip, steer: false });
  if (!ok || gone()) return;
  let override = false;
  if (d.needs_override) {
    const again = await confirmAction({ title, text: w.override_confirm, okText: w.commit_anyway, danger: true, steer: false });
    if (!again || gone()) return;
    override = true;
  }
  let r = null;
  try {
    r = await api(`businesses/${S.bid}/instrument/commit`, { body: override ? { override: true } : {} });
  } catch (e) {
    if (e && e.status === 409 && e.detail && typeof e.detail === "object") { toast(e.detail.detail || e.detail.code, "error", 9000); await redrawTab(S); return; }
    throw e;
  }
  const said = (r && r.said) || w.committed;
  toast(said, "success", said === w.committed ? 5000 : 8000);
  await redrawTab(S);
}
async function discardDraft(S) {
  const w = WU;
  const ok = await confirmAction({ title: w.discard, text: w.discard_confirm, okText: w.discard, danger: true, steer: false });
  if (!ok) return;
  clearTimeout(S.timer); S.dirty = false; S.failed = null; S.retries = 0;
  await S.chain;
  clearTimeout(S.timer); S.dirty = false; S.failed = null; S.retries = 0;
  S.propOff = false; S.propBack = false;
  await api(`businesses/${S.bid}/instrument/draft`, { method: "DELETE" });
  toast(w.discarded, "success");
  await redrawTab(S);
}
async function openProposal(S) {
  const w = WU, nav = PAGE.nav;
  if ((S.v && S.v.draft) || S.dirty) {
    const ok = await confirmAction({ title: w.proposal_open, text: w.proposal_replace, okText: w.proposal_open, danger: true, steer: false });
    if (!ok || stale(nav)) return;
  }
  clearTimeout(S.timer); S.dirty = false; S.failed = null; S.retries = 0;
  await S.chain;
  clearTimeout(S.timer); S.dirty = false; S.failed = null; S.retries = 0;
  S.propOff = false; S.propBack = false;
  await api(`businesses/${S.bid}/instrument/proposal/open`, { body: {} });
  await redrawTab(S);
  requestAnimationFrame(() => { if (S.x && S.x.el.isConnected) S.x.el.scrollIntoView({ block: "start", behavior: "auto" }); });
}
async function dismissProposal(S) {
  await api(`businesses/${S.bid}/instrument/proposal`, { method: "DELETE" });
  await redrawTab(S);
}
async function applyProposal(S, v) {
  const w = WU, nav = PAGE.nav, p = v.proposal, a = p.apply || {};
  const gone = () => stale(nav) || !(S.x && S.x.el.isConnected);
  const name = `${p.title} (${p.shortname})`;
  const text = [fill(w.proposal_apply_lead, { name, route: p.route }), (a.changes || []).map(x => `- ${x}`).join("\n"),
    a.plan_words, a.note, a.draft ? w.proposal_apply_draft : "", a.verdict].filter(Boolean).join("\n\n");
  const ok = await confirmAction({ title: fill(w.proposal_apply_title, { name }), text,
    okText: a.needs_override ? w.proposal_apply_anyway : w.proposal_apply, okTip: w.proposal_apply_tip,
    danger: !!a.needs_override, steer: false });
  if (!ok || gone()) return;
  let r = null;
  try {
    r = await api(`businesses/${S.bid}/instrument/proposal/apply`, { body: { at: p.at, ...(a.needs_override ? { override: true } : {}) } });
  } catch (e) {
    if (e && [403, 409].includes(e.status) && e.detail && typeof e.detail === "object") {
      toast(e.detail.detail || e.detail.code, "error", 9000); await redrawTab(S); return;
    }
    throw e;
  }
  toast((r && r.said) || w.proposal_applied, "success", 8000);
  await redrawTab(S);
}
async function assessCurrent(S) {
  await api(`businesses/${S.bid}/instrument/assess`, { body: { current: true } });
  await redrawTab(S);
}
async function openCurrent(S) {
  const cur = S.v && S.v.current;
  if (!cur || !S.x) return;
  if (!S.x.sameAsCurrent()) {
    const w = S.v.words;
    if (S.v.draft && w.open_replaces) {
      const ok = await confirmAction({ title: w.open_current, text: w.open_replaces, okText: w.open_current, danger: true, steer: false });
      if (!ok) return;
    }
    S.x.load(cur.state, cur.comment);
  }
  S.x.el.scrollIntoView({ block: "start", behavior: "auto" });
}

function unmount(S) {
  const x = S && S.x;
  if (!x) return;
  x.hideTip(); HIDERS.delete(x.hideTip);
  if (x.unfit) { x.unfit(); x.unfit = null; }
  S.x = null;
}
function session(bid, v, nav, seq0) {
  let S = SESS.get(bid);
  const sv = serverState(v);
  if (S && S.nav !== nav && S.failed) { S.failed = null; S.dirty = false; clearTimeout(S.timer); S.propOff = false; S.propBack = false; }
  const fresh = exResync(validated(sv.state), v);
  if (!S) {
    S = { bid, state: fresh, comment: sv.comment, undo: [], dirty: false, inflight: 0, saveSeq: 0,
      chain: Promise.resolve(), failed: null, retries: 0, timer: 0, doing: null, x: null, nav: -1, v, renders: 0,
      savedNote: false };
    SESS.set(bid, S);
    for (const k of [...SESS.keys()]) if (SESS.size > KEEP && k !== bid) { unmount(SESS.get(k)); SESS.delete(k); }
  } else if (!S.dirty && !S.inflight && S.saveSeq === seq0
      && (canon(fresh) !== canon(S.state) || (sv.comment || "").trim() !== (S.comment || "").trim())) {
    S.state = fresh;
    S.comment = sv.comment;
    S.synced = true;
    S.propOff = false; S.propBack = false;
  }
  S.v = v;
  return S;
}

export async function renderInstrument(box, b, V) {
  const nav = PAGE.nav;
  stylesheet();
  const prev = SESS.get(b.id);
  const seq0 = prev ? prev.saveSeq : 0;
  const mine = prev ? ++prev.renders : 0;
  const [v] = await Promise.all([api(`businesses/${b.id}/instrument`), explorer()]);
  if (stale(nav)) return;
  const w = WU;
  const changeSlot = v.change ? h("div", { class: "ins-change", "aria-label": w.change_card }) : null;
  if (changeSlot) {
    try { await (await import("./changes.js")).renderChanges(changeSlot, b); }
    catch (e) { if (e && e.status === 404) throw e; changeSlot.replaceChildren(); }
    if (stale(nav)) return;
  }
  const S = session(b.id, v, nav, seq0);
  S.V = V;
  if (prev && prev === S && mine !== S.renders) return;
  let restore = null;
  if (!S.x || S.nav !== nav) {
    unmount(S);
    S.x = mountExplorer(S);
    S.nav = nav;
    S.synced = false;
  } else {
    restore = S.x.remember();
    if (S.synced) { S.synced = false; S.x.reload(); } else S.x.update();
  }
  box.replaceChildren(h("div", { class: "ins-tab ins-x", "data-bid": b.id, "data-state": v.state },
    h("div", { class: "ins-head" }, h("h2", null, w.title), h("p", { class: "small dim" }, w.lead)),
    changeSlot, currentPanel(S, b, v), v.proposal ? proposalPanel(S, v) : null, S.x.el,
    (v.history || []).length ? historyPanel(v) : null));
  const x = S.x;
  let n = 0;
  const attached = () => {
    if (S.x !== x) return;
    if (!x.el.isConnected) { if (++n < 120) requestAnimationFrame(attached); return; }
    if (restore) restore();
    if (!x.unfit) x.unfit = fitAside(x.el);
    x.reveal(!restore);
    const ps = (V && V.params) || new URLSearchParams();
    const show = ps.get("show");
    if ((show === "exit" || show === "competition") && S.shownExitNav !== nav) {
      const ed = x.el.querySelector(`.gx-section[data-group="${show}"]`);
      if (ed) {
        S.shownExitNav = nav;
        ed.scrollIntoView({ block: "start" });
        const hd = ed.querySelector("h2[tabindex]");
        if (hd) hd.focus({ preventScroll: true });
      }
    }
  };
  requestAnimationFrame(attached);
}

const nameOf = k => names[k] || human(k);
function termsLine(params) {
  return Object.entries(params || {}).map(([k, x]) => `${nameOf(k)} = ${x}`).join(" · ");
}
function obsLine(obs) {
  return Object.entries(obs || {}).map(([k, x]) => `${nameOf(k)} = ${display(k, x)}`).join(" · ");
}
function exitLines(ev, draftWords) {
  const prof = exProfile(ev.profile), s = ev.settings || {}, picks = [];
  if (prof) for (const k of ["update", "execution"]) {
    if ((prof[k] || []).length > 1) picks.push([exName(k), (exOption(k, ev[k]) || {}).label || String(ev[k] || "")]);
  }
  for (const k of ["terminal", "residual"]) if (s[k] != null) picks.push([exName(k), exValue(exField(k), s[k])]);
  const miss = exMissing({ missing_bindings: ev.missing_bindings || [] });
  const chooseWords = draftWords === "proposal_draft" ? XU.proposal_choose : XU.card_choose;
  const robotUnset = chooseWords ? miss.robot : [...miss.member, ...miss.robot];
  const items = (ev.items || []).filter(x => x && typeof x === "object");
  const robot = items.filter(x => exOwner(x.key) === "agent");
  const data = draftWords === "proposal_draft" ? [] : items.filter(x => exOwner(x.key) === "data" || exOwner(x.key) === "app");
  return h("div", { class: "ins-exlines", "data-status": ev.binding_status || "" },
    prof ? h("div", { class: "ins-exhd" }, prof.label || ev.profile) : null,
    picks.length ? h("ul", { class: "ins-exchoices" }, picks.map(([k, v]) => h("li", null, h("b", null, k, ": "), v))) : null,
    miss.member.length && ev.binding_status === "draft" && chooseWords ? h("div", { class: "muted ins-exdraft", "data-part": "member" }, fill(chooseWords, { names: miss.member.map(exName).join(", ") })) : null,
    robotUnset.length && ev.binding_status === "draft" ? h("div", { class: "muted ins-exdraft", "data-part": "robot" }, fill(XU[draftWords], { names: robotUnset.map(exName).join(", ") })) : null,
    robot.length ? h("details", { class: "ins-exdet" }, h("summary", null, XU.card_details),
      h("ul", { class: "ins-exul" }, robot.map(x => h("li", null, policyItem(x))))) : null,
    data.length && XU.card_data ? h("details", { class: "ins-exdet", "data-part": "data" }, h("summary", null, XU.card_data),
      h("ul", { class: "ins-exul" }, data.map(x => h("li", null, policyItem(x))))) : null,
    (ev.validation_errors || []).map(t => h("div", { class: "ins-exbad" }, t)));
}
function linesCard(lv) {
  const W = lwords(), badge = liBadge(lv, W);
  const chip = h("span", { class: "ins-litag", "data-tag": badge.tone, tip: badge.tip || null }, badge.text);
  if (!lv.recorded) return h("div", { class: "ins-licard", "data-status": "" }, chip, " ", h("span", { class: "muted" }, W.card_none));
  return h("div", { class: "ins-licard", "data-status": lv.status || "" }, chip,
    lv.summary && lv.status === "complete" ? h("span", { class: "ins-lisum" }, fill(W.rule_line, { summary: lv.summary })) : null,
    (lv.items || []).length ? h("details", { class: "ins-lidet" }, h("summary", null, W.card_details),
      h("ul", { class: "ins-exul" }, lv.items.map(x => h("li", null, h("b", null, x.label, ": "), h("span", { class: "ins-liv" }, x.value))))) : null,
    (lv.errors || []).map(t => h("div", { class: "ins-exbad" }, t)));
}
function coCard(cv) {
  return h("span", { class: "ins-cocard" }, h("b", null, cv.mode_label || cv.mode), cv.note ? h("span", { class: "muted" }, " — ", cv.note) : null);
}
function obCard(bv) {
  return h("span", { class: "ins-obcard" }, h("b", null, bv.words), bv.note ? h("span", { class: "muted" }, " — ", bv.note) : null);
}
function currentPanel(S, b, v) {
  const w = WU, cur = v.current;
  if (!cur) return h("section", { class: "card ins-cur ins-none", "data-state": "none" },
    h("div", { class: "ins-kicker" }, w.current), h("h3", null, w.none), h("p", { class: "small dim" }, v.none_line),
    v.cycle && v.cycle.seconds ? h("p", { class: "small muted ins-cycline" }, v.cycle.line) : null);
  const row = engine.resolve(cur.route);
  const bi = baseInfo[cur.base] || {};
  const gray = cur.support === "unsupported";
  const dl = [];
  const item = (k, ...x) => dl.push(h("dt", null, k), h("dd", null, ...x));
  if (Object.keys(cur.params || {}).length) item(w.terms, termsLine(cur.params));
  if ((cur.unbound || []).length) item("", h("span", { class: "muted" }, fill(w.unbound, { names: cur.unbound.map(nameOf).join(", ") })));
  const p34 = [...P34_DECIDES].filter(k => ((familyMap.get(cur.family) || {}).parameter_names || []).includes(k));
  if (p34.length) item("", h("span", { class: "muted ins-p34line" }, `${p34.map(nameOf).join(", ")} — ${EW.q_p34}`));
  if (Object.keys(cur.observations || {}).length) item(w.observations, obsLine(cur.observations));
  if (cur.exit_policy) item(w.exit_card, exitLines(cur.exit_policy, "card_draft"));
  if (CR && v.competition) item(cw("card"), coCard(v.competition));
  if (OB && v.bounds) item(bw("card"), obCard(v.bounds));
  if (LR && cur.line_items) item(lw("card"), linesCard(cur.line_items));
  if (cur.paragraph) item(w.paragraph, h("span", { class: "ins-para" }, cur.paragraph));
  if (cur.comment) item(w.comment, h("span", { class: "ins-comment" }, cur.comment));
  return h("section", { class: `card ins-cur ins-base-${bi.slug}` + (gray ? " gray" : ""), "data-state": v.state, "data-route": cur.route },
    h("div", { class: "ins-curtop" },
      h("span", { class: "ins-bicon", tip: bi.title || null, html: icon(bi.icon) }),
      h("div", { class: "grow" },
        h("div", { class: "ins-kicker" }, w.current),
        h("h3", { class: "ins-name" }, cur.title),
        h("div", { class: "ins-ids" }, h("code", { class: "ins-short", tip: w.shortname }, cur.shortname)),
        h("div", { class: "ins-ids" }, h("span", { class: "ins-routel" }, w.route), h("code", { class: "ins-route" }, cur.route)),
        h("div", { class: "ins-chips" }, levelBadge(cur.support, cur.support_note), cur.not_allowed ? h("span", { class: "ins-lvl ins-lvl-not_allowed", tip: cur.not_allowed }, levelWord("not_allowed")) : null),
        h("div", { class: "tiny muted ins-by" }, cur.by_label, " · ", fill(w.version, { n: cur.version }))),
      h("button", { class: "btn sm ins-opencur", type: "button", onclick: () => openCurrent(S) }, w.open_current)),
    cur.violation_line ? h("a", { class: "ins-viol" + (v.state === "violation" ? "" : " kept"), href: `#/b/${b.id}/tasks` }, cur.violation_line) : null,
    ...(cur.notices || []).map((t) => h("a", { class: "ins-notice", href: `#/b/${b.id}/tasks` }, t)),
    cur.pending_line ? h("p", { class: "small ins-pending" }, cur.pending_line) : null,
    v.change && !cur.pending_line ? h("p", { class: "small ins-rebuild" }, fill(w.rebuilding, { seq: v.change.seq, status: v.change.status }),
      v.change.wait ? h("span", { class: "tiny muted" }, " ", v.change.wait) : null) : null,
    cur.fit_hold ? h("p", { class: "small ins-hold" }, cur.fit_hold) : null,
    row ? flowStrip(row, (cur.params || {}).H_days) : null,
    dl.length ? h("dl", { class: "ins-cfg" }, dl) : null,
    h("div", { class: "ins-cycline" }, h("div", { class: "ins-kicker" }, w.cycle),
      v.cycle && v.cycle.line ? h("p", { class: "small ins-cycval" }, v.cycle.line) : null,
      v.cycle && v.cycle.write_off ? h("p", { class: "small muted ins-wo" }, v.cycle.write_off) : null),
    h("div", { class: "ins-curassess", "data-assessed": cur.assessment ? "1" : "0" },
      h("div", { class: "ins-kicker" }, cur.assessment_title || ""),
      cur.assessment ? assessmentBlock(cur.assessment, false)
        : h("button", { class: "btn sm", type: "button", "data-act": "assess-current", tip: w.assess_tip,
          onclick: busy(() => assessCurrent(S)) }, w.assess)));
}
function proposalPanel(S, v) {
  const w = WU, p = v.proposal, a = p.apply || {};
  const row = engine.resolve(p.route);
  const bi = baseInfo[p.base] || {};
  return h("section", { class: `card ins-prop ins-base-${bi.slug}` + (p.support === "unsupported" ? " gray" : ""), "data-route": p.route },
    h("h3", null, w.proposal),
    h("div", { class: "ins-curtop" }, h("span", { class: "ins-bicon", tip: bi.title || null, html: icon(bi.icon) }),
      h("div", { class: "grow" }, h("b", { class: "ins-name" }, p.title),
        h("div", { class: "ins-ids" }, h("code", { class: "ins-short", tip: w.shortname }, p.shortname)),
        h("div", { class: "ins-ids" }, h("span", { class: "ins-routel" }, w.route), h("code", { class: "ins-route" }, p.route)),
        h("div", { class: "ins-chips" }, levelBadge(p.support, p.support_note)),
        p.at_label ? h("div", { class: "tiny muted" }, p.at_label) : null)),
    p.why ? h("p", { class: "small ins-why" }, p.why) : null,
    row ? flowStrip(row, (p.params || {}).H_days) : null,
    Object.keys(p.params || {}).length ? h("p", { class: "small dim" }, h("b", null, w.terms, " "), termsLine(p.params)) : null,
    p.exit_policy ? h("div", { class: "small dim" }, h("b", null, w.exit_card, " "), exitLines(p.exit_policy, "proposal_draft")) : null,
    LR && p.line_items && p.line_items.recorded ? h("div", { class: "small dim" }, h("b", null, lw("card"), " "), linesCard(p.line_items)) : null,
    a.held ? h("p", { class: "ins-pending", role: "status" }, a.held) : null,
    h("div", { class: "row ins-acts" },
      a.held || !p.apply ? null : h("button", { class: "btn sm primary", type: "button", "data-act": "apply", disabled: a.can ? null : true,
        tip: a.can ? w.proposal_apply_tip : a.why || null, onclick: busy(() => applyProposal(S, v)) }, w.proposal_apply),
      h("button", { class: "btn sm", type: "button", "data-act": "open", tip: w.proposal_open_tip, onclick: busy(() => openProposal(S)) }, w.proposal_open),
      h("button", { class: "btn sm ghost", type: "button", "data-act": "dismiss", tip: w.proposal_dismiss_tip, onclick: busy(() => dismissProposal(S)) }, w.proposal_dismiss)),
    !a.held && !a.can && a.why ? h("p", { class: "ins-hc-whynot" }, a.why) : null);
}
function historyPanel(v) {
  const w = WU;
  return h("details", { class: "card ins-hist" }, h("summary", null, `${w.history} (${v.history.length})`),
    h("ul", null, v.history.map(r => h("li", { "data-route": r.route },
      h("span", { class: "tiny muted" }, fill(w.version, { n: r.version })), " ", h("b", null, r.title), " ",
      LEVELS.includes(r.support) ? levelBadge(r.support) : null,
      h("span", { class: "tiny muted" }, " · ", r.by, " · ", r.at_label, r.h ? ` · ${r.h}` : "")))));
}
