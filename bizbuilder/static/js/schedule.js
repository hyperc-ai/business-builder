import { h, svg, api, busy, guard, toast, confirmAction, sw, lifecycle, PAGE, stale, debounce, bus } from "./core.js";
import { openRun } from "./console.js";
import { sendButton } from "./answers.js";

const runOffOk = b => { const bd = b.flags && b.flags.badge; return bd && "calm" in bd ? !!bd.calm : !!(b.collecting && b.collecting.on); };

const WINDOWS = [[24, "24 h", "The next day around now"], [72, "3 days", "Three days around now"], [168, "7 days", "The week around now"]];
const LANES = { events: "Market events", planned: "Planned menus", chat: "Chat tasks", past: "Past menus", machine: "Other businesses" };
const HATCHED = ["queue", "place"];
const DAY_NAMES = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };

const ST = new Map();
const stateOf = bid => { if (!ST.has(bid)) ST.set(bid, { hours: 24, shift: 0, draft: null, preview: null, chat: null }); return ST.get(bid); };
const clone = o => JSON.parse(JSON.stringify(o ?? null));
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k !== null && k !== undefined && k !== false && k !== ""));
const phoneWidth = () => typeof matchMedia === "function" && matchMedia("(max-width: 760px)").matches;
const viewerZone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch { return "UTC"; } };

function syncUrl(bid, V) {
  const q = V && V.params ? V.params.toString() : "";
  const hash = `#/b/${bid}/schedule${q ? "?" + q : ""}`;
  if (location.hash !== hash) window.history.replaceState(null, "", hash);
}

const FMT = new Map();
function zoneParts(t, tz) {
  let f = FMT.get(tz);
  if (!f) {
    try { f = new Intl.DateTimeFormat("en-GB", { timeZone: tz, weekday: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }); }
    catch { f = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }); }
    FMT.set(tz, f);
  }
  const p = {};
  for (const x of f.formatToParts(new Date(t * 1000))) p[x.type] = x.value;
  return { wd: p.weekday, d: +p.day, h: +p.hour % 24, m: +p.minute };
}
const localTime = t => new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
const localSpan = (a, b) => b && b > a ? `${localTime(a)} – ${new Date(b * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : localTime(a);

function ticks(start, end, tz, W) {
  const pxh = W / ((end - start) / 3600);
  const step = [1, 2, 3, 6, 12].find(s => s * pxh >= 52) || 24;
  const out = [];
  for (let t = Math.ceil(start / 900) * 900; t <= end; t += 900) {
    const p = zoneParts(t, tz);
    if (p.m !== 0) continue;
    if (p.h === 0) out.push({ t, day: `${p.wd} ${p.d}` });
    else if (step < 24 && p.h % step === 0) out.push({ t, hour: `${String(p.h).padStart(2, "0")}:00` });
  }
  return out;
}

function pack(items, most) {
  const ends = [];
  return items.map(it => {
    let r = ends.findIndex(e => e <= it.start);
    if (r < 0) r = ends.length < most ? ends.length : ends.indexOf(Math.min(...ends));
    ends[r] = Math.max(ends[r] || 0, it.end);
    return r;
  });
}

let UID = 0;
export function timelineView(tl, { compact = false } = {}) {
  const wrap = h("div", { class: "cy-tl" + (compact ? " compact" : "") + (tl.preview ? " preview" : "") });
  const tip = h("div", { class: "cy-tip", role: "tooltip", hidden: true });
  let nowLine = null, nowText = null, X = null, drawnW = 0;
  let curKey = null;
  const keyOf = el => (el && el._tip ? `${el._tip.label}|${el._tip.at}|${el._tip.until}` : null);

  function draw() {
    const active = document.activeElement;
    const refocus = active && wrap.contains(active) && active.classList.contains("cy-mk") ? keyOf(active) : null;
    const phone = phoneWidth();
    const labelW = phone ? 78 : compact ? 96 : 118;
    const avail = Math.max(240, (wrap.clientWidth || (document.getElementById("main")?.clientWidth || 980) - 80) - labelW - 2);
    const start = tl.start, end = tl.end, hours = (end - start) / 3600;
    const W = Math.round(Math.max(avail, phone ? hours * 40 : 0));
    drawnW = wrap.clientWidth;
    X = t => Math.max(0, Math.min(W, (t - start) / (end - start) * W));
    const uid = ++UID;
    const planned = (tl.planned || []).filter(p => p.end > start && p.start < end);
    const past = (tl.past || []).filter(p => p.end > start && p.start < end);
    const machine = (tl.machine || []).filter(m => m.end > start && m.start < end);
    const chat = (tl.chat || []).filter(c => c.end > start && c.start < end);
    const rowP = pack(planned, 4), rowA = pack(past, 4), rowM = pack(machine, 6), rowC = pack(chat, 3);
    const nP = Math.max(1, ...rowP.map(r => r + 1)), nA = Math.max(1, ...rowA.map(r => r + 1)), nM = Math.max(1, ...rowM.map(r => r + 1));
    const nC = Math.max(1, ...rowC.map(r => r + 1));
    const AX = 34, barP = compact ? 16 : 20, barA = compact ? 12 : 14, barC = 12;
    const lanes = [
      { id: "events", h: compact ? 30 : 34 },
      { id: "planned", h: nP * (barP + 6) + 10 },
      ...(chat.length ? [{ id: "chat", h: nC * (barC + 5) + 10 }] : []),
      ...(compact ? [] : [{ id: "past", h: nA * (barA + 5) + 10 }]),
      ...(compact && !machine.length ? [] : [{ id: "machine", h: Math.max(24, nM * 9 + 12) }]),
    ];
    let y = AX;
    for (const L of lanes) { L.y = y; y += L.h; }
    const H = y + 2;
    const s = svg("svg", { class: "cy-svg", width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "group",
      "aria-label": `Timeline ${tl.labels && tl.labels.window ? tl.labels.window : ""} — arrow keys step through its marks` });
    const defs = svg("defs", {}, s);
    for (const k of HATCHED) {
      const p = svg("pattern", { id: `cy-h-${k}-${uid}`, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
      svg("rect", { width: 6, height: 6, class: `cy-hb p-${k}` }, p);
      svg("line", { x1: 1, y1: 0, x2: 1, y2: 6, class: `cy-hl p-${k}` }, p);
    }
    lanes.forEach((L, i) => svg("rect", { x: 0, y: L.y, width: W, height: L.h, class: "cy-lane" + (i % 2 ? " odd" : "") }, s));
    const tk = ticks(start, end, tl.timezone, W);
    for (const k of tk) {
      const x = X(k.t);
      svg("line", { x1: x, x2: x, y1: k.day ? 2 : AX - 10, y2: H, class: "cy-grid" + (k.day ? " day" : "") }, s);
      if (k.day) svg("text", { x: x + 4, y: 12, class: "cy-axd" }, s).textContent = k.day;
      if (k.hour && x > 14 && x < W - 14 && Math.abs(x - X(tl.now)) > 32) svg("text", { x, y: AX - 12, class: "cy-axh", "text-anchor": "middle" }, s).textContent = k.hour;
    }
    const firstDay = tk.find(k => k.day);
    if (!firstDay || X(firstDay.t) > 70) {
      const p0 = zoneParts(start, tl.timezone);
      svg("text", { x: 4, y: 12, class: "cy-axd" }, s).textContent = `${p0.wd} ${p0.d}`;
    }
    const items = [];
    const mark = (el, label, sub, at, until, extra) => {
      el.setAttribute("tabindex", "-1");
      el.setAttribute("role", "img");
      el.setAttribute("aria-label", [label, sub, extra, `your time ${localSpan(at, until)}`].filter(Boolean).join(" — "));
      el.classList.add("cy-mk");
      el._tip = { label, sub, extra, at, until };
      items.push({ el, at });
    };
    const evL = lanes[0], evs = [...(tl.events || [])].sort((x, y) => x.at - y.at);
    let labelEnd = -1e9;
    evs.forEach((e, ei) => {
      const x = X(e.at), cls = `k-${e.kind || "custom"}`;
      svg("line", { x1: x, x2: x, y1: evL.y, y2: H, class: `cy-evl ${cls}` }, s);
      const g = svg("g", { class: `cy-ev ${cls}` }, s);
      if (e.end && e.end > e.at) svg("rect", { x, y: evL.y + 4, width: Math.max(2, X(e.end) - x), height: evL.h - 8, class: "cy-band" }, g);
      const cy = evL.y + evL.h / 2;
      svg("path", { d: `M${x} ${cy - 6}L${x + 6} ${cy}L${x} ${cy + 6}L${x - 6} ${cy}Z`, class: "cy-dia" }, g);
      const w = 5.6 * (e.name || "").length, nx = ei + 1 < evs.length ? X(evs[ei + 1].at) - 10 : W, px = ei ? X(evs[ei - 1].at) + 10 : 0;
      if (!compact && x + 9 > labelEnd && x + 9 + w < nx) { svg("text", { x: x + 9, y: cy + 4, class: "cy-evt" }, g).textContent = e.name; labelEnd = x + 9 + w + 8; }
      else if (!compact && x - 9 - w > Math.max(labelEnd, px)) { svg("text", { x: x - 9, y: cy + 4, class: "cy-evt", "text-anchor": "end" }, g).textContent = e.name; labelEnd = x + 8; }
      mark(g, e.label, "", e.at, e.end);
    });
    const plL = lanes[1];
    planned.forEach((p, i) => {
      const y0 = plL.y + 6 + rowP[i] * (barP + 6);
      const g = svg("g", { class: "cy-bar plan" + (p.conflict ? " conflict" : "") }, s);
      for (const sg of p.segments || []) {
        if (sg.end <= start || sg.start >= end) continue;
        const x0 = X(sg.start), w = Math.max(1, X(sg.end) - x0);
        const r = svg("rect", { x: x0, y: y0, width: w, height: barP, class: `cy-seg p-${sg.phase} est src-${sg.source}` }, g);
        if (HATCHED.includes(sg.phase)) r.setAttribute("fill", `url(#cy-h-${sg.phase}-${uid})`);
        mark(r, sg.label, p.label, sg.start, sg.end, p.conflict);
      }
      if (p.deadline && p.deadline.at > start && p.deadline.at < end) {
        const x = X(p.deadline.at);
        svg("line", { x1: x, x2: x, y1: y0 - 4, y2: y0 + barP + 4, class: "cy-dl" + (p.conflict ? " bad" : "") }, g);
      }
      if (p.conflict) svg("rect", { x: X(p.start) - 2, y: y0 - 2, width: X(p.end) - X(p.start) + 4, height: barP + 4, rx: 3, class: "cy-conf" }, g);
      const next = planned.find((q, j) => j > i && rowP[j] === rowP[i]), prev = [...planned.slice(0, i)].reverse().find((q, j) => rowP[i - 1 - j] === rowP[i]);
      const after = (next ? X(next.start) : W) - X(p.end) - 8, before = X(p.start) - (prev ? X(prev.end) : 0) - 8, need = 6.2 * p.name.length;
      const cls = "cy-bt" + (p.conflict ? " bad" : "");
      if (!compact && after > need) svg("text", { x: X(p.end) + 5, y: y0 + barP / 2 + 4, class: cls }, g).textContent = p.name;
      else if (!compact && before > need) svg("text", { x: X(p.start) - 5, y: y0 + barP / 2 + 4, class: cls, "text-anchor": "end" }, g).textContent = p.name;
    });
    const chL = lanes.find(L => L.id === "chat");
    if (chL) chat.forEach((c, i) => {
      const y0 = chL.y + 6 + rowC[i] * (barC + 5), x0 = X(c.start);
      const g = svg("g", { class: `cy-ct k-${c.kind} s-${c.status}` }, s);
      const r = svg("rect", { x: x0, y: y0, width: Math.max(6, X(c.end) - x0), height: barC, rx: 3, class: "cy-ctb" }, g);
      svg("circle", { cx: x0, cy: y0 + barC / 2, r: 3.5, class: "cy-ctd" }, g);
      mark(r, c.label, c.sub, c.start, c.status === "scheduled" ? null : c.end);
      const next = chat.find((q, j) => j > i && rowC[j] === rowC[i]), room = (next ? X(next.start) : W) - Math.max(x0 + 6, X(c.end)) - 8;
      const name = c.label.replace(/^[^:]+:\s*/, "");
      if (room > 6 * Math.min(name.length, 28)) svg("text", { x: Math.max(x0 + 6, X(c.end)) + 5, y: y0 + barC / 2 + 4, class: "cy-bt dim" }, g).textContent = name.length > 28 ? name.slice(0, 27) + "…" : name;
    });
    const paL = lanes.find(L => L.id === "past");
    if (paL) past.forEach((m, i) => {
      const y0 = paL.y + 6 + rowA[i] * (barA + 5);
      const g = svg("g", { class: "cy-bar past" }, s);
      svg("rect", { x: X(m.start), y: y0 + barA / 2 - 0.5, width: Math.max(1, X(m.end) - X(m.start)), height: 1, class: "cy-span" }, g);
      const segs = (m.segments || []).filter(sg => sg.end > start && sg.start < end);
      for (const sg of segs) {
        const x0 = X(sg.start), r = svg("rect", { x: x0, y: y0, width: Math.max(1.5, X(sg.end) - x0), height: barA, class: `cy-seg p-${sg.phase} act` }, g);
        mark(r, sg.label, m.label, sg.start, sg.end);
      }
      if (!segs.length) {
        const r = svg("rect", { x: X(m.start), y: y0 + 3, width: Math.max(2, X(m.end) - X(m.start)), height: barA - 6, class: "cy-seg act p-none" }, g);
        mark(r, m.label, "", m.start, m.end);
      }
      const next = past.find((q, j) => j > i && rowA[j] === rowA[i]);
      const txt = `#${m.seq}`, room = (next ? X(next.start) : W) - X(m.end) - 6;
      if (room > 7 * txt.length) svg("text", { x: X(m.end) + 4, y: y0 + barA / 2 + 4, class: "cy-bt dim" }, g).textContent = txt;
    });
    const maL = lanes.find(L => L.id === "machine");
    if (maL) machine.forEach((m, i) => {
      const r = svg("rect", { x: X(m.start), y: maL.y + 6 + rowM[i] * 9, width: Math.max(2, X(m.end) - X(m.start)), height: 5, rx: 2, class: "cy-mach" }, s);
      mark(r, m.label, "", m.start, m.end);
    });
    nowLine = svg("line", { y1: AX - 4, y2: H, class: "cy-now" }, s);
    nowText = svg("g", { class: "cy-nowp" }, s);
    svg("rect", { x: -14, y: AX - 17, width: 28, height: 13, rx: 6.5 }, nowText);
    svg("text", { x: 0, y: AX - 7, "text-anchor": "middle" }, nowText).textContent = "now";
    moveNow();
    items.sort((a, b) => a.at - b.at);
    const cur = items.find(it => keyOf(it.el) === curKey) || items[0];
    if (cur) cur.el.setAttribute("tabindex", "0");
    s.addEventListener("keydown", e => {
      const i = items.findIndex(it => it.el === document.activeElement);
      if (i < 0) return;
      const to = e.key === "ArrowRight" || e.key === "ArrowDown" ? i + 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? i - 1 : e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : null;
      if (e.key === "Escape") { tip.hidden = true; return; }
      if (to === null) return;
      e.preventDefault();
      const it = items[Math.max(0, Math.min(items.length - 1, to))];
      items.forEach(x => x.el.setAttribute("tabindex", x === it ? "0" : "-1"));
      curKey = keyOf(it.el);
      it.el.focus();
      const sc = scroller, bx = it.el.getBoundingClientRect(), sr = sc.getBoundingClientRect();
      if (bx.left < sr.left + labelW || bx.right > sr.right) sc.scrollLeft += bx.left - sr.left - labelW - 40;
    });
    const labels = h("div", { class: "cy-lanes", style: { width: `${labelW}px`, height: `${H}px` } },
      h("div", { class: "cy-ln axis", style: { height: `${AX}px` } }, tl.timezone),
      lanes.map(L => h("div", { class: `cy-ln ${L.id}`, style: { height: `${L.h}px` } }, LANES[L.id])));
    const scroller = h("div", { class: "cy-tlscroll", tabindex: phone ? "0" : null, "aria-label": phone ? "Timeline — scroll sideways" : null },
      h("div", { class: "cy-tlrow" }, labels, s));
    wrap.replaceChildren(scroller, tip);
    if (refocus && cur && keyOf(cur.el) === refocus) cur.el.focus({ preventScroll: true });
    if (phone) requestAnimationFrame(() => { scroller.scrollLeft = Math.max(0, X(tl.now) - 60); });
  }

  function moveNow() {
    if (!nowLine || !X) return;
    const t = Date.now() / 1000, on = t >= tl.start && t <= tl.end, x = X(t);
    for (const el of [nowLine, nowText]) el.setAttribute("visibility", on ? "visible" : "hidden");
    nowLine.setAttribute("x1", x); nowLine.setAttribute("x2", x);
    nowText.setAttribute("transform", `translate(${Math.max(15, x)} 0)`);
  }

  const show = el => {
    const d = el && el._tip;
    if (!d) return;
    put(tip, h("div", { class: "cy-tipl" }, d.label), d.sub ? h("div", { class: "cy-tips" }, d.sub) : null,
      d.extra ? h("div", { class: "cy-tipc" }, d.extra) : null, h("div", { class: "cy-tipt" }, `Your time: ${localSpan(d.at, d.until)}`));
    tip.hidden = false;
    const r = el.getBoundingClientRect(), wr = wrap.getBoundingClientRect(), tw = tip.offsetWidth, th = tip.offsetHeight;
    let left = r.left - wr.left + r.width / 2 - tw / 2, top = r.top - wr.top - th - 8;
    if (top < 0) top = r.bottom - wr.top + 8;
    tip.style.left = `${Math.max(4, Math.min(left, wr.width - tw - 4))}px`;
    tip.style.top = `${top}px`;
  };
  const hide = () => { tip.hidden = true; };
  wrap.addEventListener("pointerover", e => { const m = e.target.closest && e.target.closest(".cy-mk"); if (m) show(m); });
  wrap.addEventListener("pointerout", e => { if (e.pointerType === "mouse" && e.target.closest && e.target.closest(".cy-mk")) hide(); });
  wrap.addEventListener("focusin", e => {
    const m = e.target.closest && e.target.closest(".cy-mk");
    if (!m) return;
    if (m.getAttribute("tabindex") !== "0") {
      wrap.querySelectorAll(".cy-mk[tabindex='0']").forEach(x => x.setAttribute("tabindex", "-1"));
      m.setAttribute("tabindex", "0");
    }
    curKey = keyOf(m);
    show(m);
  });
  wrap.addEventListener("focusout", hide);
  draw();
  if (typeof ResizeObserver === "function") {
    const obs = new ResizeObserver(debounce(() => {
      if (!wrap.isConnected) return obs.disconnect();
      if (wrap.clientWidth > 0 && Math.abs(wrap.clientWidth - drawnW) > 2) draw();
    }, 120));
    obs.observe(wrap);
  }
  return { el: wrap, moveNow };
}

function legend(view, tl, tasks) {
  const L = (view && view.phase_labels) || {};
  const sw_ = (cls, text) => h("span", { class: "cy-key" }, h("i", { class: cls, "aria-hidden": "true" }), text);
  const CT = tasks && tasks.words;
  const chat = CT && tl && (tl.chat || []).length ? [sw_("cy-sw ctk-f", CT.followup), sw_("cy-sw ctk-b", CT.background)] : [];
  return h("div", { class: "cy-legend small" },
    ["queue", "fetch", "match", "assemble", "validate", "fit", "execute", "place"].filter(p => L[p]).map(p => sw_(`cy-sw p-${p}`, L[p])),
    chat, sw_("cy-sw est", "dashed: estimated"), sw_("cy-sw act", "solid: what happened"), sw_("cy-sw conf", "red outline: a conflict"),
    sw_("cy-sw nowk", "now"));
}

export async function renderSchedule(box, b, V) {
  const nav = PAGE.nav, S = stateOf(b.id);
  box.classList.add("cy", "cy-sched");
  const ask = V && V.params && V.params.get("ask");
  if (ask) { S.ask = ask; S.askFocus = true; S.chat = null; V.params.delete("ask"); syncUrl(b.id, V); }
  const loadTasks = () => api(`businesses/${b.id}/chat/tasks`).catch(() => null);
  const [view, tl, menus, tasks] = await Promise.all([api(`businesses/${b.id}/schedule`), loadTimeline(b, S),
    api(`businesses/${b.id}/menus?limit=1`).catch(() => null), loadTasks()]);
  if (stale(nav)) return;
  const T = { view, tl, menus, tasks };
  const life = lifecycle(box);
  const els = { head: h("div"), banners: h("div"), timeline: h("div", { class: "card cy-tlcard" }), ask: h("div", { class: "card" }),
    editor: h("div", { class: "card cy-edcard" }), history: h("div", { class: "card" }), tasks: h("div", { class: "card cy-ctcard" }) };
  const views = { main: null, chat: null };
  let retryT = 0;
  life.every(30000, () => Object.values(views).forEach(v => v && v.el.isConnected && v.moveNow()));
  const onScreen = () => {
    if (stale(nav)) return false;
    if (box.isConnected) return true;
    if (V && typeof V.redraw === "function") V.redraw();
    return false;
  };

  async function refresh(next) {
    T.view = next || await api(`businesses/${b.id}/schedule`);
    [T.tl, T.tasks] = await Promise.all([loadTimeline(b, S), loadTasks()]);
    if (!onScreen()) return;
    drawHead(); drawBanners(); drawTimeline(); drawTasks(); drawHistory(); drawEditor();
  }

  function drawHead() {
    const v = T.view, act = T.menus && (T.menus.actions || []).find(a => a.op === "new");
    clearTimeout(retryT);
    if (act && Number(act.retry_s) > 0) retryT = setTimeout(async () => {
      if (stale(nav) || !box.isConnected) return;
      const m = await api(`businesses/${b.id}/menus?limit=1`).catch(() => null);
      if (m && !stale(nav) && box.isConnected) { T.menus = m; drawHead(); }
    }, Number(act.retry_s) * 1000);
    put(els.head, h("div", { class: "card cy-head" },
      h("div", { class: "row spread" },
        h("div", { class: "grow" }, h("div", { class: "cy-next" }, v.labels.next), h("div", { class: "small dim" }, v.labels.source),
          h("div", { class: "small " + (v.run_held ? "cy-runoff" : v.run || runOffOk(b) ? "muted" : "cy-runoff") }, v.labels.run)),
        h("div", { class: "row" },
          act ? h("button", { class: "btn sm primary", disabled: act.refusal ? true : null, tip: act.refusal || act.tip,
            onclick: busy(async () => {
              const r = await api(`businesses/${b.id}/menus/new`, { body: {} });
              toast(r && r.current ? r.current.label : act.label, "success");
              T.menus = await api(`businesses/${b.id}/menus?limit=1`).catch(() => T.menus);
              drawHead();
            }) }, act.label) : null))));
  }

  function drawBanners() {
    const v = T.view, p = v.proposal, out = [];
    if (p) out.push(h("div", { class: "banner warn cy-prop" }, h("div", { class: "grow" },
      h("b", null, p.label), h("div", { class: "small" }, p.text),
      p.changes && p.changes.length ? h("ul", { class: "cy-changes small" }, p.changes.map(c => h("li", null, c))) : null),
      h("div", { class: "row" },
        h("button", { class: "btn sm", tip: "Show the proposed schedule on the timeline below (nothing is saved)", onclick: busy(() => previewDoc(p.doc)) }, "Preview"),
        h("button", { class: "btn sm primary", tip: "Save the robot's proposal as your schedule", onclick: busy(() => answerProposal(true)) }, (p.answers || [])[0] || "Apply"),
        h("button", { class: "btn sm ghost", tip: "Throw the proposal away; the schedule stays as it is", onclick: busy(() => answerProposal(false)) }, (p.answers || [])[1] || "Reject"))));
    if (v.empty) out.push(h("div", { class: "card cy-empty" }, h("h3", null, v.empty.label), h("p", { class: "dim" }, v.empty.text),
      v.empty.suggest_cadence ? h("div", { class: "row" },
        chip(`Use the cadence ${v.empty.suggest_cadence}`, false, `Start a draft with one menu every ${v.empty.suggest_cadence} — you preview and save it below`,
          guard(() => useCadence(v.empty.suggest_cadence)))) : null));
    put(els.banners, out);
  }

  async function answerProposal(apply) {
    const r = await api(`businesses/${b.id}/schedule/proposal`, { body: { apply } });
    toast(apply ? "Applied — the robot's schedule is yours now" : "Rejected — nothing changed", apply ? "success" : "info");
    S.preview = S.previewDoc = null;
    await refresh(r);
  }

  async function useCadence(every) {
    const doc = T.view.source === "cadence" && T.view.doc ? clone(T.view.doc)
      : { timezone: viewerZone(), runs: [{ id: "cadence", name: `Every ${every}`, every, enabled: true }], events: [] };
    S.draft = { doc, errors: [], note: "" };
    S.editOpen = true;
    drawEditor();
    await previewDoc(doc);
    els.editor.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  async function previewDoc(doc) {
    try {
      const r = await api(`businesses/${b.id}/schedule/preview`, { body: { doc, hours: S.hours, start: windowStart(S) } });
      if (stale(nav)) return;
      S.preview = r; S.previewDoc = doc;
      if (S.draft && S.draft.doc === doc) S.draft.errors = [];
      if (onScreen()) { drawTimeline(); drawEditor(); }
    } catch (e) {
      if (e.status !== 422 || !S.draft || S.draft.doc !== doc) throw e;
      S.draft.errors = String(e.message || "").split("\n").filter(Boolean);
      if (onScreen()) drawEditor();
      toast("The draft has problems — they are marked in the editor", "error");
    }
  }

  function drawTimeline() {
    const show = S.preview || T.tl, segs = h("div", { class: "row cy-win" },
      seg(WINDOWS.map(([v, l, t]) => [v, l, t]), S.hours, guard(async v => { S.hours = v; S.shift = 0; await reloadTimeline(); })),
      h("span", { class: "cy-pager" },
        h("button", { class: "btn sm ghost", "aria-label": "Earlier", tip: "Earlier: move the window back by half its length", onclick: busy(async () => { S.shift -= 1; await reloadTimeline(); }) }, "‹"),
        h("button", { class: "btn sm ghost", tip: "Back to the window around now", disabled: S.shift === 0 ? true : null, onclick: busy(async () => { S.shift = 0; await reloadTimeline(); }) }, "Now"),
        h("button", { class: "btn sm ghost", "aria-label": "Later", tip: "Later: move the window forward by half its length", onclick: busy(async () => { S.shift += 1; await reloadTimeline(); }) }, "›")));
    const tv = views.main = timelineView(show);
    const lab = show.labels || {};
    put(els.timeline, 
      h("div", { class: "row spread cy-tlhead" }, h("div", null, h("h3", { style: { margin: 0 } }, "Timeline"), h("div", { class: "small muted" }, lab.window || "")), segs),
      S.preview ? h("div", { class: "banner info cy-pv" }, h("div", { class: "grow" }, h("b", null, "Preview — not saved. "), lab.next || "",
        S.preview.changes && S.preview.changes.length ? h("ul", { class: "cy-changes small" }, S.preview.changes.map(c => h("li", null, c))) : null),
        h("button", { class: "btn sm ghost", tip: "Show the saved schedule again (the draft stays in the editor)", onclick: busy(async () => { S.preview = S.previewDoc = null; await reloadTimeline(); }) }, "Back to the saved schedule")) : null,
      show.empty && !(T.view.empty && T.view.empty.label === show.empty.label) ?
        h("div", { class: "cy-tlempty small" }, h("b", null, show.empty.label, ". "), show.empty.text) : null,
      tv.el, legend(T.view, show, T.tasks),
      show.truncated ? h("p", { class: "small muted" }, "Only the first 2,000 menus of this window are drawn.") : null,
      lab.conflicts && lab.conflicts.length ? h("div", { class: "cy-conflicts" }, h("b", { class: "small" }, "Conflicts"),
        h("ul", { class: "small" }, lab.conflicts.map(c => h("li", null, c)))) : null);
  }

  async function reloadTimeline() {
    if (S.previewDoc) {
      try { S.preview = await api(`businesses/${b.id}/schedule/preview`, { body: { doc: S.previewDoc, hours: S.hours, start: windowStart(S) } }); }
      catch { S.preview = S.previewDoc = null; }
    }
    T.tl = await loadTimeline(b, S);
    if (onScreen()) drawTimeline();
  }

  function drawTasks() {
    const ct = T.tasks;
    els.tasks.hidden = !ct;
    if (!ct) return;
    const W = ct.words || {}, list = ct.tasks || [], open = list.filter(t => t.open), done = list.filter(t => !t.open);
    const act = (t, path, ok) => busy(async () => {
      if (path === "cancel" && !await confirmAction({ title: W.cancel || "", text: (W.cancel_confirm || "").replace("{title}", t.title), okText: W.cancel || "", danger: true, steer: false })) return;
      await api(`chats/${encodeURIComponent(t.chat_id)}/tasks/${encodeURIComponent(t.id)}/${path}`, { body: {} });
      toast(ok, "success");
      [T.tasks, T.tl] = await Promise.all([loadTasks().then(r => r || ct), loadTimeline(b, S)]);
      if (onScreen()) { drawTasks(); drawTimeline(); }
    });
    const row = t => h("div", { class: `cy-ctrow s-${t.status}` },
      h("span", { class: `cy-ctk k-${t.kind}`, "aria-hidden": "true" }),
      h("div", { class: "grow" },
        h("div", null, h("b", null, t.title), " ", h("span", { class: "small muted" }, `· ${t.kind_label}`)),
        h("div", { class: "small dim" }, [t.when, t.repeat, t.anchor && t.status === "scheduled" ? t.anchor : ""].filter(Boolean).join(" · ")),
        t.wait ? h("div", { class: "small cy-runoff" }, t.wait) : null,
        t.result && !t.open ? h("div", { class: "small muted cy-ctres" }, t.result) : null,
        h("details", { class: "small cy-ctbrief" }, h("summary", { class: "muted" }, [t.by, t.chat_title].filter(Boolean).join(" · ")), h("div", { class: "dim" }, t.brief))),
      h("div", { class: "row" },
        t.can_run ? h("button", { class: "btn sm", tip: W.run_now || " ", onclick: act(t, "run", W.run_now || "") }, W.run_now || "") : null,
        t.open ? h("button", { class: "btn sm ghost", tip: W.cancel || " ", onclick: act(t, "cancel", W.cancel || "") }, W.cancel || "") : null,
        t.chat_open !== false ? h("button", { class: "btn sm ghost", tip: W.open_chat || " ", onclick: () => bus.dispatchEvent(new CustomEvent("bch:open", { detail: { bid: b.id, cid: t.chat_id, open: t.chat_open } })) }, W.open_chat || "") : null));
    put(els.tasks, h("h3", null, W.card_title || ""), h("p", { class: "small dim" }, W.card_text || ""),
      open.length ? h("div", { class: "cy-ctlist" }, open.map(row)) : h("p", { class: "small muted" }, W.empty || ""),
      done.length ? h("details", { class: "cy-ctdone" }, h("summary", { class: "small" }, `${W.earlier || ""} (${done.length})`),
        h("div", { class: "cy-ctlist" }, done.map(row))) : null);
  }

  function drawAsk() {
    const c = S.chat;
    const ta = h("textarea", { rows: 3, "data-draft": "sched:ask", tip: "What should change in the schedule, in your own words", placeholder: "e.g. “Assemble a menu two hours before every close, and skip Fridays”" });
    if (S.ask) { ta.value = S.ask; ta._typed = true; }
    ta.addEventListener("input", () => { if (S.ask) S.ask = ta.value; });
    const send = busy(async () => {
      const text = ta.value.trim();
      if (!text) { ta.focus(); return; }
      const body = { text, ...(c && c.base ? { base: c.base } : {}) };
      const r = await api(`businesses/${b.id}/schedule/chat`, { body });
      if (stale(nav)) return;
      S.chat = { text, result: r, base: null, preview: null };
      S.ask = "";
      ta.value = ""; ta._typed = false;
      if (r.action === "propose_schedule" && r.proposal) {
        try { S.chat.preview = await api(`businesses/${b.id}/schedule/preview`, { body: { doc: r.proposal, hours: 72, start: Math.floor(Date.now() / 3600000) * 3600 - 3600 } }); }
        catch { S.chat.preview = null; }
      }
      if (onScreen()) drawAsk();
    });
    ta.addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendBtn.click(); } });
    const sendBtn = h("button", { class: "btn sm primary", tip: "Ask the assistant for a schedule change — it proposes, you preview and apply (Ctrl+Enter)", onclick: send }, "Send");
    put(els.ask, h("h3", null, "Ask to adjust"),
      h("p", { class: "small dim" }, "Say what should change in your own words. The assistant proposes a complete schedule; nothing changes until you apply it."),
      c && c.base ? h("div", { class: "small cy-refine" }, h("span", null, "Refining the proposal below — say what to change in it."),
        h("button", { class: "btn sm ghost", tip: "Forget the proposal and start a new request", onclick: () => { S.chat = null; drawAsk(); } }, "Start over")) : null,
      ta, h("div", { class: "row", style: { marginTop: ".45rem" } }, sendBtn),
      c ? chatResult(c, ta) : null);
  }

  function chatResult(c, ta) {
    const r = c.result, a = r.action;
    const card = h("div", { class: "cy-result " + a });
    const head = h("div", { class: "cy-rhead small muted" }, "You asked: ", h("span", { class: "dim" }, `“${c.text}”`));
    if (a === "propose_schedule") {
      const tv = views.chat = c.preview ? timelineView(c.preview, { compact: true }) : null;
      put(card, head, h("p", null, r.summary),
        r.changes && r.changes.length ? h("ul", { class: "cy-changes small" }, r.changes.map(x => h("li", null, x))) : null,
        tv ? h("div", { class: "cy-rprev" }, h("div", { class: "tiny muted" }, (c.preview.labels || {}).window || ""), tv.el) : null,
        c.preview && c.preview.labels && c.preview.labels.conflicts && c.preview.labels.conflicts.length ?
          h("ul", { class: "small cy-conflicts-in" }, c.preview.labels.conflicts.map(x => h("li", null, x))) : null,
        h("div", { class: "row" },
          h("button", { class: "btn sm primary", tip: "Save this proposal as your schedule (a new version you can restore from)", onclick: busy(async () => {
            const res = await api(`businesses/${b.id}/schedule`, { method: "PUT", body: { doc: r.proposal, note: `from the chat: ${c.text}`.slice(0, 500) } });
            toast(res.stored === "unchanged" ? "Unchanged — that is already the schedule" : "Saved", "success");
            S.chat = null; S.preview = S.previewDoc = null; S.draft = null;
            drawAsk(); await refresh(res);
          }) }, "Apply"),
          h("button", { class: "btn sm", tip: "Keep this proposal and say what to change in it", onclick: () => { S.chat = { ...c, base: r.proposal }; drawAsk(); els.ask.querySelector("textarea")?.focus(); } }, "Refine"),
          h("button", { class: "btn sm ghost", tip: "Throw the proposal away; nothing changes", onclick: () => { S.chat = null; drawAsk(); } }, "Discard")));
    } else if (a === "ask_robot") {
      put(card, head, h("p", null, r.summary), h("blockquote", { class: "cy-quote small" }, r.instruction),
        h("div", { class: "row" },
          h("button", { class: "btn sm primary", tip: "A robot finds the facts and writes the schedule change; asks to confirm", onclick: busy(async () => {
            const ok = await confirmAction({ title: "Start a robot to do this?", text: r.instruction, okText: "Start the robot", okTip: "Start a robot run with this instruction", steer: false });
            if (!ok) return;
            const res = await api(`businesses/${b.id}/schedule/robot`, { body: { instruction: r.instruction } });
            toast("Started a robot run — follow it in the console", "success");
            S.chat = null; drawAsk();
            if (res && res.run_id) openRun(res.run_id);
          }) }, "Start a robot to do this"),
          h("button", { class: "btn sm ghost", tip: "Close this answer; nothing changes", onclick: () => { S.chat = null; drawAsk(); } }, "Discard")));
    } else if (a === "no_schedule_change") {
      put(card, head, h("p", null, r.summary),
        r.suggestions && r.suggestions.length ? h("div", { class: "row cy-sugg" }, r.suggestions.map(sg =>
          chip(sg, false, "Put this suggestion in the box above — edit it, then Send", () => { ta.value = sg; ta._typed = true; ta.focus(); }))) : null,
        h("div", { class: "row" },
          r.route_offer ? sendButton(b.id, c.text, r.route_offer, () => { S.chat = null; if (onScreen()) drawAsk(); }) : null,
          h("button", { class: "btn sm ghost", tip: "Close this answer", onclick: () => { S.chat = null; drawAsk(); } }, "Close")));
    } else {
      put(card, head, h("p", null, r.summary),
        r.errors && r.errors.length ? h("ul", { class: "small neg" }, r.errors.map(x => h("li", null, x))) : null,
        h("div", { class: "row" }, h("button", { class: "btn sm ghost", tip: "Close this answer", onclick: () => { S.chat = null; drawAsk(); } }, "Close")));
    }
    return card;
  }

  function drawHistory() {
    const v = T.view, log = [...(v.log || [])].sort((x, y) => (y.at || 0) - (x.at || 0));
    put(els.history, h("h3", null, "History"),
      v.history.length ? h("div", { class: "cy-vers" }, v.history.map(x => h("div", { class: "cy-ver" + (x.current ? " cur" : "") },
        h("span", { class: "grow small" }, x.label), x.current ? h("span", { class: "badge s-green", title: "The schedule in force" }, "current") :
          h("button", { class: "btn sm ghost", tip: "Make this version the schedule again (saved as a new version); asks to confirm", onclick: busy(async () => {
            if (!await confirmAction({ title: "Restore this version?", text: x.label, okText: "Restore", okTip: "Save this version as the current schedule", steer: false })) return;
            const r = await api(`businesses/${b.id}/schedule/restore`, { body: { version_id: x.id } });
            toast("Restored", "success");
            S.draft = null; S.preview = S.previewDoc = null;
            await refresh(r);
          }) }, "Restore")))) : h("p", { class: "small muted" }, v.labels.source),
      log.length ? h("details", { class: "cy-log" }, h("summary", { class: "small", tip: "What the schedule's clock did: started, notified, skipped or missed menus" }, `The schedule's log (${log.length})`),
        h("ul", { class: "small" }, log.map(e => h("li", { class: `a-${e.action}` }, e.label)))) : null);
  }

  function drawEditor() { editor(els.editor, T, S, { b, onPreview: () => previewDoc(S.draft.doc), onSaved: async r => { S.draft = null; S.preview = S.previewDoc = null; await refresh(r); } }); }

  drawHead(); drawBanners(); drawTimeline(); drawTasks(); drawAsk(); drawEditor(); drawHistory();
  box.append(els.head, els.banners, els.timeline, els.tasks, h("div", { class: "grid g2 cy-g2" }, els.ask, els.history), els.editor);
  els.editor.addEventListener("cy-discard", () => drawTimeline());
  if (S.askFocus) requestAnimationFrame(() => {
    const ta = els.ask.querySelector("textarea");
    if (ta && ta.isConnected) { S.askFocus = false; ta.focus(); ta.scrollIntoView({ block: "center" }); }
  });
}

const windowStart = S => Math.floor((Date.now() / 1000 - S.hours * 900) / 3600) * 3600 + S.shift * S.hours * 1800;
const loadTimeline = (b, S) => api(`businesses/${b.id}/schedule/timeline?hours=${S.hours}&start=${windowStart(S)}`);

function chip(label, on, tip, onclick, fk = null) {
  return h("span", { class: "chip" + (on ? " on" : ""), role: "button", tabindex: "0", "aria-pressed": on ? "true" : "false", tip, onclick, "data-fk": fk,
    onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onclick(); } } }, label);
}
function seg(items, value, onChange, fk = null) {
  const el = h("div", { class: "cy-segc", role: "group" });
  el.set = v => [...el.children].forEach(x => { const on = x.dataset.v === String(v); x.classList.toggle("on", on); x.setAttribute("aria-pressed", on ? "true" : "false"); });
  for (const [v, label, tip] of items) el.appendChild(h("button", { type: "button", "data-v": String(v), "data-fk": fk ? `${fk}:${v}` : null, tip, onclick: () => { if (el.querySelector(".on")?.dataset.v === String(v)) return; el.set(v); onChange(v); } }, label));
  el.set(value);
  return el;
}

const NEW = new WeakSet();
const MEMO = new WeakMap();
const memo = o => { if (!MEMO.has(o)) MEMO.set(o, {}); return MEMO.get(o); };
const slug = s => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
function uniqueId(base, taken) {
  const b0 = slug(base) || "item";
  let id = b0, n = 2;
  while (taken.includes(id)) id = `${b0.slice(0, 36)}-${n++}`;
  return id;
}
const minutes = sec => sec === undefined || sec === null || sec === "" ? "" : String(Math.round(Number(sec) / 6) / 10);

function errorsAt(errors, list, i) {
  const re = new RegExp(`^${list}\\[${i}\\](?:\\.(\\w+))?:\\s*`);
  return errors.filter(e => re.test(e)).map(e => ({ field: (e.match(re) || [])[1] || "", text: e }));
}
const fieldErr = (errors, key) => errors.filter(e => e.startsWith(key + ":") || e.startsWith(key + "."));
const isPlaced = e => /^(runs|events)\[\d+\]/.test(e) || /^(timezone|place_minutes|menu_valid_minutes|notes|estimates)\b/.test(e);

function editor(root, T, S, { b, onPreview, onSaved }) {
  const v = T.view, ed = S.draft;
  const doc = ed ? ed.doc : clone(v.doc) || { timezone: viewerZone(), runs: [], events: [] };
  doc.runs ||= []; doc.events ||= [];
  const errors = ed ? ed.errors || [] : [];
  const touch = () => { if (!S.draft) S.draft = { doc, errors: [], note: "" }; mark(); };
  const mark = () => { const d = root.querySelector(".cy-dirty"); if (d) d.hidden = false; };
  const redraw = () => {
    touch();
    const a = document.activeElement, fk = a && root.contains(a) ? a.dataset.fk : null;
    editor(root, T, S, { b, onPreview, onSaved });
    if (fk) { const el = root.querySelector(`[data-fk="${CSS.escape(fk)}"]`); if (el) el.focus({ preventScroll: true }); }
  };
  const bad = (on, el) => { if (on) { el.classList.add("cy-bad"); el.setAttribute("aria-invalid", "true"); } return el; };
  const days = val => Array.isArray(val) ? val : typeof val === "string" ? ({ daily: v.days, weekdays: v.days.slice(0, 5), weekends: v.days.slice(5) }[val] || [val]) : [];

  const dayChips = (item, key) => h("div", { class: "cy-days", role: "group", "aria-label": "Days" }, v.days.map(d => {
    const on = days(item.days).includes(d);
    return chip(DAY_NAMES[d] || d, on, on ? `Not on ${DAY_NAMES[d] || d}` : `Also on ${DAY_NAMES[d] || d}`, () => {
      const cur = new Set(days(item.days));
      cur.has(d) ? cur.delete(d) : cur.add(d);
      item.days = v.days.filter(x => cur.has(x));
      redraw();
    }, `day:${key}:${d}`);
  }));
  const text = (item, k, attrs) => h("input", { type: "text", value: item[k] ?? "", ...attrs, oninput: e => { item[k] = e.target.value; touch(); } });
  const time = (item, k, attrs) => h("input", { type: "time", value: item[k] ?? "", ...attrs, oninput: e => { item[k] = e.target.value; touch(); } });
  const number = (item, k, attrs, scale = 1) => h("input", { type: "number", value: item[k] === undefined || item[k] === null ? "" : scale === 1 ? item[k] : minutes(item[k]), ...attrs,
    oninput: e => { const x = e.target.value.trim(); if (x === "") delete item[k]; else item[k] = scale === 1 ? Number(x) : Math.round(Number(x) * scale); touch(); } });
  const field = (label, control, errs = [], hint = null) => h("label", { class: "cy-f" + (control.tagName === "INPUT" && ["time", "date", "number"].includes(control.type) ? " sm" : "") },
    h("span", { class: "cy-fl" }, label), errs.length ? bad(true, control) : control,
    errs.map(e => h("span", { class: "cy-ferr" }, String(e.text || e).replace(/^[\w[\].]+:\s*/, ""))),
    hint ? h("span", { class: "hint" }, hint) : null);
  const rename = (item, list, refs) => e => {
    item.name = e.target.value; touch();
    if (!NEW.has(item)) return;
    const old = item.id, id = uniqueId(item.name || (list === doc.runs ? "menu" : "event"), list.filter(x => x !== item).map(x => x.id));
    item.id = id;
    if (refs) for (const r of doc.runs) for (const k of ["deadline_event", "expires_event"]) if (r[k] === old) r[k] = id;
  };

  const runRow = (r, i) => {
    const errs = errorsAt(errors, "runs", i);
    const other = errs.filter(e => !["name", "every", "anchor", "anchor_date", "at", "days", "deadline_event", "expires_event"].includes(e.field));
    const every = r.every !== undefined && r.every !== null && !(Array.isArray(r.days) && r.days.length);
    const mode = seg([["days", "On days", "Run at a time of day on the days you pick"], ["every", "Every", "Run every few hours, from an anchor time each day — or on one grid across days from an anchor date"]], every ? "every" : "days", m => {
      const mm = memo(r);
      if (m === "every") { Object.assign(mm, { days: r.days, at: r.at }); delete r.days; delete r.at; r.every = mm.every || "10h"; if (mm.anchor) r.anchor = mm.anchor; if (mm.anchor_date) r.anchor_date = mm.anchor_date; }
      else { Object.assign(mm, { every: r.every, anchor: r.anchor, anchor_date: r.anchor_date }); delete r.every; delete r.anchor; delete r.anchor_date; r.days = mm.days || v.days.slice(0, 5); r.at = mm.at || "09:00"; }
      redraw();
    }, `mode:run:${r.id}`);
    const evOpts = sel => [h("option", { value: "" }, "—"), ...doc.events.map(e => h("option", { value: e.id, selected: sel === e.id || null }, e.name || e.id))];
    const dsel = h("select", { "data-draft": `sched:run:${r.id}:deadline`, tip: "The market event this menu must be ready before — the timeline warns when it may miss it",
      onchange: guard(async e => { r.deadline_event = e.target.value || undefined; if (!r.deadline_event) delete r.deadline_event; touch(); }) }, evOpts(r.deadline_event));
    const xsel = h("select", { "data-draft": `sched:run:${r.id}:expires`, tip: "The menu expires at this event (its prices are gone then)",
      onchange: guard(async e => { r.expires_event = e.target.value || undefined; if (!r.expires_event) delete r.expires_event; touch(); }) }, evOpts(r.expires_event));
    return h("div", { class: "cy-row" + (errs.length ? " has-err" : "") },
      h("div", { class: "cy-rl" },
        field("Name", h("input", { type: "text", value: r.name || "", "data-draft": `sched:run:${r.id}:name`, maxlength: 80, tip: "What the menu run is called in the timeline, the log and notifications", oninput: rename(r, doc.runs) }), errs.filter(e => e.field === "name")),
        h("div", { class: "cy-rctl" },
          sw("On", r.enabled !== false, on => { r.enabled = !!on; touch(); }, "Off: the run stays in the schedule but starts no menu"),
          h("button", { class: "btn sm ghost", "aria-label": "Remove this run", tip: "Remove this run from the draft", onclick: () => { doc.runs.splice(i, 1); redraw(); } }, "Remove"))),
      h("div", { class: "cy-rl" }, mode,
        every ? [field("Every", text(r, "every", { "data-draft": `sched:run:${r.id}:every`, placeholder: "10h", tip: "How often: 15m to 24h, e.g. 10h or 90m" }), errs.filter(e => e.field === "every")),
          field("from", time(r, "anchor", { "data-draft": `sched:run:${r.id}:anchor`, tip: "The anchor: it restarts here each day (midnight when empty) — unless it has an anchor date" }), errs.filter(e => e.field === "anchor")),
          field("anchor date", h("input", { type: "date", value: r.anchor_date || "", "data-draft": `sched:run:${r.id}:anchor_date`, tip: "Empty: it restarts at its anchor each day. A date: one grid through that day's anchor, across days (10-hour sessions: 02:00, 12:00, 22:00, then 08:00…)", oninput: e => { if (e.target.value) r.anchor_date = e.target.value; else delete r.anchor_date; touch(); } }), errs.filter(e => e.field === "anchor_date"))]
          : [dayChips(r, `run:${r.id}`), field("at", time(r, "at", { "data-draft": `sched:run:${r.id}:at`, tip: "The time of day, in the schedule's time zone" }), errs.filter(e => e.field === "at" || e.field === "days"))]),
      h("div", { class: "cy-rl" }, field("Ready before", dsel, errs.filter(e => e.field === "deadline_event")), field("Expires at", xsel, errs.filter(e => e.field === "expires_event"))),
      other.length ? h("ul", { class: "cy-errs" }, other.map(e => h("li", null, e.text))) : null);
  };

  const evRow = (e, i) => {
    const errs = errorsAt(errors, "events", i);
    const dated = !!e.date && !(Array.isArray(e.days) && e.days.length);
    const mode = seg([["days", "Weekly", "On the days you pick, every week"], ["date", "On a date", "Once, on one date (a holiday, an auction)"]], dated ? "date" : "days", m => {
      if (m === "date") { delete e.days; e.date = e.date || new Date().toISOString().slice(0, 10); }
      else { delete e.date; e.days = v.days.slice(0, 5); }
      redraw();
    }, `mode:ev:${e.id}`);
    const kind = h("select", { "data-draft": `sched:ev:${e.id}:kind`, tip: "What kind of event it is (its colour on the timeline)",
      onchange: guard(async x => { e.kind = x.target.value; touch(); }) }, v.kinds.map(k => h("option", { value: k, selected: e.kind === k || null }, v.kind_labels[k] || k)));
    const known = ["name", "kind", "days", "date", "at", "duration_minutes"];
    return h("div", { class: "cy-row" + (errs.length ? " has-err" : "") },
      h("div", { class: "cy-rl" },
        field("Name", h("input", { type: "text", value: e.name || "", "data-draft": `sched:ev:${e.id}:name`, maxlength: 80, tip: "The event's name on the timeline (e.g. Market close)", oninput: rename(e, doc.events, true) }), errs.filter(x => x.field === "name")),
        field("Kind", kind, errs.filter(x => x.field === "kind")),
        h("div", { class: "cy-rctl" }, h("button", { class: "btn sm ghost", "aria-label": "Remove this event", tip: "Remove this event (a run that names it loses its deadline)", onclick: () => {
          doc.events.splice(i, 1);
          for (const r of doc.runs) for (const k of ["deadline_event", "expires_event"]) if (r[k] === e.id) delete r[k];
          redraw();
        } }, "Remove"))),
      h("div", { class: "cy-rl" }, mode,
        dated ? field("Date", h("input", { type: "date", value: e.date || "", "data-draft": `sched:ev:${e.id}:date`, tip: "The date (YYYY-MM-DD)", oninput: x => { e.date = x.target.value; touch(); } }), errs.filter(x => x.field === "date"))
          : dayChips(e, `ev:${e.id}`),
        field("at", time(e, "at", { "data-draft": `sched:ev:${e.id}:at`, tip: "The time, in the schedule's time zone" }), errs.filter(x => x.field === "at")),
        field("Lasts (min)", number(e, "duration_minutes", { "data-draft": `sched:ev:${e.id}:dur`, min: 0, max: 10080, step: 5, placeholder: "0", tip: "How long it lasts, in minutes (a band on the timeline); empty = a moment" }), errs.filter(x => x.field === "duration_minutes"))),
      errs.filter(x => !known.includes(x.field)).length ? h("ul", { class: "cy-errs" }, errs.filter(x => !known.includes(x.field)).map(x => h("li", null, x.text))) : null);
  };

  const est = doc.estimates || {};
  const estRow = p => {
    const inp = h("input", { type: "number", min: 0, max: 1440, step: 1, value: minutes(est[p]), placeholder: minutes((v.estimates[p] || {}).seconds), "data-draft": `sched:est:${p}`,
      tip: "Your estimate in minutes; empty = measured from past menus, else a first guess",
      oninput: e => { const x = e.target.value.trim(); doc.estimates ||= {}; if (x === "") delete doc.estimates[p]; else doc.estimates[p] = Math.round(Number(x) * 60); touch(); } });
    const errs = fieldErr(errors, `estimates.${p}`);
    return h("div", { class: "cy-est" }, h("span", { class: "cy-fl" }, v.phase_labels[p] || p), errs.length ? bad(true, inp) : inp,
      h("span", { class: "small muted" }, (v.estimates[p] || {}).label || ""),
      errs.map(e => h("span", { class: "cy-ferr" }, e.replace(/^[\w[\].]+:\s*/, ""))));
  };
  const general = errors.filter(e => !isPlaced(e));
  const n = errors.length;
  const tz = h("input", { type: "text", value: doc.timezone || "", list: "cy-tzlist", "data-draft": "sched:tz", tip: "The time zone of every time in this schedule (an IANA name such as America/New_York)",
    oninput: e => { doc.timezone = e.target.value; touch(); } });
  const note = h("input", { type: "text", value: (S.draft && S.draft.note) || "", placeholder: "What changed (optional)", "data-draft": "sched:note", maxlength: 500, tip: "A note kept with this version in the history",
    oninput: e => { touch(); S.draft.note = e.target.value; } });
  const body = h("div", { class: "cy-ed" },
    n ? h("div", { class: "banner error cy-ederr" }, h("div", { class: "grow" }, h("b", null, `${n} problem${n === 1 ? "" : "s"} — marked below.`),
      general.length ? h("ul", { class: "small" }, general.map(e => h("li", null, e))) : null)) : null,
    h("div", { class: "cy-top" },
      field("Time zone", tz, fieldErr(errors, "timezone")),
      field("You place it in (min)", number(doc, "place_minutes", { min: 0, max: 1440, placeholder: "15", "data-draft": "sched:place", tip: "How long you take to place an order once the cart is ready (shown on the timeline while autopilot is off)" }), fieldErr(errors, "place_minutes")),
      field("A menu is valid for (min)", number(doc, "menu_valid_minutes", { min: 5, max: 10080, placeholder: "—", "data-draft": "sched:valid", tip: "How long a ready menu stays usable before it expires (unless an expiry event comes first)" }), fieldErr(errors, "menu_valid_minutes"))),
    h("datalist", { id: "cy-tzlist" }, (v.timezones || []).map(z => h("option", { value: z }))),
    h("div", { class: "cy-sec" }, h("div", { class: "row spread" }, h("h4", null, "Menu runs"),
      h("button", { class: "btn sm", tip: "Add a run: when a menu is assembled", onclick: () => {
        const r = { id: uniqueId("menu", doc.runs.map(x => x.id)), name: "", days: v.days.slice(0, 5), at: "09:00", enabled: true };
        NEW.add(r); doc.runs.push(r); redraw();
      } }, "Add a run")),
      doc.runs.length ? doc.runs.map(runRow) : h("p", { class: "small muted" }, "No runs in this draft.")),
    h("div", { class: "cy-sec" }, h("div", { class: "row spread" }, h("h4", null, "Market events"),
      h("button", { class: "btn sm", tip: "Add a market event: an open, close, cut-off, catalogue update, holiday…", onclick: () => {
        const e = { id: uniqueId("event", doc.events.map(x => x.id)), name: "", kind: "close", days: v.days.slice(0, 5), at: "16:00" };
        NEW.add(e); doc.events.push(e); redraw();
      } }, "Add an event")),
      doc.events.length ? doc.events.map(evRow) : null),
    h("div", { class: "cy-sec" }, h("h4", null, "How long each step takes (minutes)"), h("div", { class: "cy-ests" }, (v.phases || []).map(estRow))),
    h("div", { class: "cy-sec" }, field("Notes", h("textarea", { rows: 2, "data-draft": "sched:notes", maxlength: 2000, tip: "Why this schedule — the robot reads it in SCHEDULE.md",
      oninput: e => { doc.notes = e.target.value; touch(); } }, doc.notes || ""), fieldErr(errors, "notes"))),
    h("div", { class: "row cy-edfoot" }, note,
      h("button", { class: "btn sm", tip: "Lay this draft out on the timeline above — nothing is saved", onclick: busy(async () => { touch(); await onPreview(); root.closest(".cy")?.querySelector(".cy-tlcard")?.scrollIntoView({ block: "nearest", behavior: "smooth" }); }) }, "Preview"),
      h("button", { class: "btn sm primary", tip: "Save the schedule (a new version; the previous ones stay in the history)", onclick: busy(async () => {
        touch();
        try {
          const r = await api(`businesses/${b.id}/schedule`, { method: "PUT", body: { doc: S.draft.doc, note: S.draft.note || "" } });
          toast(r.stored === "unchanged" ? "Unchanged — that is already the schedule" : "Saved", "success");
          await onSaved(r);
        } catch (e) {
          if (e.status !== 422) throw e;
          S.draft.errors = String(e.message || "").split("\n").filter(Boolean);
          editor(root, T, S, { b, onPreview, onSaved });
          root.querySelector(".cy-ederr")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      }) }, "Save"),
      h("button", { class: "btn sm ghost", tip: "Throw the draft away and show the saved schedule", onclick: () => { S.draft = null; S.preview = S.previewDoc = null; editor(root, T, S, { b, onPreview, onSaved }); root.dispatchEvent(new CustomEvent("cy-discard", { bubbles: true })); } }, "Discard")));
  const open = S.editOpen || !!S.draft || !v.doc;
  const det = h("details", { class: "cy-edd", open: open || null, ontoggle: e => { S.editOpen = e.target.open; } },
    h("summary", { tip: "Open the schedule's own editor: runs, market events, estimates" }, h("h3", { style: { display: "inline", margin: 0 } }, "Edit the schedule"),
      h("span", { class: "badge s-gold cy-dirty", hidden: S.draft ? null : true, title: "Changes not saved yet" }, "unsaved")),
    body);
  root.replaceChildren(det);
}
