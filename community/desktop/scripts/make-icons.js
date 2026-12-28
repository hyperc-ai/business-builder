#!/usr/bin/env node
'use strict';
// Draws every icon: the app's own mark (.brandmark in bizbuilder/static/index.html, a bold gold Ċ) on a dark rounded
// square, on a 32 by 32 grid. Drawn, not set in a font, so that it is one and the same everywhere; src/ui/status.html has
// it as SVG. Plain Node, no image library; the files are committed, and test/packaging.test.js checks them.
//   packaging/icon.icns, packaging/icon.ico, packaging/icons/<n>x<n>.png    for the installers (macOS, Windows, Linux)
//   assets/icon.png, assets/tray.png, assets/tray@2x.png, assets/tray.ico    for the running app
// Run: npm run icons

const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const ROOT = path.join(__dirname, '..');
const DARK = [0x0b, 0x10, 0x19];
const GOLD = [0xe9, 0xaf, 0x45];
const RADIUS = 7;
const C = { x: 16.4, y: 18.4, r: 6.6, half: 1.9, open: Math.PI / 4 }; // a ring, open to the right by `open` up and down
const DOT = { x: 16.4, y: 6.8, r: 2.2 };

// ---- the mark ------------------------------------------------------------------------------------------------------

function inSquare(x, y) {
  if (x < 0 || y < 0 || x > 32 || y > 32) return false;
  const dx = x - Math.min(Math.max(x, RADIUS), 32 - RADIUS);
  const dy = y - Math.min(Math.max(y, RADIUS), 32 - RADIUS);
  return dx * dx + dy * dy <= RADIUS * RADIUS;
}

/** On the letter: the dot, or the ring with its round ends. */
function inMark(x, y) {
  if (Math.hypot(x - DOT.x, y - DOT.y) <= DOT.r) return true;
  const angle = Math.atan2(y - C.y, x - C.x);
  const nearest = Math.abs(angle) < C.open ? Math.sign(angle || 1) * C.open : angle;
  return Math.hypot(x - C.x - C.r * Math.cos(nearest), y - C.y - C.r * Math.sin(nearest)) <= C.half;
}

/** RGBA pixels. `margin` is the share left empty on each side: macOS wants one, the others do not. */
function draw(size, margin = 0) {
  const n = size >= 256 ? 4 : 8; // samples per pixel and side
  const out = Buffer.alloc(size * size * 4);
  const scale = 32 / (size * (1 - 2 * margin));
  const offset = size * margin;
  for (let py = 0; py < size; py += 1) {
    for (let px = 0; px < size; px += 1) {
      let square = 0;
      let gold = 0;
      for (let i = 0; i < n * n; i += 1) {
        const x = (px + ((i % n) + 0.5) / n - offset) * scale;
        const y = (py + (Math.floor(i / n) + 0.5) / n - offset) * scale;
        if (!inSquare(x, y)) continue;
        square += 1;
        if (inMark(x, y)) gold += 1;
      }
      if (!square) continue;
      const at = (py * size + px) * 4;
      for (let c = 0; c < 3; c += 1) out[at + c] = Math.round(DARK[c] + ((GOLD[c] - DARK[c]) * gold) / square);
      out[at + 3] = Math.round((255 * square) / (n * n));
    }
  }
  return out;
}

// ---- the files -----------------------------------------------------------------------------------------------------

function chunk(type, data) {
  const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
  const out = Buffer.alloc(body.length + 8);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(zlib.crc32(body), body.length + 4);
  return out;
}

function png(size, margin) {
  const pixels = draw(size, margin);
  const rows = Buffer.alloc((size * 4 + 1) * size); // each row starts with filter 0
  for (let y = 0; y < size; y += 1) pixels.copy(rows, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4);
  const head = Buffer.alloc(13);
  head.writeUInt32BE(size, 0);
  head.writeUInt32BE(size, 4);
  head.set([8, 6, 0, 0, 0], 8); // 8 bits, RGBA
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', head), chunk('IDAT', zlib.deflateSync(rows, { level: 9 })), chunk('IEND', Buffer.alloc(0))]);
}

/** A Windows icon: PNG images inside, which every Windows since Vista reads. */
function ico(sizes) {
  const images = sizes.map((size) => png(size));
  const head = Buffer.alloc(6 + 16 * sizes.length);
  head.writeUInt16LE(1, 2);
  head.writeUInt16LE(sizes.length, 4);
  let at = head.length;
  sizes.forEach((size, i) => {
    const entry = 6 + 16 * i;
    head[entry] = size % 256; // 256 is written as 0
    head[entry + 1] = size % 256;
    head.writeUInt16LE(1, entry + 4);
    head.writeUInt16LE(32, entry + 6);
    head.writeUInt32LE(images[i].length, entry + 8);
    head.writeUInt32LE(at, entry + 12);
    at += images[i].length;
  });
  return Buffer.concat([head, ...images]);
}

/** A macOS icon: each kind is a size, some of them for screens with twice the pixels. */
const ICNS = [['icp4', 16], ['icp5', 32], ['ic07', 128], ['ic08', 256], ['ic09', 512], ['ic10', 1024], ['ic11', 32], ['ic12', 64], ['ic13', 256], ['ic14', 512]];
const MAC_MARGIN = 100 / 1024;

function icns() {
  const parts = ICNS.map(([type, size]) => {
    const image = png(size, MAC_MARGIN);
    const head = Buffer.alloc(8);
    head.write(type, 0, 'latin1');
    head.writeUInt32BE(image.length + 8, 4);
    return Buffer.concat([head, image]);
  });
  const body = Buffer.concat(parts);
  const head = Buffer.alloc(8);
  head.write('icns', 0, 'latin1');
  head.writeUInt32BE(body.length + 8, 4);
  return Buffer.concat([head, body]);
}

function main() {
  const files = {
    'packaging/icon.icns': icns(),
    'packaging/icon.ico': ico([16, 24, 32, 48, 64, 128, 256]),
    'assets/icon.png': png(256),
    'assets/tray.png': png(32),
    'assets/tray@2x.png': png(64),
    'assets/tray.ico': ico([16, 20, 24, 32, 48]),
  };
  for (const size of [16, 24, 32, 48, 64, 96, 128, 256, 512]) files[`packaging/icons/${size}x${size}.png`] = png(size);
  for (const [name, data] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(ROOT, name)), { recursive: true });
    fs.writeFileSync(path.join(ROOT, name), data);
    process.stdout.write(`${name} ${data.length}\n`);
  }
}

if (require.main === module) main();

module.exports = { png, ico, icns, draw, ICNS, C, DOT };
