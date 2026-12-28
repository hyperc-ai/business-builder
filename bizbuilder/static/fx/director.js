
import { Gfx, PALETTE } from "./gfx.js";
import { Sound, noteHz, grid, STEP_MS } from "./audio.js";
import * as C from "./chains.js";
import * as S from "./sense.js";
import { Ideas } from "./ideas.js";

const COL = { gold: PALETTE.gold, green: PALETTE.green, red: PALETTE.red, blue: PALETTE.blue, violet: PALETTE.violet, cyan: PALETTE.cyan };
const TONE_COL = { primary: PALETTE.gold, danger: PALETTE.red, on: PALETTE.green, off: PALETTE.blue, nav: PALETTE.blue, ghost: PALETTE.gold2 };
const CHAIN_COL = { answer: PALETTE.green, dismiss: PALETTE.blue, check: PALETTE.green, uncheck: PALETTE.blue, run: PALETTE.violet,
  money: PALETTE.gold, "robot.start": PALETTE.violet, "robot.done": PALETTE.violet, "collect.ok": PALETTE.cyan, "data.version": PALETTE.cyan };
const INTENSITY = { subtle: 0.55, normal: 1, max: 1.6 };
const CHAINING = new Set(["answer", "dismiss", "check", "uncheck", "run", "money", "confirm", "primary", "danger", "build",
  "flag.data.on", "flag.data.off", "flag.run.on", "flag.run.off", "switch.on", "switch.off"]);
const LIVE_FIT = new Set(["running", "grounding", "queued", "processing"]);
const URGE = 0.75;
const RISE = [0, 2, 4, 5, 7, 4];
const PF_REMIND = [2, 5, 10, 20, 30].map(m => m * 60000);
const PF_BEAT = 30000, PF_GONE = 3 * 60000, PF_SLEPT = 2 * 60000;
const pfFirst = (a, b) => (a.ok - b.ok) || (a.focused - b.focused) || (a.shown - b.shown) || ((a.used || 0) - (b.used || 0))
  || (a.tab < b.tab ? 1 : -1);
const PLACED_MS = 30000;
const rnd = (a, b) => a + Math.random() * (b - a);
const burstY = y => (y < 240 ? Math.min(window.innerHeight * 0.45, y + 170) : y - 90);

export class Director {
  constructor(settings, { onFail } = {}) {
    this.set = settings;
    this.onFail = onFail || (() => {});
    this.sound = new Sound();
    this.gfx = null;
    this.world = null;
    this.chains = [];
    this.waiters = [];
    this.recent = new Map();
    this.fitting = new Map();
    this.thinkSeen = new Map();
    this.thinkAt = new Map();
    this.scripts = new Map();
    this.minLag = null;
    this.lastId = 0;
    this.batch = [];
    this.offs = [];
    this.errors = [];
    this.id = Math.random().toString(36).slice(2);
    this.focusOwner = null;
    this.used = 0;
    this.pfTabs = new Map();
    this.pfBeat = 0;
    this.pfGap = 0;
    this.auras = new Map();
    this.ideas = new Ideas(this);
    this.dead = false;
  }

  start() {
    const G = fn => (...a) => this.guard(fn, ...a);
    this.offs.push(S.tapStream(G(ev => this._onStream(ev))));
    this.offs.push(S.watch({ onDirty: G(() => this._dirtySoon()), onToast: G((el, lvl) => this._onToast(el, lvl)), onModal: G((o, el) => this._onModal(o, el)) }));
    const press = G(e => this._onPress(e)), change = G(e => this._onChange(e)), unlock = G(() => this.unlock());
    document.addEventListener("click", press, { capture: true, passive: true });
    document.addEventListener("change", change, { capture: true, passive: true });
    for (const t of ["pointerdown", "keydown"]) window.addEventListener(t, unlock, { capture: true, passive: true });
    this.offs.push(() => {
      document.removeEventListener("click", press, { capture: true });
      document.removeEventListener("change", change, { capture: true });
      for (const t of ["pointerdown", "keydown"]) window.removeEventListener(t, unlock, { capture: true });
    });
    if (typeof BroadcastChannel === "function") {
      const bc = this.bc = new BroadcastChannel("hcb-fx:" + location.pathname);
      const claim = () => { if (!document.hidden) { this.focusOwner = this.id; this.used = Date.now(); bc.postMessage({ focus: this.id, ...this._me() }); } };
      let left = false;
      bc.onmessage = G(({ data }) => {
        if (!data) return;
        const from = data.tab || data.who || data.focus || data.hidden;
        if (data.bye) this.pfTabs.delete(data.bye);
        else if (from) this.pfTabs.set(from, performance.now());
        if (data.focus) this.focusOwner = data.focus;
        if (data.hidden && this.focusOwner === data.hidden) this.focusOwner = null;
        if (data.who) bc.postMessage({ ...this._me(), seen: this._pfKnown(data.ids) });
        const roll = this.pfRoll && this.pfRoll.tabs;
        if (roll && data.tab) { roll.set(data.tab, data); if (Array.isArray(data.seen)) this._pfOld(data.seen); }
        if (roll && data.bye) roll.delete(data.bye);
        if (Array.isArray(data.pf)) this._pfHeard(data.pf, data.step);
      });
      const vis = () => {
        if (!document.hidden) { if (document.hasFocus()) claim(); return; }
        if (!left) bc.postMessage({ hidden: this.id, ...this._me() });
      };
      const bye = () => { left = true; bc.postMessage({ bye: this.id, hidden: this.id }); };
      const back = e => { if (e.persisted) { left = false; bc.postMessage({ who: this.id }); } };
      window.addEventListener("focus", claim);
      document.addEventListener("visibilitychange", vis);
      window.addEventListener("pagehide", bye, { passive: true });
      window.addEventListener("pageshow", back, { passive: true });
      claim();
      bc.postMessage({ who: this.id });
      this.offs.push(() => {
        window.removeEventListener("focus", claim); document.removeEventListener("visibilitychange", vis);
        window.removeEventListener("pagehide", bye); window.removeEventListener("pageshow", back);
        bc.postMessage({ bye: this.id }); bc.close(); this.bc = null;
      });
    }
    this.world = S.read();
    this.tick = setInterval(G(() => this._tick()), 50);
    this.offs.push(() => clearInterval(this.tick));
  }

  stop() {
    this.dead = true;
    for (const f of this.offs.splice(0)) { try { f(); } catch {  } }
    for (const a of this.auras.values()) a.stop();
    this.auras.clear();
    if (this.gfx) { this.gfx.clear(); this.gfx.canvas.remove(); this.gfx.ok = false; this.gfx = null; }
    if (this.sound.ctx) { this.sound.allPadsOff(0.2); const c = this.sound.ctx; setTimeout(() => c.close().catch(() => {}), 400); this.sound.ctx = null; }
  }

  guard(fn, ...a) {
    if (this.dead) return undefined;
    try { return fn(...a); }
    catch (e) {
      console.warn("[effects]", e);
      const now = Date.now();
      this.errors = this.errors.filter(t => now - t < 60000);
      this.errors.push(now);
      if (this.errors.length > 12) { this.onFail(e); }
      return undefined;
    }
  }

  unlock() { if (this.set.sound) this.sound.unlock(); this.sound.setVolume(this.set.volume); this.sound.setMuted(!this.set.sound); }

  apply() {
    this.sound.setVolume(this.set.volume);
    this.sound.setMuted(!this.set.sound);
    if (!this.set.music) this.sound.allPadsOff(0.8);
    if (!this.set.visuals && this.gfx) this.gfx.clear();
  }

  k() { return INTENSITY[this.set.intensity] || 1; }
  vis() {
    if (!this.set.visuals || document.hidden || document.documentElement.classList.contains("calm")) return false;
    if (!this.gfx) { try { this.gfx = new Gfx({ max: (navigator.deviceMemory || 8) < 4 ? 7000 : 20000 }); } catch (e) { console.warn("[effects] no WebGL", e); this.gfx = { ok: false }; } }
    return !!this.gfx.ok;
  }
  aud() { return this.set.sound && this.sound.ready && !document.hidden; }
  leader() { return !document.hidden && (document.hasFocus() || this.focusOwner === this.id || this.focusOwner === null); }
  amb() { return this.aud() && this.set.music && this.leader(); }
  g() { return this.gfx; }

  when(interactive) {
    const now = performance.now();
    if (!this.aud()) return now;
    const lead = this.sound.lead();
    return now + (interactive ? Math.min(lead, 45) : lead);
  }
  pan(x) { return Math.max(-0.8, Math.min(0.8, (x / Math.max(1, window.innerWidth)) * 1.6 - 0.8)); }
  rate(key, ms) {
    const now = performance.now(), t = this.recent.get(key) || 0;
    if (now - t < ms) return false;
    this.recent.set(key, now);
    if (this.recent.size > 400) for (const [k, v] of this.recent) if (now - v > 30000) this.recent.delete(k);
    return true;
  }

  _onPress(e) {
    if (e.button && e.button !== 0) return;
    const d = S.describe(e.target);
    if (!d || d.fx || d.tag === "input") return;
    this._press(d, e);
  }

  _onChange(e) {
    const t = e.target;
    if (!t || t.type !== "checkbox") return;
    const d = S.describe(t);
    if (d && !d.fx) this._press(d, e);
  }

  _press(d, e) {
    const c = C.classify(d);
    if (!c) return;
    if (c.placed) this.placedAt = performance.now();
    const el = d.el;
    let x = e.clientX, y = e.clientY;
    if (!(e.detail > 0) || (!x && !y) || e.type === "change") { const p = S.center(el); x = p.x; y = p.y; }
    const at = this.when(true), k = this.k(), size = c.size || 1, col = TONE_COL[c.tone] || PALETTE.gold2;
    if (this.vis()) {
      const g = this.g();
      g.burst(x, y, { at, count: Math.round(12 * k * size + 4), color: col, colors: [col, PALETTE.white], speed: 170 + 150 * size,
        size: 2.1, flashSize: 10 + 12 * size, life: 480, grav: 180 });
      if (size >= 0.8) g.ring(x, y, { at, color: col, from: 4, to: 22 + 26 * size, life: 420, alpha: 0.7 });
      if (c.kind === "answer" || c.kind === "check") {
        const card = el.closest("details.task");
        if (card) g.frame(card.getBoundingClientRect(), { at, color: PALETTE.green, life: 900, glow: 12 });
        g.glints({ left: x - 40, top: y - 24, width: 80, height: 48 }, { at, count: 8 * k, color: PALETTE.green });
      }
      if (c.tone === "on" && (c.kind.startsWith("flag") || c.kind.startsWith("switch"))) g.burst(x, y, { at: at + 40, count: 10 * k, color: PALETTE.green, speed: 260, flash: false, stretch: 2 });
      this._pendingAura(el);
    }
    if (this.aud()) {
      const s = this.sound, p = this.pan(x);
      s.click(at, { kind: c.tone, pan: p });
      if (c.kind === "answer") { s.bell(at + 20, noteHz(12), { pan: p, gain: 0.07, decay: 1.1 }); s.pluck(at + STEP_MS * 0.5, noteHz(14), { pan: p, gain: 0.06, bus: "fx", prio: 1 }); }
      if (c.kind === "check") { s.pluck(at, noteHz(9), { pan: p, gain: 0.08, bus: "fx", prio: 2 }); s.pluck(at + STEP_MS * 0.5, noteHz(12), { pan: p, gain: 0.07, bus: "fx", prio: 2 }); }
      if (c.kind === "uncheck") s.pluck(at, noteHz(5), { pan: p, gain: 0.06, bus: "fx", prio: 2 });
    }
    if (!CHAINING.has(c.kind)) return;
    const bid = S.bizOf(el);
    const ch = this._chain(bid, { x, y }, c.kind, CHAIN_COL[c.kind] || col);
    ch.tid = c.tid || null;
    C.predict(c.kind).forEach((p, i) => this._wait(ch, { ...p, bid }, at + 70 + i * 120));
  }

  _pendingAura(el) {
    if (!el || !el.classList) return;
    setTimeout(() => this.guard(() => {
      if (!el.isConnected || !el.classList.contains("pending") || !this.vis()) return;
      this.g().aura(() => (el.isConnected && el.classList.contains("pending") ? el : null), { kind: "motes", color: PALETTE.gold2, rate: 26 * this.k(), linger: 0 });
    }), 60);
  }

  _chain(bid, pos, kind, color) {
    const now = performance.now();
    const ch = { bid, pos, kind, color: color || PALETTE.gold, hops: 0, until: now + 9000, base: bid ? C.stepFor(bid) % 5 : 0 };
    this.chains.push(ch);
    if (this.chains.length > 16) this.chains.shift();
    return ch;
  }

  _findChain(e) {
    const now = performance.now();
    for (let i = this.chains.length - 1; i >= 0; i--) {
      const ch = this.chains[i];
      if (ch.until > now && C.belongs(ch.bid, e) && (e.bid || ch.bid === null || now - ch.last < 4000 || !ch.last)) return ch;
    }
    return null;
  }

  _wait(ch, target, launchAt) {
    const el = S.locate(target);
    if (!el) return;
    const to = S.center(el);
    if (Math.hypot(to.x - ch.pos.x, to.y - ch.pos.y) < 30) return;
    const w = { ch, target, sig0: S.sig(el), until: performance.now() + 8000, arrive: launchAt + 320, changed: 0, effect: null, aura: null };
    if (this.vis()) {
      w.arrive = this.g().comet(ch.pos, to, { at: launchAt, color: ch.color, size: 3.6, arc: 0.25 });
      const g = this.g();
      setTimeout(() => this.guard(() => {
        if (w.done || !this.vis()) return;
        w.aura = g.aura(() => S.locate(target), { kind: "motes", color: ch.color, rate: 22 * this.k(), linger: 0 });
      }), Math.max(0, w.arrive - performance.now()));
    }
    if (this.aud()) this.sound.whoosh(launchAt, w.arrive - launchAt, { pan: this.pan(ch.pos.x), toPan: this.pan(to.x), gain: 0.16 });
    this.waiters.push(w);
  }

  _checkWaiters(effects = null) {
    if (!this.waiters.length) return;
    const now = performance.now();
    for (const w of this.waiters) {
      if (w.done) continue;
      if (!w.changed && effects) {
        const el = S.locate(w.target);
        const match = effects.find(e => !e.consumed && e.scope === w.target.scope && (!w.target.bid || !e.bid || e.bid === w.target.bid)
          && (w.target.scope !== "tab" || (e.tab || "") === (w.target.tab || e.tab)));
        if (match) { match.consumed = true; w.effect = match; w.changed = now; }
        else if (el && S.sig(el) !== w.sig0) w.changed = now;
        if (w.changed) this._detonate(w, Math.max(this.when(true), w.arrive));
      }
      if (!w.done && now > w.until) this._fizzle(w);
    }
    this.waiters = this.waiters.filter(w => !w.done);
  }

  _detonate(w, at) {
    w.done = true;
    if (w.aura) w.aura.stop();
    const el = S.locate(w.effect || w.target);
    if (!el) return;
    const ch = w.ch;
    ch.hops++;
    ch.pos = S.center(el);
    ch.last = performance.now();
    ch.until = Math.max(ch.until, ch.last + 6000);
    this._look(w.effect || { kind: ch.kind === "answer" || ch.kind === "check" || ch.kind === "dismiss" ? "question.solved" : "value.up", scope: w.target.scope }, el, at, ch);
  }

  _fizzle(w) {
    w.done = true;
    if (w.aura) w.aura.stop();
    const el = S.locate(w.target);
    if (el && this.vis()) { const p = S.center(el); this.g().burst(p.x, p.y, { count: 5, color: PALETTE.blue, speed: 60, size: 1.4, flash: false, grav: -30, life: 500 }); }
  }

  _react(effects) {
    const now = performance.now();
    const pressed = new Set(this.chains.filter(ch => ch.until > now && ch.bid && CHAINING.has(ch.kind)).map(ch => ch.bid));
    const rank = e => (e.kind === "portfolio.ready" || (e.bid && pressed.has(e.bid)) ? 0 : !e.bid ? 1 : 2);
    effects = effects.filter(e => !e.consumed && this.rate(`${e.kind}|${e.scope}|${e.bid || ""}|${e.key || ""}`, 700))
      .sort((a, b) => rank(a) - rank(b) || a.depth - b.depth).slice(0, 10)
      .sort((a, b) => a.depth - b.depth);
    if (!effects.length) return;
    const groups = new Map();
    for (const e of effects) {
      let ch = this._findChain(e);
      if (!ch) {
        const el = S.locate(e);
        if (!el) continue;
        ch = this._chain(e.bid || null, S.center(el), "react", COL[(C.LOOKS[e.kind] || {}).color] || PALETTE.gold);
        ch.fresh = true;
      }
      if (!groups.has(ch)) groups.set(ch, []);
      groups.get(ch).push(e);
    }
    for (const [ch, list] of groups) this._play(ch, list);
  }

  _play(ch, list) {
    const lv = C.levels(list);
    let t = this.when(false);
    let src = [ch.pos];
    for (let li = 0; li < lv.length; li++) {
      const next = [];
      let end = t;
      for (const e of lv[li]) {
        const el = S.locate(e);
        if (!el) continue;
        const to = S.center(el);
        const from = src.reduce((a, b) => (Math.hypot(b.x - to.x, b.y - to.y) < Math.hypot(a.x - to.x, a.y - to.y) ? b : a));
        const dist = Math.hypot(to.x - from.x, to.y - from.y);
        let arrive = t;
        if (dist > 30 && !(ch.fresh && li === 0)) {
          arrive = this.vis() ? this.g().comet(from, to, { at: t, color: ch.color, size: 3.4 }) : t + Math.min(700, Math.max(180, dist * 0.55));
          if (this.aud()) this.sound.whoosh(t, arrive - t, { pan: this.pan(from.x), toPan: this.pan(to.x), gain: 0.13 });
        }
        this._look(e, el, arrive, ch);
        next.push(to);
        end = Math.max(end, arrive);
      }
      if (next.length) { src = next; ch.hops++; ch.pos = next[next.length - 1]; }
      t = end + 50;
    }
    ch.fresh = false;
    ch.last = performance.now();
    ch.until = Math.max(ch.until, ch.last + 6000);
  }

  _look(e, el, at, ch) {
    const L = C.LOOKS[e.kind] || C.LOOKS["value.up"];
    const { x, y, r } = S.center(el);
    const p = this.pan(x), k = this.k(), col = COL[L.color] || PALETTE.gold;
    const step = (ch ? ch.base + ch.hops : 0);
    const vis = this.vis(), aud = this.aud(), s = this.sound, g = this.g();
    switch (L.look) {
      case "complete":
        if (vis) {
          g.frame(r, { at, color: PALETTE.green, life: 1100, glow: 16 });
          g.burst(x, y, { at, count: 46 * k, colors: [PALETTE.green, PALETTE.white, PALETTE.gold2], speed: 380, z3d: true });
          g.confetti(x, r.top + 6, { at, count: 34 * k });
        }
        break;
      case "coins": {
        const wgt = C.moneyWeight(e.mag, e.base);
        const times = vis ? g.coins(x, y, { at, count: Math.round(wgt.coins * k) }) : Array.from({ length: Math.min(6, wgt.coins) }, (_, i) => at + i * 28);
        if (vis) g.frame(r, { at, color: PALETTE.gold, life: 900 });
        if (aud) s.coins(times, { pan: p });
        if (wgt.big) this._firework(x, burstY(y), at + 380, { colors: [PALETTE.gold2, PALETTE.gold, PALETTE.green], pan: p });
        return;
      }
      case "firework":
        this._firework(x, burstY(y), at, { colors: [col, PALETTE.gold2, PALETTE.white], pan: p, sound: L.sound, step });
        if (vis) { g.frame(r, { at, color: col, life: 1200, glow: 18 }); g.confetti(x, y, { at: at + 520, count: 50 * k }); }
        return;
      case "ring":
        if (vis) { g.ring(x, y, { at, color: col, from: 6, to: 26 + Math.max(r.width, r.height) * 0.7, life: 700 }); g.frame(r, { at, color: col, life: 800 }); g.glints(r, { at, count: 5 * k, color: col }); }
        break;
      case "fizz":
        if (vis) g.burst(x, y, { at, count: 12 * k, color: col, speed: 110, grav: 60, size: 1.8, flash: false, life: 600 });
        break;
      case "alarm":
        if (vis) { g.frame(r, { at, color: PALETTE.red, life: 1100, glow: 12 }); g.burst(x, y, { at, count: 14 * k, color: PALETTE.red, speed: 170, flash: false }); }
        break;
      case "glints":
        if (vis) { g.glints(r, { at, count: 10 * k, color: col }); g.frame(r, { at, color: col, life: 700, glow: 8, alpha: 0.6 }); }
        break;
      case "sweep":
        if (vis) { g.sweep(r, { at, color: col, dur: 460, count: 30 * k }); g.glints(r, { at: at + 200, count: 6 * k, color: col }); }
        break;
      default:
        if (vis) { g.frame(r, { at, color: col, life: 750, glow: 10 }); g.burst(x, y, { at, count: 26 * k, color: col, colors: [col, PALETTE.white], speed: 300, flashSize: 18 }); }
    }
    if (aud) this._sfx(L.sound, at, { pan: p, step, bid: e.bid });
  }

  _firework(x, y, at, { colors, pan = 0, sound = "firework", step = 0 } = {}) {
    const rise = 520;
    let fw;
    if (this.vis()) fw = this.g().firework(x, y, { at, rise, colors, count: 150 * this.k(), fromY: Math.min(window.innerHeight, y + 320) });
    else fw = { burstAt: at + rise, crackles: Array.from({ length: 14 }, () => ({ t: at + rise + rnd(380, 1000) })).sort((a, b) => a.t - b.t) };
    if (this.aud()) {
      this.sound.firework(fw.burstAt, fw.crackles, { pan, rise, riseFrom: at });
      if (sound === "fanfare") [0, 2, 4, 7].forEach((d, i) => this.sound.bell(at + i * STEP_MS, noteHz(step + 5 + d), { pan, gain: 0.08, decay: 1.3 }));
      if (sound === "fitdone") { this.sound.bell(fw.burstAt, noteHz(step + 5), { pan, gain: 0.08 }); this.sound.bell(fw.burstAt + STEP_MS, noteHz(step + 9), { pan, gain: 0.07 }); }
    }
    return fw;
  }

  _sfx(name, at, { pan = 0, step = 0, bid = null } = {}) {
    const s = this.sound;
    const m = bid ? C.stepFor(bid) : 0;
    switch (name) {
      case "hop": s.hop(at, step, { pan }); break;
      case "bell": s.bell(at, noteHz(step + 10), { pan, gain: 0.11 }); s.hop(at + STEP_MS, step + 2, { pan }); break;
      case "ask": s.pluck(at, noteHz(m + 7), { pan, gain: 0.08, bus: "fx", prio: 1 }); s.pluck(at + STEP_MS, noteHz(m + 9), { pan, gain: 0.07, bus: "fx", prio: 1 }); break;
      case "fit": s.bell(at, noteHz(m), { pan, gain: 0.06, decay: 2.2, bus: "amb" }); break;
      case "fail": s.pluck(at, noteHz(step - 3), { pan, gain: 0.1, bright: 900, decay: 0.5, bus: "fx", prio: 1 }); s.pluck(at + STEP_MS, noteHz(step - 6), { pan, gain: 0.09, bright: 700, decay: 0.6, bus: "fx", prio: 1 }); break;
      case "down": s.pluck(at, noteHz(step + 3), { pan, gain: 0.07, bus: "fx", decay: 0.4 }); s.pluck(at + STEP_MS, noteHz(step + 1), { pan, gain: 0.06, bus: "fx", decay: 0.5 }); break;
      case "on": s.click(at, { kind: "on", pan }); break;
      case "off": s.click(at, { kind: "off", pan, gain: 0.7 }); break;
      case "wake": [0, 2, 4].forEach((d, i) => s.pluck(at + i * STEP_MS * 0.5, noteHz(m + 5 + d), { pan, gain: 0.06, bus: "amb", prio: 1 })); break;
      case "rest": s.pluck(at, noteHz(m + 9), { pan, gain: 0.05, bus: "amb" }); s.pluck(at + STEP_MS, noteHz(m + 7), { pan, gain: 0.045, bus: "amb" }); break;
      case "data": [0, 2, 4].forEach((d, i) => s.pluck(at + i * STEP_MS * 0.5, noteHz(m + 10 + d), { pan, gain: 0.05, decay: 0.25, bus: "amb", prio: 1 })); break;
      case "chime": s.bell(at, noteHz(step + 12), { pan, gain: 0.07, decay: 1 }); break;
      case "tick": s.click(at, { kind: "ghost", pan, gain: 0.6 }); break;
      case "none": break;
      default: s.hop(at, step, { pan });
    }
  }

  _dirtySoon() {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => this.guard(() => {
      this.raf = 0;
      const next = S.read();
      const effects = C.diff(this.world, next, { placed: performance.now() - (this.placedAt || -1e9) < PLACED_MS });
      this.world = next;
      this._checkWaiters(effects);
      this._react(effects);
    }));
  }

  _onToast(el, level) {
    if (!S.visible(el)) return;
    const now = performance.now();
    const money = this.chains.some(ch => ch.kind === "money" && ch.until > now);
    if (level === "error") {
      for (const w of this.waiters) if (!w.done && performance.now() - w.until > -9000) this._fizzle(w);
      this._look({ kind: "toast.error", scope: "toast" }, el, this.when(true), null);
      return;
    }
    if (level === "success" && money) {
      const { x, y } = S.center(el);
      this._firework(x, Math.max(80, y - 140), this.when(true), { colors: [PALETTE.gold2, PALETTE.green, PALETTE.gold], pan: this.pan(x) });
      for (const ch of this.chains) if (ch.kind === "money") ch.kind = "money.done";
    }
    this._look({ kind: level === "success" ? "toast.success" : "toast.info", scope: "toast" }, el, this.when(true), null);
  }

  _onModal(open, el) {
    if (!open) { if (this.aud()) this.sound.whoosh(this.when(true), 180, { gain: 0.06 }); return; }
    if (!el) return;
    const at = this.when(true);
    if (this.vis()) this.g().frame(el.getBoundingClientRect(), { at, color: PALETTE.gold, life: 650, glow: 18, alpha: 0.5, radius: 14 });
    if (this.aud()) this.sound.whoosh(at - 40, 220, { gain: 0.1, up: true });
  }

  _onStream(ev) {
    if (!ev || typeof ev !== "object") return;
    if (C.isNum(ev.id)) { if (ev.id <= this.lastId) return; this.lastId = ev.id; }
    if (C.isNum(ev.ts)) {
      const lag = Date.now() / 1000 - ev.ts;
      this.minLag = this.minLag === null ? lag : Math.min(lag, this.minLag + 0.002);
      if (lag - this.minLag > 8) return;
    }
    this.batch.push(ev);
    if (!this.batchTimer) this.batchTimer = setTimeout(() => this.guard(() => this._flush()), 25);
  }

  _flush() {
    const evs = this.batch.splice(0);
    this.batchTimer = 0;
    if (document.hidden || !evs.length) return;
    const offs = C.spread(evs, 460), base = this.when(false);
    evs.forEach((ev, i) => { const c = C.cue(ev, this.scripts); if (c) this._cue(c, base + offs[i]); });
    if (this.scripts.size > 300) this.scripts.clear();
  }

  _cue(c, at) {
    const now = performance.now(), mark = S.markOf(c.bid), vis = this.vis() && !!mark;
    const P = mark ? S.center(mark) : null, pan = P ? this.pan(P.x) : C.panFor(c.bid || c.run || ""), s = this.sound, g = this.g();
    const m = c.bid ? C.stepFor(c.bid) : 0, k = this.k();
    switch (c.cue) {
      case "think": {
        if (c.bid) this.thinkSeen.set(c.bid, now);
        const t = grid(at);
        if (t - (this.thinkAt.get(c.run) || -1e9) < 120) return;
        this.thinkAt.set(c.run, t);
        if (this.thinkAt.size > 200) this.thinkAt.clear();
        if (this.amb() && this.leader()) s.think(t, C.voiceFor(c.run), c.kind, { pan });
        if (vis) g.burst(P.x, P.y, { at: t, count: Math.max(2, Math.round(4 * k)), color: c.kind === "command" ? PALETTE.cyan : PALETTE.violet, speed: 70, size: 1.6, grav: -40, flash: false, life: 650, stretch: 0.4 });
        return;
      }
      case "robot.start": {
        if (vis) { g.ring(P.x, P.y, { at, color: PALETTE.violet, to: 46, life: 650 }); g.glints(P.r, { at, count: 6 * k, color: PALETTE.violet }); }
        if (this.aud() && this.leader()) this._sfx("wake", at, { pan, bid: c.bid });
        if (P) this._chain(c.bid, { x: P.x, y: P.y }, "robot.start", PALETTE.violet);
        return;
      }
      case "robot.done": {
        if (vis) { g.burst(P.x, P.y, { at, count: 18 * k, colors: [PALETTE.violet, PALETTE.white], speed: 220 }); g.ring(P.x, P.y, { at, color: PALETTE.violet, to: 40 }); }
        if (this.aud() && this.leader()) this._sfx("rest", at, { pan, bid: c.bid });
        if (P) this._chain(c.bid, { x: P.x, y: P.y }, "robot.done", PALETTE.violet);
        return;
      }
      case "robot.fail": case "robot.stop": {
        if (vis) g.burst(P.x, P.y, { at, count: 10 * k, color: c.cue === "robot.fail" ? PALETTE.red : PALETTE.blue, speed: 100, flash: false, grav: 40 });
        if (this.aud() && this.leader() && c.cue === "robot.fail") this._sfx("fail", at, { pan, step: m });
        return;
      }
      case "collect.start": {
        const t = grid(at);
        if (vis) g.ring(P.x, P.y, { at: t, color: PALETTE.cyan, from: 4, to: 24, life: 500, alpha: 0.6 });
        if (this.amb()) s.pluck(t, noteHz(m + 10), { pan, gain: 0.035, decay: 0.2, bright: 6000 });
        return;
      }
      case "collect.ok": {
        const t = grid(at);
        const item = c.bid && S.locate({ scope: "sb", bid: c.bid });
        if (this.vis() && item) g.sweep(item.getBoundingClientRect(), { at: t, color: PALETTE.cyan, dur: 520, count: 34 * k });
        if (this.amb()) this._sfx("data", t, { pan, bid: c.bid });
        if (P) this._chain(c.bid, { x: P.x, y: P.y }, "collect.ok", PALETTE.cyan);
        return;
      }
      case "collect.fail": case "monitor.fail": {
        if (!this.rate("cfail:" + c.bid, 4000)) return;
        if (vis) g.burst(P.x, P.y, { at, count: 6, color: PALETTE.red, speed: 80, flash: false });
        if (this.amb()) s.pluck(grid(at), noteHz(m - 2), { pan, gain: 0.05, bright: 800, decay: 0.45 });
        return;
      }
      case "monitor.ok": {
        if (this.amb() && this.rate("mon:" + c.bid, 1500)) s.pluck(grid(at), noteHz(m + 12), { pan, gain: 0.025, decay: 0.15, bright: 7000 });
        return;
      }
      case "data.version": {
        const item = c.bid && S.locate({ scope: "sb", bid: c.bid });
        if (this.vis() && item) g.glints(item.getBoundingClientRect(), { at, count: 14 * k, colors: [PALETTE.cyan, PALETTE.white] });
        if (this.aud() && this.leader()) [0, 2, 4, 7].forEach((d, i) => s.pluck(grid(at) + i * STEP_MS * 0.5, noteHz(m + 7 + d), { pan, gain: 0.06, bus: "fx", prio: 1 }));
        if (P) this._chain(c.bid, { x: P.x, y: P.y }, "data.version", PALETTE.cyan);
        return;
      }
      case "fit.beat": {
        if (c.bid) this.fitting.set(c.bid, now + 50000);
        if (!this.rate("fitbeat:" + c.bid, 6000)) return;
        const t = grid(at, 4);
        if (vis) g.ring(P.x, P.y, { at: t, color: PALETTE.blue, from: 8, to: 40, life: 900, alpha: 0.7 });
        return;
      }
      case "turn.done": {
        if (this.amb() && this.rate("turn:" + c.run, 800)) s.pluck(grid(at), noteHz(C.voiceFor(c.run) + 12), { pan, gain: 0.03, decay: 0.3, bright: 5000 });
        return;
      }
      case "error": {
        if (!this.rate("err:" + (c.bid || ""), 6000)) return;
        if (vis) g.burst(P.x, P.y, { at, count: 6, color: PALETTE.red, speed: 90, flash: false });
        if (this.amb()) s.pluck(at, noteHz(m - 5), { pan, gain: 0.04, bright: 700, decay: 0.5 });
        return;
      }
      case "steer": {
        if (this.aud() && this.leader()) s.whoosh(at, 260, { pan, gain: 0.08, up: true });
        return;
      }
      default:
    }
  }

  _tick() {
    if (!this.raf) this._checkWaiters();
    const now = performance.now();
    this._pfCheck(now);
    this.ideas.tick(now);
    for (const [b, t] of this.fitting) if (t < now) this.fitting.delete(b);
    this._auras();
    this._music(now);
  }

  _pfCheck(now) {
    if (now - (this.pfAt || 0) < 1000) return;
    this.pfGap = now - (this.pfAt || now);
    this.pfAt = now;
    if (this.bc && now - this.pfBeat >= PF_BEAT) { this.pfBeat = now; this.bc.postMessage(this._me()); }
    const ids = S.readyPortfolios();
    if (ids === null) return;
    if (!this.pfSeen) { this.pfSeen = new Set(ids); this.pfStep = 0; this.pfNext = ids.length ? now + PF_REMIND[0] : 0; return; }
    const fresh = ids.filter(i => !this.pfSeen.has(i));
    for (const i of ids) this.pfSeen.add(i);
    if (this.pfSeen.size > 500) this.pfSeen = new Set(ids);
    const w = this.pfWant;
    if (w && !(w.ids = w.ids.filter(i => ids.includes(i))).length) this.pfWant = this.pfRoll = null;
    if (!ids.length) { this.pfNext = 0; this.pfStep = 0; return; }
    if (fresh.length) {
      this.pfStep = 0; this.pfNext = now + PF_REMIND[0];
      this.pfWant = { ids: [...(w && w.fresh ? w.ids : []), ...fresh], fresh: true };
    } else if (!this.pfNext) {
      this.pfStep = 0; this.pfNext = now + PF_REMIND[0];
    } else if (now >= this.pfNext) {
      this.pfStep++; this.pfNext = now + PF_REMIND[Math.min(this.pfStep, PF_REMIND.length - 1)];
      if (!this.pfWant) this.pfWant = { ids, fresh: false };
    }
    if (this.pfWant && this._pfMine(now)) this._pfRing();
  }

  _me() {
    return { tab: this.id, ok: !!(this.set.sound && this.sound.ready), focused: document.hasFocus(), shown: !document.hidden, used: this.used };
  }

  _pfMine(now) {
    const me = this._me();
    if (!this.bc || (me.ok && me.focused) || (!this._pfOthers(now) && this.pfGap < PF_SLEPT)) return true;
    const r = this.pfRoll;
    if (!r || (!r.tabs && now >= r.at)) {
      this.pfRoll = { at: now, tabs: new Map() };
      this.bc.postMessage({ who: this.id, ids: this.pfWant.fresh ? this.pfWant.ids : [] });
      return false;
    }
    if (!r.tabs || now - r.at < 900) return false;
    if ([...r.tabs.values()].every(t => pfFirst(me, t) > 0)) return true;
    this.pfRoll = { at: now + 15000, tabs: null };
    return false;
  }

  _pfOthers(now) {
    for (const [tab, at] of this.pfTabs) if (now - at > PF_GONE) this.pfTabs.delete(tab);
    return this.pfTabs.size;
  }

  _pfRing() {
    const { ids, fresh } = this.pfWant;
    this.pfWant = this.pfRoll = null;
    if (this.bc) this.bc.postMessage({ pf: ids, step: this.pfStep });
    if (!this.set.sound || !this.sound.ready || (!fresh && this.amb())) return;
    this.sound.portfolioReady(performance.now() + this.sound.lead() + 20, { twice: fresh, gain: fresh ? 1 : 0.7 });
  }

  _pfKnown(ids) {
    const w = this.pfWant && this.pfWant.fresh ? this.pfWant.ids : [];
    return Array.isArray(ids) && this.pfSeen ? ids.map(String).filter(i => this.pfSeen.has(i) && !w.includes(i)) : [];
  }

  _pfOld(ids) {
    const w = this.pfWant;
    if (!w || !w.fresh || !ids.length) return;
    ids = ids.map(String);
    if (!(w.ids = w.ids.filter(i => !ids.includes(i))).length) this.pfWant = this.pfRoll = null;
  }

  _pfHeard(ids, step) {
    ids = ids.map(String);
    if (this.pfSeen) for (const i of ids) this.pfSeen.add(i);
    const w = this.pfWant;
    if (w && (!w.fresh || !(w.ids = w.ids.filter(i => !ids.includes(i))).length)) this.pfWant = this.pfRoll = null;
    if (C.isNum(step)) { this.pfStep = step; this.pfNext = performance.now() + PF_REMIND[Math.min(step, PF_REMIND.length - 1)]; }
  }

  _auras() {
    const W = this.world || { sb: {} };
    const want = new Set();
    if (this.vis() && !document.documentElement.classList.contains("still")) {
      for (const [id, b] of Object.entries(W.sb)) if (b.work) want.add(id);
    }
    for (const [id, a] of this.auras) if (!want.has(id)) { a.stop(); this.auras.delete(id); }
    for (const id of want) if (!this.auras.has(id)) {
      this.auras.set(id, this.g().aura(() => S.markOf(id), { kind: "motes", color: PALETTE.violet, rate: 5 * this.k(), linger: 1500 }));
    }
  }

  _music(now) {
    if (!this.amb()) { if (this.sound.pads.size) this.sound.allPadsOff(1.2); this.n = 0; return; }
    const lead = this.sound.lead(), from = now + lead, to = from + 170;
    let n = Math.max(Math.ceil(from / STEP_MS), this.n || 0);
    const W = this.world || { sb: {} }, k = this.k();
    const markets = Object.entries(W.sb);
    const fitting = new Set(markets.filter(([id, b]) => LIVE_FIT.has(b.fit) || (this.fitting.get(id) || 0) > now).map(([id]) => id));
    const waiting = new Set(markets.filter(([, b]) => b.ready > 0).map(([id]) => id));
    const s = this.sound;
    const want = new Map();
    for (const id of waiting) want.set("urge:" + id, () => s.padOn("urge:" + id, C.stepFor(id) - 5, { pan: C.panFor(id) * 0.8, gain: URGE }));
    for (const id of fitting) want.set("calm:" + id, () => s.calmOn("calm:" + id, C.stepFor(id) % 5, { pan: C.panFor(id) * 0.7, beatAt: s.at(grid(from, 4)) }));
    if (fitting.size) want.set("drone", () => s.droneOn("drone"));
    for (const [key, on] of want) if (!s.pads.has(key)) on();
    for (const key of [...s.pads.keys()]) if (!want.has(key)) s.padOff(key, key.startsWith("urge:") ? 1.6 : 3.5);
    const vis = this.vis() && !document.documentElement.classList.contains("still");
    for (; n * STEP_MS <= to; n++) {
      const t = n * STEP_MS;
      for (const [id, b] of markets) {
        const st = C.stepFor(id), ph = C.hash("ph" + id) % 16, pan = C.panFor(id);
        let hit = null;
        if (waiting.has(id) && (n + ph) % 8 === 0) {
          s.pluck(t, noteHz(st + 5 + ((n >> 3) % 2 ? 2 : 0)), { pan, gain: 0.045 * URGE, decay: 0.9, bright: 2600, send: 0.4 });
          hit = { color: PALETTE.gold, ring: true, at: "portfolio" };
        } else if (fitting.has(id) && (n + ph) % 32 === 4) {
          s.glass(t, noteHz((st % 5) + 5 + RISE[Math.floor((n + ph) / 32) % RISE.length]), { pan: pan * 0.8 });
          hit = { color: PALETTE.blue, ring: true, calm: true };
        } else if (b.data && !b.work && Math.random() < 0.075 * k) {
          s.pluck(t, noteHz(st + 10 + (Math.random() < 0.3 ? 2 : 0)), { pan, gain: 0.03, decay: 0.22, bright: 7000, send: 0.3 });
          hit = { color: PALETTE.cyan };
        } else if (b.work && (n + ph) % 16 === 0 && now - (this.thinkSeen.get(id) || 0) > 3000) {
          s.think(t, C.hash(id) % 5, "reasoning", { pan, gain: 0.7 });
          hit = { color: PALETTE.violet };
        }
        if (hit && vis) {
          const mk = (hit.at && S.locate({ scope: "sb", bid: id, kind: hit.at })) || S.markOf(id);
          if (mk) {
            const P = S.center(mk);
            if (hit.calm) this.g().ring(P.x, P.y, { at: t, color: hit.color, from: 4, to: 40, life: 1600, alpha: 0.4, thick: 0.04 });
            else if (hit.ring) this.g().ring(P.x, P.y, { at: t, color: hit.color, from: 6, to: 30, life: 700, alpha: 0.55, thick: 0.05 });
            else this.g().spawn({ x: P.x + rnd(-6, 6), y: P.y - 18, vy: 40, at: t - 350, life: 420, size: 2, size1: 0.8, color: hit.color, shape: 0, fadeIn: 0.4 });
          }
        }
      }
    }
    this.n = n;
  }

  chime(x, y) {
    this.unlock();
    this.sound.running().then(() => this.guard(() => {
      const at = this.when(true), p = this.pan(x);
      [0, 2, 4].forEach((d, i) => this.sound.pluck(at + i * STEP_MS * 0.5, noteHz(7 + d), { pan: p, gain: 0.09, bus: "ui", prio: 2, decay: 0.5 }));
      this.sound.bell(at + STEP_MS * 1.5, noteHz(14), { pan: p, gain: 0.07, decay: 1.2 });
      if (this.vis()) { this.g().burst(x, y, { at, count: 18 * this.k(), colors: [PALETTE.gold, PALETTE.white], speed: 260 }); this.g().ring(x, y, { at, to: 48 }); }
    })).catch(() => {});
  }

  demo() {
    this.unlock();
    const w = window.innerWidth, h = window.innerHeight, at = this.when(true);
    const pts = [S.locate({ scope: "nav" }), document.querySelector("#datatot:not([hidden])"), document.querySelector("#meters"), document.querySelector("#bell")]
      .filter(Boolean).map(el => S.center(el));
    const ch = this._chain(null, { x: w / 2, y: h * 0.6 }, "demo", PALETTE.gold);
    if (this.vis()) this.g().burst(w / 2, h * 0.6, { at, count: 40 * this.k(), colors: [PALETTE.gold, PALETTE.white], speed: 420, z3d: true });
    if (this.aud()) this.sound.click(at, { kind: "primary" });
    let t = at + 60, from = ch.pos;
    for (const p of pts) {
      const arrive = this.vis() ? this.g().comet(from, p, { at: t, color: PALETTE.gold }) : t + 300;
      if (this.aud()) this.sound.whoosh(t, arrive - t, { pan: this.pan(from.x), toPan: this.pan(p.x), gain: 0.13 });
      ch.hops++;
      if (this.vis()) { this.g().burst(p.x, p.y, { at: arrive, count: 24 * this.k(), colors: [PALETTE.gold, PALETTE.white], speed: 280 }); this.g().ring(p.x, p.y, { at: arrive, to: 40 }); }
      if (this.aud()) this.sound.hop(arrive, ch.hops);
      from = p; t = arrive + 40;
    }
    const fx = w * 0.5, fy = h * 0.32;
    this._firework(fx, fy, t + 60, { colors: [PALETTE.gold2, PALETTE.green, PALETTE.cyan], pan: 0 });
    this._firework(fx - w * 0.2, fy + 40, t + 420, { colors: [PALETTE.violet, PALETTE.blue], pan: -0.5 });
    this._firework(fx + w * 0.2, fy + 20, t + 760, { colors: [PALETTE.red, PALETTE.gold], pan: 0.5 });
    if (this.vis()) {
      const times = this.g().coins(w / 2, h * 0.75, { at: t + 1200, count: 14 * this.k() });
      if (this.aud()) this.sound.coins(times);
    }
  }
}
