
import { PALETTE } from "./gfx.js";
import { noteHz } from "./audio.js";
import * as S from "./sense.js";

export const BLINK_MS = 1600;
const ARRIVE_GAP = 4000;
const COLORS = [PALETTE.violet, PALETTE.gold2, PALETTE.white];

export class Ideas {
  constructor(director) {
    this.d = director;
    this.seen = null;
    this.fresh = new Set();
    this.peak = -1;
    this.rangAt = -Infinity;
    this.rung = 0;
  }

  tick(now) {
    if (now - (this.at || 0) < 200) return;
    this.at = now;
    const list = S.ideas();
    if (list === null) return;
    if (this.seen === null) {
      this.seen = new Set(list.map(i => i.id));
      this.fresh = new Set(list.filter(i => i.fresh).map(i => i.id));
      return;
    }
    const arrived = [];
    for (const i of list) {
      if (!this.seen.has(i.id)) { this.seen.add(i.id); if (i.fresh) arrived.push(i); }
      else if (this.fresh.has(i.id) && !i.fresh) this._opened(i);
    }
    this.fresh = new Set(list.filter(i => i.fresh).map(i => i.id));
    if (this.seen.size > 200) this.seen = new Set(list.map(i => i.id));
    if (arrived.length) this._arrive(arrived, now);
    const t = Date.now(), k = Math.floor(t / BLINK_MS);
    if (t % BLINK_MS >= BLINK_MS / 2 && k !== this.peak) {
      this.peak = k;
      this._shimmer(list.filter(i => i.fresh));
    }
  }

  _arrive(items, now) {
    const d = this.d, k = d.k();
    if (d.vis()) {
      for (const i of items) {
        const r = shown(i.el);
        if (!r) continue;
        const g = d.g(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        g.burst(x, y, { count: 34 * k, colors: COLORS, speed: 230, life: 900, grav: 60, flashColor: PALETTE.violet });
        g.frame(r, { color: PALETTE.violet, life: 1300, glow: 16 });
        g.glints(r, { count: 14 * k, colors: COLORS, spread: 700 });
      }
    }
    if (d.aud() && d.leader() && now - this.rangAt > ARRIVE_GAP) {
      this.rangAt = now;
      this.rung++;
      const at = performance.now() + d.sound.lead() + 20, s = d.sound;
      [7, 9, 11].forEach((st, n) => s.bell(at + n * 150, noteHz(st), { gain: 0.1, decay: 1.1, send: 0.35, prio: 2 }));
      s.bell(at + 450, noteHz(14), { gain: 0.08, decay: 2.2, send: 0.45, prio: 2 });
      s.pluck(at + 450, noteHz(18), { gain: 0.04, decay: 0.5, bright: 7000, bus: "fx", prio: 2 });
    }
  }

  _shimmer(items) {
    const d = this.d;
    if (!items.length || !d.vis()) return;
    for (const i of items) {
      const r = shown(i.el);
      if (r) d.g().glints(r, { count: 4 * d.k(), colors: COLORS, spread: 240, scale: 0.8 });
    }
  }

  _opened(i) {
    const d = this.d, r = shown(i.el);
    if (r && d.vis()) d.g().ring(r.left + 10, r.top + r.height / 2, { color: PALETTE.green, from: 4, to: 30, life: 600, alpha: 0.8 });
  }
}

function shown(el) {
  if (!el || !el.isConnected) return null;
  const r = el.getBoundingClientRect();
  return r.width > 2 && r.height > 2 && r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth ? r : null;
}
