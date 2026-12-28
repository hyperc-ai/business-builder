'use strict';
// Files that never grow without end. `RollingFile` appends text and keeps one earlier file; `createLogger` writes the
// desktop's own lines through it. What the backend prints goes through a second RollingFile (main.js).

const fs = require('node:fs');
const path = require('node:path');

const LEVELS = { debug: 10, info: 20, warn: 30, error: 40 };

class RollingFile {
  constructor(file, { maxBytes = 2 * 1024 * 1024 } = {}) {
    this.file = file;
    this.maxBytes = maxBytes;
    this.size = 0;
    try {
      fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
      this.size = fs.statSync(file).size;
    } catch {
      // no file yet, or a folder that cannot be made: write() copes with both
    }
  }

  /** Append; never throws, since logging must not break the app (a full disk, a folder taken away). */
  write(data) {
    const bytes = Buffer.isBuffer(data) ? data : Buffer.from(String(data));
    try {
      if (this.size && this.size + bytes.length > this.maxBytes) {
        fs.renameSync(this.file, `${this.file}.1`);
        this.size = 0;
      }
      fs.appendFileSync(this.file, bytes, { mode: 0o600 });
      this.size += bytes.length;
    } catch {
      // nothing better to do with it
    }
  }
}

/** log(level, message), and log.info(message) and so on. Lines are text the app composes itself, never request bodies. */
function createLogger({ dir, name = 'desktop.log', level = 'info', echo = false } = {}) {
  const threshold = LEVELS[level] || LEVELS.info;
  const out = dir ? new RollingFile(path.join(dir, name)) : null;

  function log(lvl, message) {
    if ((LEVELS[lvl] || LEVELS.info) < threshold) return;
    // eslint-disable-next-line no-control-regex
    const text = String(message).replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, ' ');
    const line = `${new Date().toISOString()} ${lvl.toUpperCase().padEnd(5)} ${text}\n`;
    if (echo) {
      try {
        process.stderr.write(line);
      } catch {
        // a closed console
      }
    }
    if (out) out.write(line);
  }
  for (const lvl of Object.keys(LEVELS)) log[lvl] = (message) => log(lvl, message);
  log.file = out ? out.file : null;
  return log;
}

module.exports = { createLogger, RollingFile };
