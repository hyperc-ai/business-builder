'use strict';
// Where the app's own Python is, and how it is started.
//
//   installed         <resources>/runtime, as community/runtime built it (runtime.json names its parts)
//   an AppImage       the same, copied once to the user's data folder first: an AppImage is mounted at a new path at
//                     every start, while the app writes its Python's path into robots' scripts and environments
//   a source checkout HCB_COMMUNITY_RUNTIME (a built runtime) or HCB_COMMUNITY_PYTHON (any Python with the packages)

const { execFile } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { MARK } = require('./processes');
const { writeAtomic } = require('./store');

const MANIFEST = 'runtime.json';
const STAMP = 'runtime-id.json'; // beside the packed runtime, written by scripts/after-pack.js: {id, files, bytes, app}
const DONE = '.unpacked.json'; // the same, inside a complete copy; written last
const SPARE = 200 * 1024 * 1024; // left free on the member's disk after a copy

/** A problem with words for the member; `code` picks the page's title (words.js). */
class RuntimeProblem extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

const REINSTALL = 'A part of the app is missing. Install it again from where you got it. Your businesses are kept in another folder.';

/** {dir, python} of a runtime folder. */
function readRuntime(dir) {
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(dir, MANIFEST), 'utf8'));
  } catch (err) {
    throw new RuntimeProblem('runtime', `${REINSTALL} (${MANIFEST}: ${err.code || 'damaged'})`);
  }
  const name = manifest && typeof manifest.python === 'string' ? manifest.python : '';
  const python = path.resolve(dir, name);
  if (!name || !python.startsWith(path.resolve(dir) + path.sep) || !fs.existsSync(python)) {
    throw new RuntimeProblem('runtime', `${REINSTALL} (python)`);
  }
  return { dir: path.resolve(dir), python };
}

/** Whether this is an AppImage's mounted copy. APPIMAGE alone is no proof: a program started from one inherits it. */
function inAppImage(resourcesPath, env, platform = process.platform) {
  return platform === 'linux' && Boolean(env.APPIMAGE) && Boolean(env.APPDIR) && within(resourcesPath, env.APPDIR);
}

function within(file, dir) {
  const rel = path.relative(path.resolve(dir), path.resolve(file));
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel));
}

/** ~/.local/share/hyperc-business-builder (no space in it: script lines that start with "#!" cannot hold one). */
function dataDir(env = process.env) {
  const base = env.XDG_DATA_HOME && path.isAbsolute(env.XDG_DATA_HOME) ? env.XDG_DATA_HOME : path.join(os.homedir(), '.local', 'share');
  return path.join(base, 'hyperc-business-builder');
}

/**
 * Find the runtime and make it ready. `progress(0..1)` is called while an AppImage's copy is made; `again` makes a new
 * one even where a finished one lies.
 * @returns {{dir: string|null, python: string, copied: boolean|undefined}}
 */
async function locate({ packaged, resourcesPath, env = process.env, progress = () => {}, signal, again = false, log = () => {} }) {
  if (packaged) {
    const packed = path.join(resourcesPath, 'runtime');
    if (!inAppImage(resourcesPath, env)) return readRuntime(packed);
    const copy = (anew) => unpack({ from: packed, stamp: path.join(resourcesPath, STAMP), root: path.join(dataDir(env), 'runtime'), progress, signal, again: anew, log });
    const dir = await copy(again);
    try {
      return { ...readRuntime(dir), copied: true };
    } catch (err) {
      log('warn', `the copied runtime is damaged and is made again: ${err.message}`);
      return { ...readRuntime(await copy(true)), copied: true };
    }
  }
  if (env.HCB_COMMUNITY_RUNTIME) return readRuntime(env.HCB_COMMUNITY_RUNTIME);
  if (env.HCB_COMMUNITY_PYTHON) return { dir: null, python: env.HCB_COMMUNITY_PYTHON };
  throw new RuntimeProblem('runtime', 'This is a source checkout. Set HCB_COMMUNITY_PYTHON to a Python that has the packages, or HCB_COMMUNITY_RUNTIME to a built runtime, then start again.');
}

/** Which app and runtime are installed now, as one text; null where nothing says it (Windows, macOS, a checkout). */
function installed(resourcesPath) {
  const stamp = readJson(path.join(resourcesPath, STAMP));
  return stamp && stamp.id ? `${stamp.app} ${stamp.id}` : null;
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
}

/**
 * The runtime at <root>/current, copied there when this version is not the one inside. The path stays the same from
 * version to version, so the scripts and environments that name its Python outlive an update. The copy is made beside
 * it and renamed at the end: a start that is cut short leaves the old one, or none, but never half of one. `signal`
 * cuts it short; without it Electron's end would wait for the last file. `again`: also when this version is inside.
 */
async function unpack({ from, stamp, root, progress = () => {}, signal, again = false, log = () => {}, freeBytes = freeOn, sync = syncDisk }) {
  const want = readJson(stamp);
  if (!want || !want.id || !(want.bytes > 0) || !(want.files > 0)) throw new RuntimeProblem('runtime', `${REINSTALL} (${STAMP})`);
  const current = path.join(root, 'current');
  fs.mkdirSync(root, { recursive: true, mode: 0o700 });
  const have = readJson(path.join(current, DONE));
  for (const name of fs.readdirSync(root)) {
    if (name !== 'current') await fs.promises.rm(path.join(root, name), { recursive: true, force: true });
  }
  if (!again && have && have.id === want.id) return current;

  const need = want.bytes + SPARE;
  if (freeBytes(root) < need && fs.existsSync(current)) await fs.promises.rm(current, { recursive: true, force: true });
  const free = freeBytes(root);
  if (free < need) {
    throw new RuntimeProblem('space', `It needs ${gb(need)} free in ${root}, and ${gb(free)} is free. Make room on this disk, then press Try again.`);
  }

  log('info', `unpacking the runtime ${want.id.slice(0, 12)} (${gb(want.bytes)}) to ${current}`);
  const fresh = path.join(root, `new-${process.pid}`);
  let files = 0;
  progress(0);
  try {
    await fs.promises.cp(from, fresh, {
      recursive: true,
      verbatimSymlinks: true, // links inside the runtime are relative; made absolute, they would point into the mount
      preserveTimestamps: true, // compiled Python files are valid only for the date of their source
      filter: () => {
        if (signal) signal.throwIfAborted();
        files += 1;
        if (files % 50 === 0) progress(Math.min(0.99, files / want.files));
        return true;
      },
    });
    await sync(fresh, signal).catch((err) => log('warn', `the copy could not be forced to the disk: ${err.message}`));
    if (signal) signal.throwIfAborted();
    writeAtomic(path.join(fresh, DONE), JSON.stringify(want));
    const old = path.join(root, `old-${process.pid}`);
    if (fs.existsSync(current)) fs.renameSync(current, old);
    fs.renameSync(fresh, current);
    await fs.promises.rm(old, { recursive: true, force: true });
  } catch (err) {
    await fs.promises.rm(fresh, { recursive: true, force: true }).catch(() => {});
    if (signal && signal.aborted) throw err;
    if (err.code === 'ENOSPC' || err.code === 'EDQUOT') throw new RuntimeProblem('space', `This disk is full. Make ${gb(need)} free in ${root}, then press Try again.`);
    throw new RuntimeProblem('runtime', `The app's parts could not be copied to ${root} (${err.code || err.message}). Check that you may write there, then press Try again.`);
  }
  progress(1);
  return current;
}

/** Everything written to the disk of `dir`, really: a power cut would else leave empty files under a valid mark. */
function syncDisk(dir, signal) {
  return new Promise((resolve, reject) => {
    execFile('sync', ['-f', dir], { timeout: 180000, signal }, (err) => (err ? reject(err) : resolve()));
  });
}

function freeOn(dir) {
  const s = fs.statfsSync(dir);
  return s.bavail * s.bsize;
}

function gb(bytes) {
  return `${(bytes / 1e9).toFixed(1)} GB`;
}

const LISTS = ['PATH', 'LD_LIBRARY_PATH', 'XDG_DATA_DIRS', 'GSETTINGS_SCHEMA_DIR'];

/** Take an AppImage's folders out of the search paths of `env`: they are for this program alone, and go when it ends. */
function dropMount(env, mount) {
  if (!mount) return;
  for (const key of LISTS) {
    if (!env[key]) continue;
    const kept = env[key].split(':').filter((entry) => entry && !within(entry, mount));
    if (kept.length) env[key] = kept.join(':');
    else delete env[key];
  }
}

/**
 * The backend's environment: the member's, without what Electron, an AppImage and somebody's Python set-up put there.
 * (host.py decides the app's own variables and takes model keys out: DESIGN.md section 3.)
 */
function childEnv(base, { runtime, mark, version, packaged, checkout, platform = process.platform }) {
  const env = {};
  for (const [key, value] of Object.entries(base)) {
    if (value === undefined || /^ELECTRON_|^CHROME_DESKTOP$|^NODE_OPTIONS$|^APPIMAGE|^APPDIR$|^ARGV0$|^OWD$|^HCB_DESKTOP_/.test(key)) continue;
    if (packaged && /^PYTHON|^__PYVENV_LAUNCHER__$/i.test(key)) continue;
    env[key] = value;
  }
  dropMount(env, base.APPDIR);
  if (packaged) {
    // packages the member installed for their own Python of the same version must not replace the app's
    const home = env.HCB_HOME || path.join(os.homedir(), '.hyperc-business');
    env.PYTHONUSERBASE = path.join(home, 'community', 'python');
  } else if (checkout) {
    env.PYTHONPATH = [checkout, path.join(checkout, 'community'), env.PYTHONPATH].filter(Boolean).join(platform === 'win32' ? ';' : ':');
  }
  if (runtime && runtime.dir) env.HCB_COMMUNITY_RUNTIME = runtime.dir;
  env.HCB_STOP_ON_STDIN_EOF = '1';
  env.HCB_DESKTOP_VERSION = version;
  env[MARK] = mark;
  return env;
}

module.exports = { locate, installed, readRuntime, unpack, inAppImage, dropMount, childEnv, dataDir, RuntimeProblem, MANIFEST, STAMP, DONE };
