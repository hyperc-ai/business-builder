
const finite = v => typeof v === "number" && Number.isFinite(v);

function order(items) {
  return items
    .filter(it => it && finite(it.value) && it.value > 0)
    .map(it => ({ key: it.key, value: it.value }))
    .sort((a, b) => (b.value - a.value) || (String(a.key) < String(b.key) ? -1 : String(a.key) > String(b.key) ? 1 : 0));
}

function worst(areas, side) {
  if (!areas.length) return Infinity;
  let s = 0, lo = Infinity, hi = 0;
  for (const a of areas) { s += a; if (a < lo) lo = a; if (a > hi) hi = a; }
  const s2 = s * s, w2 = side * side;
  return Math.max((w2 * hi) / s2, s2 / (w2 * lo));
}

function place(row, r, out) {
  const s = row.reduce((t, it) => t + it.area, 0);
  if (r.w >= r.h) {
    const cw = r.h > 0 ? s / r.h : 0;
    let y = r.y;
    row.forEach((it, i) => {
      const h = i === row.length - 1 ? r.y + r.h - y : (cw > 0 ? it.area / cw : 0);
      out.push({ key: it.key, x: r.x, y, w: cw, h });
      y += h;
    });
    return { x: r.x + cw, y: r.y, w: Math.max(0, r.w - cw), h: r.h };
  }
  const rh = r.w > 0 ? s / r.w : 0;
  let x = r.x;
  row.forEach((it, i) => {
    const w = i === row.length - 1 ? r.x + r.w - x : (rh > 0 ? it.area / rh : 0);
    out.push({ key: it.key, x, y: r.y, w, h: rh });
    x += w;
  });
  return { x: r.x, y: r.y + rh, w: r.w, h: Math.max(0, r.h - rh) };
}

export function squarify(items, rect) {
  const list = order(items || []);
  const r0 = { x: +rect.x || 0, y: +rect.y || 0, w: Math.max(0, +rect.w || 0), h: Math.max(0, +rect.h || 0) };
  const total = list.reduce((t, it) => t + it.value, 0);
  if (!list.length || !(total > 0) || !(r0.w > 0) || !(r0.h > 0)) return [];
  const scale = (r0.w * r0.h) / total;
  const todo = list.map(it => ({ key: it.key, area: it.value * scale }));
  const out = [];
  let r = r0, row = [];
  for (let i = 0; i < todo.length;) {
    const side = Math.min(r.w, r.h);
    const areas = row.map(it => it.area);
    if (!row.length || worst(areas, side) >= worst([...areas, todo[i].area], side)) {
      row.push(todo[i]);
      i += 1;
    } else {
      r = place(row, r, out);
      row = [];
    }
  }
  if (row.length) {
    const s = row.reduce((t, it) => t + it.area, 0);
    const fill = r.w * r.h;
    if (fill > 0 && s > 0) row.forEach(it => { it.area *= fill / s; });
    place(row, r, out);
  }
  return out;
}

export function nested(groups, rect, { header = 0, pad = 0, gap = 0, minGroup = null } = {}) {
  const sums = new Map(), byKey = new Map();
  for (const g of groups || []) {
    if (!g || byKey.has(g.key)) continue;
    byKey.set(g.key, g);
    const s = (g.tiles || []).reduce((t, it) => t + (it && finite(it.value) && it.value > 0 ? it.value : 0), 0);
    if (s > 0) sums.set(g.key, s);
  }
  const weight = new Map(sums);
  const lay = () => squarify([...weight].map(([key, value]) => ({ key, value })), rect);
  let boxes = lay();
  if (minGroup && boxes.length > 1) {
    const mw = (+minGroup.w || 0) + gap, mh = (+minGroup.h || 0) + gap;
    for (let round = 0; round < 8; round++) {
      const short = boxes.filter(b => b.w < mw - 1e-9 || b.h < mh - 1e-9);
      if (!short.length || short.length === boxes.length) break;
      for (const b of short) {
        const need = Math.max(mw / Math.max(b.w, 1), mh / Math.max(b.h, 1));
        weight.set(b.key, weight.get(b.key) * Math.min(3, Math.max(1.25, need)));
      }
      boxes = lay();
    }
  }
  const g2 = gap > 0 ? gap / 2 : 0;
  return boxes.map(b0 => {
    const b = g2 && b0.w > 2 * gap && b0.h > 2 * gap
      ? { ...b0, x: b0.x + g2, y: b0.y + g2, w: b0.w - gap, h: b0.h - gap } : b0;
    const hd = header > 0 && b.h >= 2 * header ? header : 0;
    const p = pad > 0 && b.w > 4 * pad && b.h - hd > 4 * pad ? pad : 0;
    const inner = { x: b.x + p, y: b.y + hd, w: Math.max(0, b.w - 2 * p), h: Math.max(0, b.h - hd - p) };
    return { ...b, header: hd, tiles: squarify(byKey.get(b.key).tiles, inner) };
  });
}

export const ALPHA_MIN = 16, ALPHA_MAX = 50;
export function alpha(change) {
  return finite(change) ? Math.round(ALPHA_MIN + (ALPHA_MAX - ALPHA_MIN) * Math.min(1, Math.abs(change) / 0.5)) : ALPHA_MIN;
}
