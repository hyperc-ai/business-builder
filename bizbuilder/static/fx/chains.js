
export const isNum = v => typeof v === "number" && isFinite(v);

export const DEPTH = { press: 0, task: 1, flag: 1, toast: 1, modal: 1, tab: 2, tile: 2, card: 2, sb: 3, nav: 4, meter: 4, datatot: 4, bell: 5 };

export const LOOKS = {
  "task.done":       { look: "complete", color: "green", sound: "bell", note: 4 },
  "question.solved": { look: "burst", color: "green", sound: "hop" },
  "question.new":    { look: "ring", color: "gold", sound: "ask" },
  "portfolio.ready": { look: "ring", color: "green", sound: "none" },
  "all.clear":       { look: "firework", color: "green", sound: "firework", celebrate: true },
  "money.up":        { look: "coins", color: "gold", sound: "coins" },
  "money.down":      { look: "fizz", color: "red", sound: "down" },
  "robot.on":        { look: "ring", color: "violet", sound: "wake" },
  "robot.off":       { look: "glints", color: "violet", sound: "rest" },
  "data.on":         { look: "sweep", color: "cyan", sound: "data" },
  "data.off":        { look: "fizz", color: "blue", sound: "off" },
  "data.grew":       { look: "sweep", color: "cyan", sound: "data" },
  "fit.live":        { look: "ring", color: "blue", sound: "fit" },
  "fit.done":        { look: "firework", color: "blue", sound: "fitdone", celebrate: true },
  "fit.end":         { look: "glints", color: "blue", sound: "hop" },
  "fit.failed":      { look: "alarm", color: "red", sound: "fail" },
  "stage.up":        { look: "firework", color: "gold", sound: "fanfare", celebrate: true },
  "flag.on":         { look: "burst", color: "gold", sound: "on" },
  "flag.off":        { look: "fizz", color: "blue", sound: "off" },
  "count.up":        { look: "burst", color: "gold", sound: "hop" },
  "count.down":      { look: "burst", color: "green", sound: "hop" },
  "value.up":        { look: "glints", color: "gold", sound: "hop" },
  "value.down":      { look: "glints", color: "blue", sound: "hop" },
  "toast.success":   { look: "glints", color: "green", sound: "chime" },
  "toast.error":     { look: "alarm", color: "red", sound: "fail" },
  "toast.info":      { look: "glints", color: "blue", sound: "tick" },
};

export function parseMoney(text) {
  if (text === null || text === undefined) return null;
  let s = String(text).replace(/[−‒–—]/g, "-").replace(/,/g, "");
  const neg = /\(\s*[$\d.]/.test(s) && /\)/.test(s);
  const m = s.match(/([+-]?)\s*\$?\s*(\d+(?:\.\d+)?)\s*([kKmMbB])?/);
  if (!m) return null;
  let v = parseFloat(m[2]);
  const mult = { k: 1e3, m: 1e6, b: 1e9 }[(m[3] || "").toLowerCase()] || 1;
  v *= mult;
  if (m[1] === "-" || neg) v = -v;
  return isFinite(v) ? v : null;
}
export const parseCompact = text => { const v = parseMoney(text); return v === null ? null : Math.abs(v); };
export function parseCount(text) {
  const m = String(text || "").match(/\d+/);
  return m ? parseInt(m[0], 10) : 0;
}

export function hash(s) {
  let h = 2166136261;
  for (const c of String(s)) { h ^= c.codePointAt(0); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
export const stepFor = id => hash(id) % 8;
export const panFor = id => ((hash("p" + id) % 1000) / 1000 - 0.5) * 1.2;
export const voiceFor = run => hash(run || "") % 5;

const RUNNERS = /^(run now|run it now|fit now|fit again|retry|resume|start|continue|rework|try again)\b/;
const MONEY = /^(place|execute|buy|confirm the order|pay|prepare the cart|i placed|placed)\b/;
const PLACED = /^(i placed|placed)\b/;
export function classify(d) {
  if (!d || d.fx) return null;
  if (d.disabled) return null;
  const cls = " " + (d.cls || "") + " ", text = (d.text || "").toLowerCase().trim();
  const has = c => cls.includes(" " + c + " ");
  if (d.tag === "input" && d.type === "checkbox") {
    if (d.flag) return { kind: `flag.${d.flag}.${d.checked ? "on" : "off"}`, tone: d.checked ? "on" : "off", size: 1 };
    return { kind: d.checked ? "switch.on" : "switch.off", tone: d.checked ? "on" : "off", size: d.role === "switch" || d.inSwitch ? 0.8 : 0.6 };
  }
  if (d.tag === "input" || d.tag === "textarea" || d.tag === "select" || d.tag === "option") return null;
  if (d.task) {
    if (has("cbx")) return { kind: has("on") ? "uncheck" : "check", tone: has("on") ? "off" : "on", size: 1, tid: d.task.tid };
    if (d.task.list === "question" && d.tag === "button" && !d.task.done) {
      if (text === "dismiss") return { kind: "dismiss", tone: "ghost", size: 0.7, tid: d.task.tid };
      if (!has("taskaction") && d.inBody) return { kind: "answer", tone: "primary", size: 1.2, tid: d.task.tid, option: text };
    }
  }
  if (d.inModal && d.inFoot && d.tag === "button") {
    if (has("danger")) return { kind: "danger", tone: "danger", size: 1 };
    if (has("primary")) return { kind: MONEY.test(text) ? "money" : "confirm", tone: "primary", size: 1.1, placed: PLACED.test(text) };
    return { kind: "cancel", tone: "ghost", size: 0.4 };
  }
  if (has("wf-tab") || d.nav || has("sbitem") || has("bizcard") || has("wf-vrow")) return { kind: "nav", tone: "nav", size: 0.5 };
  if (has("sbbuild")) return { kind: "build", tone: "primary", size: 1.1 };
  if (d.tag === "summary") return { kind: "fold", tone: "ghost", size: 0.35 };
  if (d.tag !== "button" && !(d.tag === "a" && has("btn")) && d.role !== "button" && d.role !== "tab" && d.role !== "menuitem") {
    return d.tag === "a" ? { kind: "link", tone: "nav", size: 0.35 } : null;
  }
  if (has("danger")) return { kind: "danger", tone: "danger", size: 1 };
  if (MONEY.test(text)) return { kind: "money", tone: "primary", size: 1.2, placed: PLACED.test(text) };
  if (RUNNERS.test(text)) return { kind: "run", tone: "primary", size: 1.1 };
  if (has("primary")) return { kind: "primary", tone: "primary", size: 1 };
  if (has("ghost") || has("iconbtn") || has("x")) return { kind: "button", tone: "ghost", size: 0.45 };
  return { kind: "button", tone: "ghost", size: 0.6 };
}

export function predict(kind) {
  switch (kind) {
    case "answer": case "dismiss": case "check":
      return [{ scope: "tab", tab: "tasks" }, { scope: "sb" }, { scope: "nav" }];
    case "uncheck": return [{ scope: "tab", tab: "tasks" }];
    case "flag.data.on": case "flag.data.off": case "flag.run.on": case "flag.run.off":
      return [{ scope: "flag" }, { scope: "sb" }];
    case "run": return [{ scope: "sb" }, { scope: "meter" }];
    default: return [];
  }
}

const LIVE_FIT = new Set(["running", "grounding", "queued", "processing"]);
function fitKind(a, b) {
  if (a === b) return null;
  if (LIVE_FIT.has(b) && !LIVE_FIT.has(a)) return "fit.live";
  if (LIVE_FIT.has(a)) return b === "done" ? "fit.done" : b === "failed" ? "fit.failed" : LIVE_FIT.has(b) ? null : "fit.end";
  return null;
}
const MONEY_TILES = /^(earned|net|revenue|run_rate|yield|realized|unrealized|pnl|profit|total_pnl|realized_pnl|predicted)/;

export function diff(prev, next, { placed = false } = {}) {
  const out = [];
  if (!prev || !next) return out;
  const push = (kind, scope, o = {}) => out.push({ kind, scope, depth: DEPTH[scope] ?? 3, ...o });
  for (const [id, b] of Object.entries(next.sb || {})) {
    const a = (prev.sb || {})[id];
    if (!a) continue;
    if (b.qn > a.qn) push("question.new", "sb", { bid: id, mag: b.qn - a.qn });
    else if (b.qn < a.qn) push("question.solved", "sb", { bid: id, mag: a.qn - b.qn });
    const fresh = (b.pf || []).filter(x => !(a.pf || []).includes(x));
    if (fresh.length) push("portfolio.ready", "sb", { bid: id, mag: fresh.length });
    if (isNum(a.pnl) && isNum(b.pnl) && Math.abs(b.pnl - a.pnl) >= 0.005) push(b.pnl > a.pnl ? "money.up" : "money.down", "sb", { bid: id, mag: Math.abs(b.pnl - a.pnl), base: Math.abs(a.pnl) });
    if (b.work !== a.work) push(b.work ? "robot.on" : "robot.off", "sb", { bid: id });
    if (b.data !== a.data && !b.work && !a.work) push(b.data ? "data.on" : "data.off", "sb", { bid: id });
    const fk = fitKind(a.fit || "", b.fit || "");
    if (fk) push(fk, "sb", { bid: id });
    if (isNum(a.stage) && isNum(b.stage) && b.stage > a.stage) push("stage.up", "sb", { bid: id, mag: b.stage - a.stage });
    if (isNum(a.rows) && isNum(b.rows) && b.rows > a.rows) push("data.grew", "sb", { bid: id, mag: b.rows - a.rows });
  }
  const pp = (prev.nav || {}).pf || [], np = (next.nav || {}).pf || [];
  const pfNew = np.filter(x => !pp.includes(x)), pfPlaced = placed ? pp.filter(x => !np.includes(x)) : [];
  if (Array.isArray((prev.nav || {}).pf) && pfNew.length) push("portfolio.ready", "nav", { mag: pfNew.length });
  if (isNum((prev.nav || {}).tasks) && isNum((next.nav || {}).tasks) && (prev.nav.tasks !== next.nav.tasks || pfPlaced.length)) {
    const d = next.nav.tasks - prev.nav.tasks;
    if (d > 0) push("question.new", "nav", { mag: d });
    else push(next.nav.tasks === 0 && !np.length ? "all.clear" : "question.solved", "nav", { mag: Math.abs(d) || pfPlaced.length });
  }
  for (const [k, v] of Object.entries(next.tabs || {})) {
    const u = (prev.tabs || {})[k];
    if (!isNum(u) || u === v) continue;
    const tab = k.split("/").pop();
    const q = tab === "tasks" || tab === "checklist";
    push(v > u ? (q ? "question.new" : "count.up") : (q ? "question.solved" : "count.down"), "tab", { key: k, tab, bid: k.split("/")[2] || null, mag: Math.abs(v - u) });
  }
  for (const [k, c] of Object.entries(next.cards || {})) {
    const a = (prev.cards || {})[k];
    if (!a) continue;
    if (isNum(a.pnl) && isNum(c.pnl) && Math.abs(c.pnl - a.pnl) >= 0.005) push(c.pnl > a.pnl ? "money.up" : "money.down", "card", { bid: k, cell: "P&L", mag: Math.abs(c.pnl - a.pnl), base: Math.abs(a.pnl) });
    const fk = fitKind(a.fit || "", c.fit || "");
    if (fk) push(fk, "card", { bid: k, cell: "Last fit" });
    if (isNum(a.rows) && isNum(c.rows) && c.rows > a.rows) push("data.grew", "card", { bid: k, cell: "Data", mag: c.rows - a.rows });
  }
  for (const [k, t] of Object.entries(next.tiles || {})) {
    const a = (prev.tiles || {})[k];
    if (!a || !isNum(a.v) || !isNum(t.v) || Math.abs(t.v - a.v) < 0.005) continue;
    const money = MONEY_TILES.test(t.name || "");
    push(t.v > a.v ? (money ? "money.up" : "value.up") : (money ? "money.down" : "value.down"), "tile", { key: k, mag: Math.abs(t.v - a.v), base: Math.abs(a.v) });
  }
  for (const [tid, t] of Object.entries(next.tasks || {})) {
    const a = (prev.tasks || {})[tid];
    if (a && !a.done && t.done) push("task.done", "task", { key: tid, list: t.list });
  }
  for (const [k, on] of Object.entries(next.flags || {})) {
    const a = (prev.flags || {})[k];
    if (a !== undefined && a !== on) push(on ? "flag.on" : "flag.off", "flag", { key: k, bid: k.split("/")[0] });
  }
  if (isNum(prev.datatot) && isNum(next.datatot) && next.datatot > prev.datatot) push("data.grew", "datatot", { mag: next.datatot - prev.datatot });
  if (prev.robots !== undefined && next.robots !== prev.robots) push(next.robots ? "robot.on" : "robot.off", "meter");
  return out;
}

export function levels(effects) {
  const by = new Map();
  for (const e of effects) {
    const d = e.depth ?? DEPTH[e.scope] ?? 3;
    if (!by.has(d)) by.set(d, []);
    by.get(d).push(e);
  }
  return [...by.keys()].sort((a, b) => a - b).map(k => by.get(k));
}

export const belongs = (chainBid, e) => !e.bid || !chainBid || e.bid === chainBid;

export function moneyWeight(mag, base) {
  const coins = Math.max(3, Math.min(18, Math.round(Math.log10(1 + Math.abs(mag || 0)) * 5)));
  const big = Math.abs(mag || 0) >= 250 || (base > 0 && Math.abs(mag) / base >= 0.25 && Math.abs(mag) >= 20);
  return { coins, big };
}

const THINK = new Set(["reasoning", "message", "command", "output", "file_change", "tool", "plan"]);
export function cue(ev, scripts = null) {
  if (!ev || typeof ev !== "object") return null;
  const k = ev.kind, t = String(ev.text || ""), bid = ev.business_id || null, run = ev.run_id || null;
  const d = ev.data && typeof ev.data === "object" ? ev.data : {};
  if (k === "state") {
    if (t === "fits" && d.fit) return { cue: "fit.beat", bid, fit: String(d.fit) };
    return { cue: "state", topic: t, bid };
  }
  const sm = k === "command" && t.match(/^\[(collector|monitor) ([^\]]*)\]/);
  if (sm) { if (scripts && run) scripts.set(run, sm[1]); return { cue: sm[1] === "collector" ? "collect.start" : "monitor.start", bid, run, name: sm[2] }; }
  if (k === "output" && (d.script !== undefined || (scripts && scripts.has(run)))) {
    const kind = (scripts && scripts.get(run)) || "collector";
    const ok = d.exit_code === 0;
    return { cue: kind === "monitor" ? (ok ? "monitor.ok" : "monitor.fail") : (ok ? "collect.ok" : "collect.fail"), bid, run, name: d.script || "", seconds: d.seconds };
  }
  if (k === "system" && run) {
    if (t.startsWith("▶")) return { cue: "robot.start", bid, run };
    if (t.startsWith("✔")) return { cue: "robot.done", bid, run };
    if (t.startsWith("✖")) return { cue: "robot.fail", bid, run };
    if (t.startsWith("■")) return { cue: "robot.stop", bid, run };
  }
  if (k === "system" && /^Data v\d+ (recorded|marked)/.test(t)) return { cue: "data.version", bid };
  if (k === "usage" && run) return { cue: "turn.done", bid, run };
  if (k === "error") return { cue: "error", bid, run };
  if (k === "user") return { cue: "steer", bid, run };
  if (run && THINK.has(k)) return { cue: "think", kind: k, bid, run };
  return null;
}

export function spread(events, span = 480) {
  const ts = events.map(e => (isNum(e.ts) ? e.ts : 0));
  const t0 = Math.min(...ts), t1 = Math.max(...ts);
  const k = t1 > t0 ? Math.min(1, span / ((t1 - t0) * 1000)) : 0;
  return ts.map(t => (t - t0) * 1000 * k);
}
