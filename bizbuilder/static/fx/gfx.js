
const STRIDE = 16;
const FOCAL = 900;
const SHAPE = { dot: 0, spark: 1, glint: 2, ring: 3, frame: 4, confetti: 5, coin: 6 };
export { SHAPE };

const VS = `
attribute vec2 a_corner;
attribute vec3 a_pos;
attribute vec2 a_dir;
attribute vec4 a_geo;     // size, stretch|thickness|corner, shape, rotation
attribute vec4 a_col;
attribute vec2 a_mix;     // solid, flip
uniform vec2 u_view;
uniform float u_focal;
varying vec2 v_uv;
varying vec4 v_col;
varying float v_shape;
varying vec2 v_px;
varying vec4 v_box;
varying float v_solid;
void main() {
  float k = u_focal / max(1.0, u_focal + a_pos.z);
  vec2 c = u_view * 0.5 + (a_pos.xy - u_view * 0.5) * k;
  float size = a_geo.x * k;
  float shape = a_geo.z;
  vec2 off;
  v_box = vec4(0.0);
  v_px = vec2(0.0);
  if (shape > 3.5 && shape < 4.5) {
    vec2 hs = a_dir * k + vec2(size);
    off = a_corner * hs;
    v_px = off;
    v_box = vec4(a_dir * k, a_geo.y * k, size);
  } else if (shape > 2.5 && shape < 3.5) {
    off = a_corner * size;
    v_box = vec4(a_geo.y, 0.0, 0.0, 0.0);
  } else {
    float sp = length(a_dir);
    vec2 d = sp > 0.001 ? a_dir / sp : vec2(cos(a_geo.w), sin(a_geo.w));
    vec2 n = vec2(-d.y, d.x);
    float len = size * (1.0 + a_geo.y);
    off = d * a_corner.x * len * a_mix.y + n * a_corner.y * size;
  }
  v_uv = a_corner;
  v_col = a_col;
  v_shape = shape;
  v_solid = a_mix.x;
  vec2 p = c + off;
  gl_Position = vec4(p.x / u_view.x * 2.0 - 1.0, 1.0 - p.y / u_view.y * 2.0, 0.0, 1.0);
}`;

const FS = `
precision mediump float;
varying vec2 v_uv;
varying vec4 v_col;
varying float v_shape;
varying vec2 v_px;
varying vec4 v_box;
varying float v_solid;
void main() {
  float a;
  vec3 col = v_col.rgb;
  float d = length(v_uv);
  float s = v_shape;
  if (s < 1.5) {
    a = exp(-d * d * 3.5) * (1.0 - smoothstep(0.78, 1.0, d));
    col += (1.0 - col) * exp(-d * d * (s < 0.5 ? 26.0 : 14.0)) * (s < 0.5 ? 0.55 : 0.9);
  } else if (s < 2.5) {
    float cx = exp(-abs(v_uv.y) * 16.0) * (1.0 - abs(v_uv.x));
    float cy = exp(-abs(v_uv.x) * 16.0) * (1.0 - abs(v_uv.y));
    a = clamp(max(cx, cy) + exp(-d * d * 9.0), 0.0, 1.0);
    col += (1.0 - col) * exp(-d * d * 22.0);
  } else if (s < 3.5) {
    float t = max(0.015, v_box.x);
    float e = (d - 0.84) / t;
    a = exp(-e * e) * (1.0 - smoothstep(0.97, 1.0, d));
  } else if (s < 4.5) {
    vec2 q = abs(v_px) - v_box.xy + vec2(v_box.z);
    float sd = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - v_box.z;
    float g = max(1.0, v_box.w);
    a = exp(-abs(sd) / (g * 0.22)) + exp(-max(sd, 0.0) / (g * 0.55)) * 0.35 * step(0.0, sd) + step(sd, 0.0) * 0.05;
    a *= 1.0 - smoothstep(0.9, 1.0, max(abs(v_uv.x), abs(v_uv.y)));
  } else if (s < 5.5) {
    vec2 q = abs(v_uv);
    a = (1.0 - smoothstep(0.75, 1.0, q.x)) * (1.0 - smoothstep(0.42, 0.62, q.y));
  } else {
    float rim = 1.0 - smoothstep(0.86, 0.98, d);
    float inner = 1.0 - smoothstep(0.62, 0.7, d);
    a = rim;
    col = mix(col * 0.72, col * 1.12, inner) + vec3(0.45) * exp(-pow((v_uv.x + v_uv.y - 0.4) * 3.2, 2.0)) * rim;
  }
  a *= v_col.a;
  if (a < 0.004) discard;
  gl_FragColor = vec4(col * a, a * v_solid);
}`;

const HEX = new Map();
export function rgb(c) {
  if (Array.isArray(c)) return c;
  let v = HEX.get(c);
  if (!v) {
    const s = String(c).replace("#", "");
    const n = parseInt(s.length === 3 ? s.split("").map(x => x + x).join("") : s, 16);
    v = [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
    HEX.set(c, v);
  }
  return v;
}
export const PALETTE = {
  gold: "#E9AF45", gold2: "#F3C96E", green: "#6FCB82", red: "#EE765F", blue: "#8FB6EA", violet: "#B79CF0",
  cyan: "#77D2D8", white: "#FFF6E0", ember: "#FF7A3D",
};
const rnd = (a, b) => a + Math.random() * (b - a);
const pick = a => a[(Math.random() * a.length) | 0];
function rrect(c, x, y, w, h, r) {
  c.beginPath();
  c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r);
  c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath();
}

export class Gfx {
  constructor({ max = 20000, zIndex = 2147483000 } = {}) {
    this.max = max;
    this.quality = 1;
    this.ok = false;
    this.n = 0;
    this.emitters = [];
    this.running = false;
    this.last = 0;
    this.slow = 0;
    this.frameHooks = new Set();
    const cv = this.canvas = document.createElement("canvas");
    cv.setAttribute("aria-hidden", "true");
    cv.setAttribute("data-html2canvas-ignore", "");
    cv.id = "hcb-fx-canvas";
    Object.assign(cv.style, { position: "fixed", left: "0", top: "0", width: "100vw", height: "100vh",
      pointerEvents: "none", zIndex: String(zIndex), contain: "strict" });
    const A = name => new Float32Array(max);
    this.P = {};
    for (const k of ["x", "y", "z", "vx", "vy", "vz", "t0", "life", "s0", "s1", "r", "g", "b", "r2", "g2", "b2", "a",
      "drag", "grav", "stretch", "shape", "flick", "rot", "vrot", "solid", "fin", "hw", "hh", "geo", "flip"]) this.P[k] = A(k);
    this.buf = new Float32Array(max * STRIDE);
    this._loop = this._loop.bind(this);
    this._resize = this._resize.bind(this);
    document.body.appendChild(cv);
    this._init();
    window.addEventListener("resize", this._resize, { passive: true });
    this.canvas.addEventListener("webglcontextlost", e => { e.preventDefault(); this.ok = false; this.n = 0; this.emitters.length = 0; });
    this.canvas.addEventListener("webglcontextrestored", () => this._init());
  }

  _init() {
    try { if (this._initGL()) return; } catch (e) { console.warn("[effects] WebGL failed, drawing in 2D", e); }
    if (this.gl || this.canvas.getContext("2d") === null) {
      const cv = this.canvas.cloneNode(false);
      this.canvas.replaceWith(cv);
      this.canvas = cv;
    }
    this.gl = null;
    this.ctx2 = this.canvas.getContext("2d", { alpha: true, desynchronized: true });
    if (!this.ctx2) { this.ok = false; return; }
    this.mode = "2d";
    this.max = Math.min(this.max, 4000);
    this.quality = Math.min(this.quality, 0.7);
    this.sprites = new Map();
    this.ok = true;
    this._resize();
  }

  _initGL() {
    const opts = { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false,
      preserveDrawingBuffer: false, powerPreference: "high-performance", desynchronized: true };
    const cv = this.canvas;
    let gl = cv.getContext("webgl2", opts), inst = null;
    if (gl) inst = { div: (i, d) => gl.vertexAttribDivisor(i, d), draw: (m, f, c, n) => gl.drawArraysInstanced(m, f, c, n) };
    else {
      gl = cv.getContext("webgl", opts) || cv.getContext("experimental-webgl", opts);
      const ext = gl && gl.getExtension("ANGLE_instanced_arrays");
      if (ext) inst = { div: (i, d) => ext.vertexAttribDivisorANGLE(i, d), draw: (m, f, c, n) => ext.drawArraysInstancedANGLE(m, f, c, n) };
    }
    this.gl = gl || null;
    if (!gl || !inst) return false;
    const sh = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error("fx shader: " + gl.getShaderInfoLog(s));
      return s;
    };
    const pr = gl.createProgram();
    gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS));
    gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, FS));
    const L = { a_corner: 0, a_pos: 1, a_dir: 2, a_geo: 3, a_col: 4, a_mix: 5 };
    for (const [k, i] of Object.entries(L)) gl.bindAttribLocation(pr, i, k);
    gl.linkProgram(pr);
    if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) throw new Error("fx program: " + gl.getProgramInfoLog(pr));
    gl.useProgram(pr);
    const quad = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, quad);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    const ib = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, ib);
    gl.bufferData(gl.ARRAY_BUFFER, this.buf.byteLength, gl.DYNAMIC_DRAW);
    const attr = (loc, size, off) => {
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, size, gl.FLOAT, false, STRIDE * 4, off * 4);
      inst.div(loc, 1);
    };
    attr(1, 3, 0); attr(2, 2, 3); attr(3, 4, 5); attr(4, 4, 9); attr(5, 2, 13);
    gl.disable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    this.gl = gl; this.inst = inst; this.ib = ib;
    this.u = { view: gl.getUniformLocation(pr, "u_view"), focal: gl.getUniformLocation(pr, "u_focal") };
    this.mode = "gl";
    this.ok = true;
    this._resize();
    return true;
  }

  _dprWanted() { return Math.min(window.devicePixelRatio || 1, this.mode === "2d" || this.quality < 0.6 ? 1 : 2); }

  _resize() {
    if (!this.ok) return;
    const dpr = this.dpr = this._dprWanted();
    this.w = window.innerWidth; this.h = window.innerHeight;
    this.canvas.width = Math.max(1, Math.round(this.w * dpr));
    this.canvas.height = Math.max(1, Math.round(this.h * dpr));
    if (this.gl) this.gl.viewport(0, 0, this.canvas.width, this.canvas.height);
    this.dirty = true;
  }

  spawn(o) {
    if (!this.ok) return -1;
    if (this.n >= this.max) return -1;
    const i = this.n++, P = this.P;
    const c = rgb(o.color || PALETTE.gold), c2 = o.color2 ? rgb(o.color2) : c;
    P.x[i] = o.x; P.y[i] = o.y; P.z[i] = o.z || 0;
    P.vx[i] = o.vx || 0; P.vy[i] = o.vy || 0; P.vz[i] = o.vz || 0;
    P.t0[i] = o.at || performance.now(); P.life[i] = o.life || 600;
    P.s0[i] = o.size || 3; P.s1[i] = o.size1 !== undefined ? o.size1 : (o.size || 3) * 0.3;
    P.r[i] = c[0]; P.g[i] = c[1]; P.b[i] = c[2]; P.r2[i] = c2[0]; P.g2[i] = c2[1]; P.b2[i] = c2[2];
    P.a[i] = o.alpha !== undefined ? o.alpha : 1;
    P.drag[i] = o.drag !== undefined ? o.drag : 1;
    P.grav[i] = o.grav || 0;
    P.stretch[i] = o.stretch || 0;
    P.shape[i] = o.shape || 0;
    P.flick[i] = o.flick || 0;
    P.rot[i] = o.rot || 0; P.vrot[i] = o.vrot || 0;
    P.solid[i] = o.solid || 0;
    P.fin[i] = o.fadeIn !== undefined ? o.fadeIn : 0.08;
    P.hw[i] = o.hw || 0; P.hh[i] = o.hh || 0;
    P.geo[i] = o.geo || 0;
    P.flip[i] = o.flip ? 1 : 0;
    this.wake();
    return i;
  }

  addEmitter(e) { if (this.ok) { this.emitters.push(e); this.wake(); } return e; }

  wake() {
    if (this.running || !this.ok) return;
    this.running = true;
    this.last = performance.now();
    requestAnimationFrame(this._loop);
  }

  clear() { this.n = 0; this.emitters.length = 0; }

  _kill(i) {
    const j = --this.n;
    if (i === j) return;
    for (const k in this.P) { const a = this.P[k]; a[i] = a[j]; }
  }

  _loop(now) {
    if (!this.ok) { this.running = false; return; }
    const raw = now - this.last;
    const dt = Math.min(0.05, Math.max(0, raw) / 1000);
    this.last = now;
    if (raw > 24 && raw < 250) { if (++this.slow > 30) { this.quality = Math.max(0.25, this.quality * 0.8); this.slow = 0; } }
    else if (raw < 18) { this.slow = Math.max(0, this.slow - 1); this.quality = Math.min(1, this.quality + 0.002); }
    for (const fn of this.frameHooks) { try { fn(now); } catch (e) { console.warn("fx frame", e); } }
    for (let k = this.emitters.length - 1; k >= 0; k--) {
      let keep = false;
      try { keep = this.emitters[k].step(now, dt, this); } catch (e) { console.warn("fx emitter", e); }
      if (!keep) this.emitters.splice(k, 1);
    }
    const P = this.P, B = this.buf;
    const ddt = dt;
    let o = 0;
    for (let i = 0; i < this.n;) {
      const age = now - P.t0[i];
      if (age >= P.life[i]) { this._kill(i); continue; }
      if (age < 0) { i++; continue; }
      const t = age / P.life[i];
      if (P.drag[i] !== 1) { const f = Math.pow(P.drag[i], ddt); P.vx[i] *= f; P.vy[i] *= f; P.vz[i] *= f; }
      P.vy[i] += P.grav[i] * ddt;
      P.x[i] += P.vx[i] * ddt; P.y[i] += P.vy[i] * ddt; P.z[i] += P.vz[i] * ddt;
      P.rot[i] += P.vrot[i] * ddt;
      const fin = P.fin[i];
      let a = t < fin ? t / fin : Math.pow(1 - (t - fin) / (1 - fin), 1.6);
      a *= P.a[i];
      if (P.flick[i] > 0) a *= 1 - P.flick[i] * Math.random();
      const sz = P.s0[i] + (P.s1[i] - P.s0[i]) * t;
      const sh = P.shape[i];
      const b = o * STRIDE;
      B[b] = P.x[i]; B[b + 1] = P.y[i]; B[b + 2] = P.z[i];
      if (sh === 4) { B[b + 3] = P.hw[i]; B[b + 4] = P.hh[i]; B[b + 6] = P.geo[i]; }
      else if (sh === 3) { B[b + 3] = 0; B[b + 4] = 0; B[b + 6] = P.geo[i]; }
      else if (sh === 5 || sh === 6) { B[b + 3] = 0; B[b + 4] = 0; B[b + 6] = 0; }
      else {
        B[b + 3] = P.vx[i]; B[b + 4] = P.vy[i];
        const sp = Math.sqrt(P.vx[i] * P.vx[i] + P.vy[i] * P.vy[i]);
        B[b + 6] = P.stretch[i] ? Math.min(14, P.stretch[i] * sp / 400) : 0;
      }
      B[b + 5] = sz; B[b + 7] = sh; B[b + 8] = P.rot[i];
      B[b + 9] = P.r[i] + (P.r2[i] - P.r[i]) * t;
      B[b + 10] = P.g[i] + (P.g2[i] - P.g[i]) * t;
      B[b + 11] = P.b[i] + (P.b2[i] - P.b[i]) * t;
      B[b + 12] = a;
      B[b + 13] = P.solid[i];
      B[b + 14] = P.flip[i] ? Math.max(0.12, Math.abs(Math.cos(P.rot[i] * 1.7))) : 1;
      o++; i++;
    }
    if (o || this.dirty) {
      if (this.w !== window.innerWidth || this.h !== window.innerHeight || this.dpr !== this._dprWanted()) this._resize();
      if (this.gl) this._drawGL(o); else this._draw2d(o);
      this.dirty = o > 0;
    }
    if (this.n || this.emitters.length || this.dirty) requestAnimationFrame(this._loop);
    else this.running = false;
  }

  _drawGL(o) {
    const gl = this.gl;
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    if (!o) return;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.ib);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, this.buf.subarray(0, o * STRIDE));
    gl.uniform2f(this.u.view, this.w, this.h);
    gl.uniform1f(this.u.focal, FOCAL);
    this.inst.draw(gl.TRIANGLE_STRIP, 0, 4, o);
  }

  _sprite(r, g, b, kind) {
    const q = v => Math.max(0, Math.min(15, Math.round(v * 15)));
    const key = (kind << 12) | (q(r) << 8) | (q(g) << 4) | q(b);
    let s = this.sprites.get(key);
    if (s) return s;
    const R = q(r) * 17, G = q(g) * 17, Bb = q(b) * 17, N = 32;
    s = document.createElement("canvas");
    s.width = s.height = N;
    const c = s.getContext("2d"), m = N / 2;
    const hot = `rgba(${Math.round(R + (255 - R) * 0.7)},${Math.round(G + (255 - G) * 0.7)},${Math.round(Bb + (255 - Bb) * 0.7)},`;
    const col = `rgba(${R},${G},${Bb},`;
    if (kind === 2) {
      for (const [w, h] of [[N, 3], [3, N]]) {
        const gr = c.createRadialGradient(m, m, 0, m, m, m);
        gr.addColorStop(0, hot + "1)"); gr.addColorStop(0.5, col + "0.5)"); gr.addColorStop(1, col + "0)");
        c.fillStyle = gr; c.fillRect(m - w / 2, m - h / 2, w, h);
      }
    }
    const gr = c.createRadialGradient(m, m, 0, m, m, m);
    gr.addColorStop(0, hot + "1)"); gr.addColorStop(kind === 2 ? 0.12 : 0.22, col + (kind === 2 ? "0.8)" : "0.9)"));
    gr.addColorStop(kind === 2 ? 0.3 : 0.55, col + "0.28)"); gr.addColorStop(1, col + "0)");
    c.fillStyle = gr; c.fillRect(0, 0, N, N);
    this.sprites.set(key, s);
    if (this.sprites.size > 1500) this.sprites.clear();
    return s;
  }

  _draw2d(o) {
    const c = this.ctx2, B = this.buf, d = this.dpr || 1, cx = this.w / 2, cy = this.h / 2;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.clearRect(0, 0, this.canvas.width, this.canvas.height);
    for (let i = 0; i < o; i++) {
      const b = i * STRIDE, a = Math.min(1, B[b + 12]);
      if (a < 0.01) continue;
      const k = FOCAL / Math.max(1, FOCAL + B[b + 2]);
      const x = cx + (B[b] - cx) * k, y = cy + (B[b + 1] - cy) * k, sz = B[b + 5] * k, sh = B[b + 7];
      const r = B[b + 9], g = B[b + 10], bl = B[b + 11];
      c.globalAlpha = a;
      c.globalCompositeOperation = B[b + 13] > 0.5 ? "source-over" : "lighter";
      if (sh <= 2) {
        const spr = this._sprite(r, g, bl, sh === 2 ? 2 : 0);
        const vx = B[b + 3], vy = B[b + 4], st = sh === 1 ? B[b + 6] : 0;
        if (st > 0.05 && (vx || vy)) {
          const sp = Math.hypot(vx, vy), ux = vx / sp, uy = vy / sp, len = sz * (1 + st);
          c.setTransform(d * ux * len, d * uy * len, -d * uy * sz, d * ux * sz, d * x, d * y);
          c.drawImage(spr, -1, -1, 2, 2);
        } else {
          c.setTransform(d, 0, 0, d, 0, 0);
          c.drawImage(spr, x - sz, y - sz, sz * 2, sz * 2);
        }
        continue;
      }
      const css = `rgb(${(r * 255) | 0},${(g * 255) | 0},${(bl * 255) | 0})`;
      if (sh === 3) {
        c.setTransform(d, 0, 0, d, 0, 0);
        c.strokeStyle = css;
        c.lineWidth = Math.max(1, sz * B[b + 6] * 1.6);
        c.beginPath(); c.arc(x, y, sz * 0.84, 0, Math.PI * 2); c.stroke();
      } else if (sh === 4) {
        c.setTransform(d, 0, 0, d, 0, 0);
        const hw = B[b + 3] * k, hh = B[b + 4] * k, rad = Math.min(B[b + 6] * k, hw, hh);
        c.strokeStyle = css;
        c.globalAlpha = a * 0.25; c.lineWidth = Math.max(2, sz * 0.5); rrect(c, x - hw, y - hh, hw * 2, hh * 2, rad); c.stroke();
        c.globalAlpha = a; c.lineWidth = 1.6; rrect(c, x - hw, y - hh, hw * 2, hh * 2, rad); c.stroke();
      } else if (sh === 5) {
        const ro = B[b + 8], f = B[b + 14], co = Math.cos(ro), si = Math.sin(ro);
        c.setTransform(d * co * f, d * si * f, -d * si, d * co, d * x, d * y);
        c.fillStyle = css; c.fillRect(-sz, -sz * 0.5, sz * 2, sz);
      } else {
        const f = B[b + 14];
        c.setTransform(d * f, 0, 0, d, d * x, d * y);
        c.fillStyle = css; c.beginPath(); c.arc(0, 0, sz, 0, Math.PI * 2); c.fill();
        c.fillStyle = "rgba(255,240,200,0.55)"; c.beginPath(); c.arc(-sz * 0.25, -sz * 0.25, sz * 0.45, 0, Math.PI * 2); c.fill();
      }
    }
    c.globalAlpha = 1;
    c.globalCompositeOperation = "source-over";
    c.setTransform(1, 0, 0, 1, 0, 0);
  }

  count(n) { return Math.max(1, Math.round(n * this.quality)); }

  burst(x, y, o = {}) {
    const at = o.at || performance.now(), n = this.count(o.count || 40), cols = o.colors || [o.color || PALETTE.gold];
    const sp = o.speed || 420;
    for (let k = 0; k < n; k++) {
      const ang = o.angle !== undefined ? o.angle + rnd(-(o.spread || 0.6), o.spread || 0.6) : Math.random() * Math.PI * 2;
      const v = sp * (o.even ? rnd(0.85, 1) : Math.pow(Math.random(), 0.5));
      const zz = o.z3d ? rnd(-1, 1) * v * 0.8 : 0;
      this.spawn({ x, y, at: at + (o.jitter ? Math.random() * o.jitter : 0), vx: Math.cos(ang) * v, vy: Math.sin(ang) * v, vz: zz,
        life: rnd(0.6, 1) * (o.life || 700), size: rnd(0.7, 1.2) * (o.size || 3.2), size1: o.size1, color: pick(cols),
        color2: o.color2, drag: o.drag !== undefined ? o.drag : 0.08, grav: o.grav !== undefined ? o.grav : 260,
        stretch: o.stretch !== undefined ? o.stretch : 1.2, shape: o.shape !== undefined ? o.shape : SHAPE.spark,
        flick: o.flick || 0.15 });
    }
    if (o.flash !== false) this.spawn({ x, y, at, life: 220, size: (o.flashSize || 26), size1: (o.flashSize || 26) * 1.6, color: o.flashColor || PALETTE.white, alpha: 0.55, shape: SHAPE.dot, fadeIn: 0.02 });
    return at;
  }

  ring(x, y, o = {}) {
    const at = o.at || performance.now();
    this.spawn({ x, y, at, life: o.life || 650, size: o.from || 8, size1: o.to || 90, color: o.color || PALETTE.gold,
      alpha: o.alpha || 0.9, shape: SHAPE.ring, geo: o.thick || 0.07, fadeIn: 0.04 });
    return at;
  }

  frame(r, o = {}) {
    const at = o.at || performance.now();
    if (!r || r.width < 2 || r.height < 2) return at;
    this.spawn({ x: r.left + r.width / 2, y: r.top + r.height / 2, at, hw: r.width / 2 + (o.pad || 3), hh: r.height / 2 + (o.pad || 3),
      size: o.glow || 14, size1: o.glow1 !== undefined ? o.glow1 : (o.glow || 14) * 1.8, geo: o.radius !== undefined ? o.radius : Math.min(12, r.height / 2),
      color: o.color || PALETTE.gold, alpha: o.alpha || 0.9, life: o.life || 900, shape: SHAPE.frame, fadeIn: 0.06 });
    return at;
  }

  glints(r, o = {}) {
    const at = o.at || performance.now(), n = this.count(o.count || 10);
    for (let k = 0; k < n; k++) {
      this.spawn({ x: r.left + Math.random() * r.width, y: r.top + Math.random() * r.height, at: at + Math.random() * (o.spread || 260),
        vy: -rnd(10, 40), life: rnd(350, 700), size: rnd(4, 9) * (o.scale || 1), size1: 0, color: pick(o.colors || [o.color || PALETTE.gold2]),
        shape: SHAPE.glint, fadeIn: 0.3 });
    }
    return at;
  }

  sweep(r, o = {}) {
    const at = o.at || performance.now(), dur = o.dur || 520, n = this.count(o.count || 26);
    const per = 2 * (r.width + r.height);
    for (let k = 0; k < n; k++) {
      const u = k / n, d = u * per;
      let x, y;
      if (d < r.width) { x = r.left + d; y = r.top; }
      else if (d < r.width + r.height) { x = r.right; y = r.top + d - r.width; }
      else if (d < 2 * r.width + r.height) { x = r.right - (d - r.width - r.height); y = r.bottom; }
      else { x = r.left; y = r.bottom - (d - 2 * r.width - r.height); }
      this.spawn({ x, y, at: at + u * dur, life: 420, size: o.size || 2.4, size1: 0.5, color: o.color || PALETTE.cyan,
        vx: rnd(-20, 20), vy: rnd(-20, 20), shape: SHAPE.dot, fadeIn: 0.02 });
    }
    return at + dur;
  }

  comet(from, to, o = {}) {
    const at = o.at || performance.now();
    const dx = to.x - from.x, dy = to.y - from.y, dist = Math.hypot(dx, dy);
    const dur = o.dur || Math.min(700, Math.max(180, dist * 0.55));
    const arc = (o.arc !== undefined ? o.arc : 0.22) * dist * (Math.random() < 0.5 ? -1 : 1);
    const cx = (from.x + to.x) / 2 - dy / (dist || 1) * arc, cy = (from.y + to.y) / 2 + dx / (dist || 1) * arc;
    const col = o.color || PALETTE.gold, end = at + dur;
    let lx = from.x, ly = from.y, done = false;
    const self = this;
    this.addEmitter({ step(now) {
      if (now < at) return true;
      const u = Math.min(1, (now - at) / dur), e = u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2;
      const x = (1 - e) * (1 - e) * from.x + 2 * (1 - e) * e * cx + e * e * to.x;
      const y = (1 - e) * (1 - e) * from.y + 2 * (1 - e) * e * cy + e * e * to.y;
      const seg = Math.hypot(x - lx, y - ly), steps = Math.max(1, Math.min(8, Math.ceil(seg / 6)));
      for (let k = 1; k <= steps; k++) {
        const px = lx + (x - lx) * k / steps, py = ly + (y - ly) * k / steps;
        self.spawn({ x: px, y: py, at: now, life: 260, size: o.size || 5, size1: 0.6, color: col, alpha: 0.85, shape: SHAPE.dot, fadeIn: 0 });
        if (Math.random() < 0.35 * self.quality) self.spawn({ x: px, y: py, at: now, vx: rnd(-60, 60), vy: rnd(-60, 60), life: rnd(250, 450),
          size: 1.6, size1: 0.3, color: o.color2 || PALETTE.white, shape: SHAPE.spark, stretch: 0.6, grav: 80 });
      }
      lx = x; ly = y;
      if (u >= 1 && !done) { done = true; if (o.onArrive) o.onArrive(end); return false; }
      return true;
    } });
    return end;
  }

  firework(x, y, o = {}) {
    const at = o.at || performance.now();
    const rise = o.rise !== undefined ? o.rise : 650;
    const burstAt = at + rise;
    const cols = o.colors || [pick([PALETTE.gold2, PALETTE.green, PALETTE.cyan, PALETTE.violet, PALETTE.red, PALETTE.blue])];
    if (rise > 0) {
      const sx = x + rnd(-40, 40), sy = Math.max(y + 160, (o.fromY || window.innerHeight) + 10);
      this.comet({ x: sx, y: sy }, { x, y }, { at, dur: rise, arc: 0.05, size: 3.2, color: PALETTE.gold2, color2: PALETTE.ember });
    }
    const n = this.count(o.count || 160), speed = o.speed || 330;
    for (let k = 0; k < n; k++) {
      const u = Math.random() * 2 - 1, th = Math.random() * Math.PI * 2, s = Math.sqrt(1 - u * u);
      const v = speed * rnd(0.88, 1.05);
      const c = cols[k % cols.length];
      this.spawn({ x, y, z: 0, at: burstAt, vx: s * Math.cos(th) * v, vy: s * Math.sin(th) * v, vz: u * v,
        life: rnd(1100, 1700), size: rnd(3, 4.4), size1: 0.8, color: c, color2: o.ember || PALETTE.ember, drag: 0.22, grav: 95,
        stretch: 1.1, shape: SHAPE.spark, flick: 0.25, fadeIn: 0.02 });
    }
    this.spawn({ x, y, at: burstAt, life: 300, size: 60, size1: 110, color: PALETTE.white, alpha: 0.5, shape: SHAPE.dot, fadeIn: 0.01 });
    this.ring(x, y, { at: burstAt, from: 10, to: speed * 0.85, life: 700, color: cols[0], thick: 0.05, alpha: 0.55 });
    const crackles = [];
    const nc = o.crackle === false ? 0 : this.count(o.crackles || 22);
    const lnD = Math.log(0.22);
    for (let k = 0; k < nc; k++) {
      const t = rnd(380, 1050), ts = t / 1000;
      const dist = speed * (Math.exp(lnD * ts) - 1) / lnD * rnd(0.5, 1);
      const ang = Math.random() * Math.PI * 2;
      const cx = x + Math.cos(ang) * dist, cy = y + Math.sin(ang) * dist + 0.5 * 95 * ts * ts;
      crackles.push({ t: burstAt + t, x: cx, y: cy });
      this.spawn({ x: cx, y: cy, at: burstAt + t, life: rnd(90, 160), size: rnd(5, 9), size1: 1, color: PALETTE.white, shape: SHAPE.glint, fadeIn: 0.01 });
    }
    crackles.sort((a, b) => a.t - b.t);
    return { burstAt, crackles };
  }

  coins(x, y, o = {}) {
    const at = o.at || performance.now(), n = this.count(o.count || 14);
    const times = [];
    for (let k = 0; k < n; k++) {
      const t = at + k * (o.stagger || 28);
      times.push(t);
      this.spawn({ x: x + rnd(-6, 6), y, at: t, vx: rnd(-170, 170), vy: -rnd(380, 640), life: rnd(900, 1300), size: rnd(5.5, 8),
        size1: 4, color: PALETTE.gold, drag: 0.6, grav: 1250, shape: SHAPE.coin, rot: Math.random() * 6, vrot: rnd(8, 16) * (Math.random() < 0.5 ? -1 : 1),
        flip: true, solid: 0.85, fadeIn: 0.01 });
      this.spawn({ x, y, at: t, life: 260, size: 10, size1: 1, color: PALETTE.gold2, vx: rnd(-40, 40), vy: -rnd(60, 160), shape: SHAPE.glint });
    }
    return times;
  }

  confetti(x, y, o = {}) {
    const at = o.at || performance.now(), n = this.count(o.count || 60);
    const cols = o.colors || [PALETTE.gold, PALETTE.green, PALETTE.blue, PALETTE.violet, PALETTE.red, PALETTE.cyan];
    for (let k = 0; k < n; k++) {
      const ang = -Math.PI / 2 + rnd(-(o.spread || 1.1), o.spread || 1.1), v = rnd(320, 720);
      this.spawn({ x, y, at: at + Math.random() * 40, vx: Math.cos(ang) * v, vy: Math.sin(ang) * v, life: rnd(1300, 2100),
        size: rnd(3.5, 5.5), size1: 3, color: pick(cols), drag: 0.18, grav: 520, shape: SHAPE.confetti,
        rot: Math.random() * 6, vrot: rnd(-9, 9), flip: true, solid: 0.9, fadeIn: 0.01 });
    }
    return at;
  }

  aura(resolve, o = {}) {
    const self = this;
    let rect = null, lastSeen = performance.now(), frame = 0, stopped = false, acc = 0;
    const h = { o: { rate: 14, color: PALETTE.violet, kind: "motes", linger: 2000, ...o }, stop() { stopped = true; }, set(p) { Object.assign(h.o, p); } };
    this.addEmitter({ step(now, dt) {
      if (stopped) return false;
      if (frame++ % 6 === 0) {
        const el = resolve();
        rect = el && el.isConnected ? el.getBoundingClientRect() : null;
        if (rect && (rect.width < 2 || rect.bottom < 0 || rect.top > self.h)) rect = null;
        if (rect) lastSeen = now;
      }
      if (!rect) return now - lastSeen < h.o.linger;
      acc += dt * h.o.rate * self.quality;
      while (acc >= 1) {
        acc -= 1;
        const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
        if (h.o.kind === "trickle") {
          const x = rect.left + Math.random() * rect.width;
          self.spawn({ x, y: rect.top - rnd(10, 26), vy: rnd(40, 80), life: rnd(400, 650), size: rnd(1.4, 2.4), size1: 0.6,
            color: h.o.color, alpha: 0.8, shape: SHAPE.dot, fadeIn: 0.25 });
        } else {
          const ang = Math.random() * Math.PI * 2, rx = rect.width / 2 + 6, ry = rect.height / 2 + 6;
          const x = cx + Math.cos(ang) * rx, y = cy + Math.sin(ang) * ry;
          self.spawn({ x, y, vx: -Math.sin(ang) * 26, vy: Math.cos(ang) * 26 - 8, life: rnd(600, 1100), size: rnd(1.3, 2.3), size1: 0.4,
            color: h.o.color, alpha: 0.75, shape: SHAPE.dot, fadeIn: 0.3 });
        }
      }
      return true;
    } });
    return h;
  }
}
