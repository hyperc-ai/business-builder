'use strict';
// The desktop's own settings: <userData>/desktop.json. Nothing secret is ever kept here: keys are the app's vault's.
// Every write is atomic (a temporary file in the same folder, fsync, rename), and a setting changes in memory only
// once it is on disk, so a full disk never leaves the menus saying what the file does not.

const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const FILE = 'desktop.json';
const DEFAULTS = Object.freeze({
  launchAtLogin: false, // start with the computer, in the tray
  keepAwake: true, // no sleep while robots work
  tellUpdates: true, // ask once a day whether a newer version is out
  updateTold: '', // the newest version the member was told about
  versionKind: '', // "<version> stable" or "<version> preview": what the version that runs was published as
  trayHintShown: false, // "it keeps running" was said once
  bounds: null, // the main window's last place {x, y, width, height}
});

/** rename(), retried briefly: on Windows a virus scanner or indexer can hold the target for a moment. */
function renameWithRetry(from, to) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      fs.renameSync(from, to);
      return;
    } catch (err) {
      if (attempt >= 4 || !['EPERM', 'EACCES', 'EBUSY'].includes(err.code)) throw err;
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25 * (attempt + 1));
    }
  }
}

function writeAtomic(file, text) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const tmp = path.join(path.dirname(file), `.${path.basename(file)}.${crypto.randomBytes(6).toString('hex')}.tmp`);
  try {
    const fd = fs.openSync(tmp, 'wx', 0o600);
    try {
      fs.writeFileSync(fd, text, 'utf8');
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    renameWithRetry(tmp, file);
  } catch (err) {
    fs.rmSync(tmp, { force: true });
    throw err;
  }
}

function validBounds(b) {
  return Boolean(b) && typeof b === 'object' && ['x', 'y', 'width', 'height'].every((k) => Number.isInteger(b[k])) && b.width >= 300 && b.height >= 200;
}

class Store {
  constructor({ dir, log = () => {} }) {
    this.file = path.join(dir, FILE);
    this.log = log;
    this.data = { ...DEFAULTS };
  }

  load() {
    let raw;
    try {
      raw = fs.readFileSync(this.file, 'utf8');
    } catch (err) {
      if (err.code !== 'ENOENT') this.log('warn', `settings could not be read (${err.code}); using the defaults`);
      return this;
    }
    let saved = null;
    try {
      saved = JSON.parse(raw);
    } catch {
      // handled below, with a file that holds something else than settings
    }
    if (!saved || typeof saved !== 'object' || Array.isArray(saved)) {
      try {
        fs.renameSync(this.file, `${this.file}.damaged`);
      } catch {
        // the defaults hold either way
      }
      this.log('warn', 'settings were damaged and were set aside; using the defaults');
      return this;
    }
    for (const [key, value] of Object.entries(DEFAULTS)) {
      if (key === 'bounds') this.data.bounds = validBounds(saved.bounds) ? saved.bounds : null;
      else if (typeof saved[key] === typeof value) this.data[key] = saved[key];
    }
    return this;
  }

  get(key) {
    return this.data[key];
  }

  /** Save one setting. False when it could not be written: the old value stays, on disk and here. */
  set(key, value) {
    if (!Object.hasOwn(DEFAULTS, key)) throw new TypeError(`no setting named ${key}`);
    const next = { ...this.data, [key]: value };
    try {
      writeAtomic(this.file, `${JSON.stringify(next, null, 2)}\n`);
    } catch (err) {
      this.log('warn', `settings could not be saved (${err.code || err.message})`);
      return false;
    }
    this.data = next;
    return true;
  }
}

module.exports = { Store, writeAtomic, DEFAULTS };
