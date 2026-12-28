
const SCALE = [0, 2, 4, 7, 9];
const ROOT = 293.66;
export const noteHz = step => {
  const o = Math.floor(step / SCALE.length), d = ((step % SCALE.length) + SCALE.length) % SCALE.length;
  return ROOT * Math.pow(2, o + SCALE[d] / 12);
};
export const TEMPO = 100;
export const STEP_MS = 60000 / TEMPO / 4;
export function grid(t, every = 1) { const s = STEP_MS * every; return Math.ceil(t / s) * s; }

const MAX_VOICES = 56;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const rnd = (a, b) => a + Math.random() * (b - a);

export class Sound {
  constructor() {
    this.ctx = null;
    this.volume = 0.7;
    this.muted = false;
    this.voices = [];
    this.pads = new Map();
  }

  unlock() {
    try {
      if (!this.ctx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return false;
        this.ctx = new AC({ latencyHint: "interactive" });
        this._graph();
      }
      if (this.ctx.state === "suspended") this.ctx.resume();
      return true;
    } catch (e) { console.warn("fx audio", e); return false; }
  }

  get ready() { return !!(this.ctx && this.ctx.state === "running" && !this.muted); }

  setVolume(v) {
    this.volume = clamp(v, 0, 1);
    if (this.master) this.master.gain.setTargetAtTime(this.volume * 0.9, this.ctx.currentTime, 0.05);
  }

  setMuted(m) {
    this.muted = !!m;
    if (this.muted) this.allPadsOff(0.3);
  }

  _graph() {
    const c = this.ctx;
    this.master = c.createGain();
    this.master.gain.value = this.volume * 0.9;
    const comp = c.createDynamicsCompressor();
    comp.threshold.value = -20; comp.knee.value = 14; comp.ratio.value = 5; comp.attack.value = 0.003; comp.release.value = 0.25;
    this.master.connect(comp).connect(c.destination);
    this.meter = c.createAnalyser();
    this.meter.fftSize = 512;
    this.meterBuf = new Float32Array(this.meter.fftSize);
    comp.connect(this.meter);
    this.bus = {};
    for (const [k, g] of [["ui", 0.9], ["amb", 0.55], ["fx", 0.85]]) { this.bus[k] = c.createGain(); this.bus[k].gain.value = g; this.bus[k].connect(this.master); }
    const len = Math.round(c.sampleRate * 1.9), ir = c.createBuffer(2, len, c.sampleRate);
    for (let ch = 0; ch < 2; ch++) {
      const d = ir.getChannelData(ch);
      let lp = 0;
      for (let i = 0; i < len; i++) {
        const t = i / len, k = 0.15 + 0.8 * t;
        lp = lp * k + (Math.random() * 2 - 1) * (1 - k);
        d[i] = lp * Math.pow(1 - t, 2.6) * 1.6;
      }
    }
    this.verb = c.createConvolver();
    this.verb.buffer = ir;
    const wet = c.createGain(); wet.gain.value = 0.32;
    this.verb.connect(wet).connect(this.master);
    const nb = c.createBuffer(1, c.sampleRate * 2, c.sampleRate), nd = nb.getChannelData(0);
    for (let i = 0; i < nd.length; i++) nd[i] = Math.random() * 2 - 1;
    this.noiseBuf = nb;
  }

  level() {
    if (!this.meter || !this.ready) return 0;
    this.meter.getFloatTimeDomainData(this.meterBuf);
    let sum = 0;
    for (let i = 0; i < this.meterBuf.length; i++) sum += this.meterBuf[i] * this.meterBuf[i];
    return Math.min(1, Math.sqrt(sum / this.meterBuf.length) * 5);
  }

  running() { return this.ctx ? (this.ctx.state === "running" ? Promise.resolve() : this.ctx.resume()) : Promise.reject(new Error("no audio")); }

  at(perfMs) {
    const c = this.ctx;
    let t;
    const ts = c.getOutputTimestamp ? c.getOutputTimestamp() : null;
    if (ts && ts.performanceTime > 0 && ts.contextTime > 0) t = ts.contextTime + (perfMs - ts.performanceTime) / 1000;
    else t = c.currentTime + (perfMs - performance.now()) / 1000 - (c.outputLatency || c.baseLatency || 0.02);
    return Math.max(c.currentTime + 0.004, t);
  }

  lead() {
    const c = this.ctx;
    if (!c) return 0;
    const ts = c.getOutputTimestamp ? c.getOutputTimestamp() : null;
    let ms;
    if (ts && ts.performanceTime > 0 && ts.contextTime > 0) ms = (c.currentTime - ts.contextTime) * 1000 + (performance.now() - ts.performanceTime);
    else ms = ((c.outputLatency || 0) + (c.baseLatency || 0.01)) * 1000;
    return clamp(ms + 6, 0, 260);
  }

  _voice(t, dur, prio) {
    const now = this.ctx.currentTime;
    this.voices = this.voices.filter(e => e > now);
    if (this.voices.length >= MAX_VOICES * (prio >= 2 ? 1 : prio >= 1 ? 0.8 : 0.55)) return false;
    this.voices.push(t + dur);
    return true;
  }

  _out(bus, pan, send) {
    const c = this.ctx, g = c.createGain();
    let tail = g;
    if (pan && c.createStereoPanner) { const p = c.createStereoPanner(); p.pan.value = clamp(pan, -1, 1); g.connect(p); tail = p; }
    tail.connect(this.bus[bus] || this.master);
    if (send) { const s = c.createGain(); s.gain.value = send; tail.connect(s).connect(this.verb); }
    return g;
  }

  _env(param, t, peak, a, d) {
    param.setValueAtTime(0.0001, t);
    param.linearRampToValueAtTime(peak, t + a);
    param.exponentialRampToValueAtTime(0.0001, t + a + d);
  }

  _osc(type, f, t, dur, dest) {
    const o = this.ctx.createOscillator();
    o.type = type; o.frequency.setValueAtTime(f, t);
    o.connect(dest); o.start(t); o.stop(t + dur + 0.05);
    return o;
  }

  _noise(t, dur, dest) {
    const s = this.ctx.createBufferSource();
    s.buffer = this.noiseBuf;
    s.connect(dest);
    s.start(t, Math.random() * 1.5, dur + 0.05);
    return s;
  }

  click(perf, { kind = "ghost", pan = 0, gain = 1 } = {}) {
    if (!this.ready) return;
    const t = this.at(perf);
    if (!this._voice(t, 0.2, 2)) return;
    const c = this.ctx, out = this._out("ui", pan, kind === "primary" ? 0.12 : 0.04);
    const f = { primary: 1250, danger: 520, nav: 900, on: 1100, off: 700, ghost: 1500 }[kind] || 1500;
    const g = c.createGain(); g.connect(out);
    this._env(g.gain, t, 0.16 * gain, 0.002, 0.07);
    const o = this._osc("sine", f, t, 0.1, g);
    o.frequency.exponentialRampToValueAtTime(f * (kind === "off" || kind === "danger" ? 0.62 : 0.72), t + 0.05);
    if (kind === "on" || kind === "off" || kind === "primary") {
      const g2 = c.createGain(); g2.connect(out);
      const t2 = t + 0.055;
      this._env(g2.gain, t2, 0.1 * gain, 0.002, 0.11);
      this._osc("sine", kind === "off" ? f * 0.75 : f * 1.5, t2, 0.14, g2);
    }
    const hp = c.createBiquadFilter(); hp.type = "highpass"; hp.frequency.value = 3200;
    const gn = c.createGain(); gn.connect(out); hp.connect(gn);
    this._env(gn.gain, t, 0.07 * gain, 0.001, 0.025);
    this._noise(t, 0.04, hp);
  }

  pluck(perf, freq, { pan = 0, gain = 0.12, decay = 0.35, bright = 3200, bus = "amb", send = 0.15, prio = 0 } = {}) {
    if (!this.ready) return;
    const t = this.at(perf);
    if (!this._voice(t, decay + 0.1, prio)) return;
    const c = this.ctx, out = this._out(bus, pan, send);
    const lp = c.createBiquadFilter(); lp.type = "lowpass"; lp.Q.value = 2;
    lp.frequency.setValueAtTime(bright, t); lp.frequency.exponentialRampToValueAtTime(Math.max(200, freq * 1.2), t + decay * 0.8);
    const g = c.createGain(); lp.connect(g).connect(out);
    this._env(g.gain, t, gain, 0.003, decay);
    this._osc("triangle", freq, t, decay, lp);
    const g2 = c.createGain(); g2.connect(lp); g2.gain.value = 0.35;
    this._osc("sine", freq * 2, t, decay * 0.6, g2);
  }

  bell(perf, freq, { pan = 0, gain = 0.14, decay = 1.6, bus = "fx", send = 0.35, prio = 1 } = {}) {
    if (!this.ready) return;
    const t = this.at(perf);
    if (!this._voice(t, decay + 0.1, prio)) return;
    const c = this.ctx, out = this._out(bus, pan, send);
    const g = c.createGain(); g.connect(out);
    this._env(g.gain, t, gain, 0.004, decay);
    const car = this._osc("sine", freq, t, decay, g);
    const mod = c.createOscillator(), mg = c.createGain();
    mod.frequency.value = freq * 3.5;
    mg.gain.setValueAtTime(freq * 2.2, t); mg.gain.exponentialRampToValueAtTime(freq * 0.05, t + decay * 0.7);
    mod.connect(mg).connect(car.frequency); mod.start(t); mod.stop(t + decay + 0.05);
  }

  portfolioReady(perf, { twice = true, gain = 1, pan = 0 } = {}) {
    if (!this.ready) return;
    const pass = t0 => {
      [5, 7, 8, 10].forEach((s, i) => this.bell(t0 + i * 110, noteHz(s), { pan, gain: 0.12 * gain, decay: 0.9, send: 0.25, prio: 2 }));
      this.bell(t0 + 440, noteHz(10), { pan, gain: 0.13 * gain, decay: 1.8, send: 0.4, prio: 2 });
      this.bell(t0 + 440, noteHz(12), { pan, gain: 0.09 * gain, decay: 1.8, send: 0.4, prio: 2 });
      this.pluck(t0 + 440, noteHz(15), { pan, gain: 0.06 * gain, decay: 0.6, bright: 6000, bus: "fx", prio: 2 });
    };
    pass(perf);
    if (twice) pass(perf + 1000);
  }

  hop(perf, step, { pan = 0, gain = 0.1 } = {}) {
    this.pluck(perf, noteHz(step + 5), { pan, gain, decay: 0.45, bright: 5200, bus: "fx", send: 0.25, prio: 1 });
  }

  pop(perf, { size = 0.5, pan = 0, gain = 1 } = {}) {
    if (!this.ready) return;
    const t = this.at(perf);
    if (!this._voice(t, 0.3, 1)) return;
    const c = this.ctx, out = this._out("fx", pan, 0.2);
    const bp = c.createBiquadFilter(); bp.type = "bandpass"; bp.Q.value = 0.9;
    bp.frequency.setValueAtTime(2600 + size * 1200, t); bp.frequency.exponentialRampToValueAtTime(380, t + 0.09 + size * 0.06);
    const gn = c.createGain(); bp.connect(gn).connect(out);
    this._env(gn.gain, t, (0.12 + size * 0.14) * gain, 0.002, 0.08 + size * 0.1);
    this._noise(t, 0.25, bp);
    const g = c.createGain(); g.connect(out);
    this._env(g.gain, t, (0.12 + size * 0.2) * gain, 0.002, 0.12 + size * 0.08);
    const o = this._osc("sine", 190, t, 0.25, g);
    o.frequency.exponentialRampToValueAtTime(55, t + 0.14);
  }

  firework(burst, crackles = [], { pan = 0, gain = 1, rise = 0, riseFrom = 0 } = {}) {
    if (!this.ready) return;
    const c = this.ctx;
    if (rise > 0) this.whoosh(riseFrom, rise, { pan, gain: 0.35 * gain, up: true });
    const t = this.at(burst);
    if (!this._voice(t, 1.4, 2)) return;
    const out = this._out("fx", pan, 0.45);
    const g = c.createGain(); g.connect(out);
    this._env(g.gain, t, 0.42 * gain, 0.004, 0.9);
    const o = this._osc("sine", 95, t, 1, g);
    o.frequency.exponentialRampToValueAtTime(34, t + 0.6);
    const lp = c.createBiquadFilter(); lp.type = "lowpass";
    lp.frequency.setValueAtTime(1400, t); lp.frequency.exponentialRampToValueAtTime(160, t + 1);
    const gn = c.createGain(); lp.connect(gn).connect(out);
    this._env(gn.gain, t, 0.3 * gain, 0.003, 1.1);
    this._noise(t, 1.2, lp);
    for (const k of crackles.slice(0, 40)) {
      const tc = this.at(k.t);
      if (!this._voice(tc, 0.05, 0)) break;
      const hp = c.createBiquadFilter(); hp.type = "highpass"; hp.frequency.value = rnd(2500, 6000);
      const gc = c.createGain(); hp.connect(gc).connect(this._out("fx", clamp(pan + (k.pan || 0), -1, 1), 0.3));
      this._env(gc.gain, tc, rnd(0.03, 0.08) * gain, 0.0008, rnd(0.008, 0.02));
      this._noise(tc, 0.04, hp);
    }
  }

  whoosh(perf, durMs, { pan = 0, toPan = null, gain = 0.25, up = false } = {}) {
    if (!this.ready) return;
    const t = this.at(perf), d = durMs / 1000;
    if (!this._voice(t, d + 0.1, 0)) return;
    const c = this.ctx;
    const bp = c.createBiquadFilter(); bp.type = "bandpass"; bp.Q.value = 2.2;
    bp.frequency.setValueAtTime(up ? 500 : 700, t); bp.frequency.exponentialRampToValueAtTime(up ? 3800 : 2400, t + d);
    const g = c.createGain();
    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(0.06 * gain * 4, t + d * 0.7);
    g.gain.exponentialRampToValueAtTime(0.0001, t + d + 0.06);
    bp.connect(g);
    let tail = g;
    if (c.createStereoPanner) {
      const p = c.createStereoPanner();
      p.pan.setValueAtTime(clamp(pan, -1, 1), t);
      p.pan.linearRampToValueAtTime(clamp(toPan === null ? pan : toPan, -1, 1), t + d);
      g.connect(p); tail = p;
    }
    tail.connect(this.bus.fx);
    this._noise(t, d + 0.1, bp);
  }

  coins(times, { pan = 0, gain = 1 } = {}) {
    if (!this.ready || !times.length) return;
    const c = this.ctx;
    times.slice(0, 12).forEach((perf, k) => {
      const t = this.at(perf);
      if (!this._voice(t, 0.5, k === 0 ? 2 : 0)) return;
      const out = this._out("fx", pan + rnd(-0.15, 0.15), 0.2);
      const lp = c.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 6000;
      const g = c.createGain(); lp.connect(g).connect(out);
      const v = (k === 0 ? 0.11 : 0.05) * gain, det = 1 + rnd(-0.015, 0.015);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(v, t + 0.003);
      g.gain.setValueAtTime(v, t + 0.07);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.42);
      const o = this._osc("square", 987.77 * det, t, 0.45, lp);
      o.frequency.setValueAtTime(1318.51 * det, t + 0.07);
    });
    this.bell(times[0] + 60, 2637, { gain: 0.05 * gain, decay: 0.9, pan, prio: 0 });
  }

  think(perf, voice, kind, { pan = 0, gain = 1 } = {}) {
    if (!this.ready) return;
    const t = this.at(perf);
    if (!this._voice(t, 0.3, 0)) return;
    const c = this.ctx, out = this._out("amb", pan, 0.25);
    const base = noteHz(10 + (voice % 5));
    if (kind === "command" || kind === "tool" || kind === "output") {
      const n = kind === "output" ? 3 : 1;
      for (let k = 0; k < n; k++) {
        const tk = t + k * 0.045;
        const bp = c.createBiquadFilter(); bp.type = "bandpass"; bp.Q.value = 6; bp.frequency.value = base * (kind === "command" ? 2 : 3);
        const g = c.createGain(); bp.connect(g).connect(out);
        this._env(g.gain, tk, 0.05 * gain, 0.001, 0.03);
        this._noise(tk, 0.05, bp);
      }
      return;
    }
    const g = c.createGain(); g.connect(out);
    const lp = c.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 2200; lp.connect(g);
    const v = kind === "error" ? 0.04 : 0.035;
    this._env(g.gain, t, v * gain, 0.01, kind === "message" ? 0.4 : 0.16);
    const o = this._osc(kind === "error" ? "triangle" : "sine", kind === "error" ? base * 0.5 : base, t, 0.45, lp);
    if (kind === "reasoning") o.frequency.exponentialRampToValueAtTime(base * 1.12, t + 0.08);
    if (kind === "message") o.frequency.setValueAtTime(base * 1.335, t + 0.11);
    if (kind === "error") o.frequency.exponentialRampToValueAtTime(base * 0.42, t + 0.15);
  }

  padOn(id, step, { pan = 0, gain = 1 } = {}) {
    if (!this.ready || this.pads.has(id)) return;
    const c = this.ctx, t = c.currentTime;
    const out = this._out("amb", pan, 0.5);
    const g = c.createGain(); g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.022 * gain, t + 2.5);
    const lp = c.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 700; lp.Q.value = 3;
    lp.connect(g).connect(out);
    const f = noteHz(step);
    const o1 = c.createOscillator(), o2 = c.createOscillator();
    o1.type = "sawtooth"; o2.type = "triangle";
    o1.frequency.value = f; o2.frequency.value = f * 2; o1.detune.value = -6; o2.detune.value = 5;
    const lfo = c.createOscillator(), lg = c.createGain();
    lfo.frequency.value = rnd(0.07, 0.16); lg.gain.value = 380;
    lfo.connect(lg).connect(lp.frequency);
    o1.connect(lp); o2.connect(lp);
    o1.start(t); o2.start(t); lfo.start(t);
    this.pads.set(id, { g, nodes: [o1, o2, lfo] });
  }

  droneOn(id = "drone") {
    if (!this.ready || this.pads.has(id)) return;
    const c = this.ctx, t = c.currentTime;
    const out = this._out("amb", 0, 0.45);
    const g = c.createGain(); g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.045, t + 4);
    const breath = c.createGain(); breath.gain.value = 0.8;
    const lp = c.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 1300; lp.Q.value = 0.4;
    lp.connect(breath).connect(g).connect(out);
    const nodes = [];
    for (const [step, type, v, det] of [[-10, "sine", 0.14, 0], [-5, "sine", 0.3, -1.5], [-5, "sine", 0.3, 1.5], [-2, "sine", 0.36, 0],
                                        [0, "sine", 0.22, -1.5], [0, "sine", 0.22, 1.5], [3, "triangle", 0.05, 0]]) {
      const o = c.createOscillator(), og = c.createGain();
      o.type = type; o.frequency.value = noteHz(step); o.detune.value = det; og.gain.value = v;
      o.connect(og).connect(lp); o.start(t); nodes.push(o);
    }
    const lfo = c.createOscillator(), lg = c.createGain(), lf = c.createGain();
    lfo.frequency.value = 0.09; lg.gain.value = 0.2; lf.gain.value = 420;
    lfo.connect(lg).connect(breath.gain); lfo.connect(lf).connect(lp.frequency);
    lfo.start(t); nodes.push(lfo);
    this.pads.set(id, { g, nodes });
  }

  calmOn(id, step, { pan = 0, beatAt = 0 } = {}) {
    if (!this.ready || this.pads.has(id)) return;
    const c = this.ctx, t = c.currentTime;
    const out = this._out("amb", pan, 0.6);
    const g = c.createGain(); g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.024, t + 5);
    const swell = c.createGain(); swell.gain.value = 0.72;
    const pulse = c.createGain(); pulse.gain.value = 0.8;
    const lp = c.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 2600; lp.Q.value = 0.3;
    lp.connect(swell).connect(pulse).connect(g).connect(out);
    const nodes = [], vib = c.createOscillator(), vg = c.createGain();
    vib.frequency.value = rnd(0.18, 0.27); vg.gain.value = 4; vib.connect(vg);
    for (const [f, v] of [[noteHz(step), 0.5], [noteHz(step + 2), 0.36], [noteHz(step + 5), 0.07], [noteHz(step + 7), 0.05]]) {
      for (const det of v > 0.1 ? [-3, 3] : [0]) {
        const o = c.createOscillator(), og = c.createGain();
        o.type = "sine"; o.frequency.value = f; o.detune.value = det; og.gain.value = v / (v > 0.1 ? 2 : 1);
        vg.connect(o.detune);
        o.connect(og).connect(lp); o.start(t); nodes.push(o);
      }
    }
    const br = c.createOscillator(), bg = c.createGain();
    br.frequency.value = rnd(0.05, 0.1); bg.gain.value = 0.28; br.connect(bg).connect(swell.gain);
    const hz = TEMPO / 60, pu = c.createOscillator(), pg = c.createGain();
    pu.frequency.value = hz; pg.gain.value = 0.2; pu.connect(pg).connect(pulse.gain);
    let t0 = beatAt > t ? beatAt - 0.75 / hz : t;
    while (t0 < t) t0 += 1 / hz;
    vib.start(t); br.start(t); pu.start(t0);
    nodes.push(vib, br, pu);
    this.pads.set(id, { g, nodes });
  }

  glass(perf, freq, { pan = 0, gain = 0.035, decay = 3.2 } = {}) {
    if (!this.ready) return;
    const t = this.at(perf);
    if (!this._voice(t, decay + 0.1, 0)) return;
    const c = this.ctx, out = this._out("amb", pan, 0.65);
    for (const [r, v, d] of [[1, 1, 1], [2.76, 0.28, 0.55], [5.4, 0.08, 0.3]]) {
      const g = c.createGain(); g.connect(out);
      this._env(g.gain, t, gain * v, 0.025, decay * d);
      this._osc("sine", freq * r, t, decay * d, g);
    }
  }

  padOff(id, fade = 1.6) {
    const p = this.pads.get(id);
    if (!p || !this.ctx) return;
    this.pads.delete(id);
    const t = this.ctx.currentTime;
    p.g.gain.cancelScheduledValues(t);
    p.g.gain.setValueAtTime(Math.max(0.0001, p.g.gain.value), t);
    p.g.gain.exponentialRampToValueAtTime(0.0001, t + fade);
    for (const n of p.nodes) n.stop(t + fade + 0.1);
  }

  allPadsOff(fade = 1) { for (const id of [...this.pads.keys()]) this.padOff(id, fade); }
}
