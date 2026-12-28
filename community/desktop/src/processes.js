'use strict';
// Ending what the app started, all of it. The backend stops its own robots when its stdin closes; this is for the
// times it cannot: it hung, it crashed, or it was killed.
//
// The backend leads its own process group, but robots, collectors and browsers lead groups of their own, so ending one
// group is not enough on Linux and macOS. Everything the backend starts inherits its environment, so each run gets a
// random mark (HCB_DESKTOP_RUN) and what still carries it afterwards is ended. On Windows the POSIX layer holds every
// group in a job that ends with the backend, and taskkill walks the tree of one that hangs.

const childProcess = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const MARK = 'HCB_DESKTOP_RUN';

function newMark() {
  return crypto.randomBytes(16).toString('hex');
}

/** [{pid, exe, command}] of this user's processes that carry `mark`. Empty on Windows, where jobs do this work. */
function marked(mark, { platform = process.platform, proc = '/proc' } = {}) {
  if (!mark || platform === 'win32') return [];
  return platform === 'linux' ? markedInProc(`${MARK}=${mark}`, proc) : markedByPs(`${MARK}=${mark}`);
}

function markedInProc(needle, proc) {
  const found = [];
  for (const name of fs.readdirSync(proc)) {
    if (!/^\d+$/.test(name) || Number(name) === process.pid) continue;
    try {
      // (another user's process, or one that ended meanwhile, cannot be read: neither is ours)
      if (!fs.readFileSync(`${proc}/${name}/environ`).toString('latin1').split('\0').includes(needle)) continue;
      const state = fs.readFileSync(`${proc}/${name}/stat`, 'latin1').replace(/^.*\) /s, '')[0];
      if (state === 'Z') continue;
      const command = fs.readFileSync(`${proc}/${name}/cmdline`, 'utf8').split('\0').join(' ').trim();
      let exe = '';
      try {
        exe = fs.readlinkSync(`${proc}/${name}/exe`);
      } catch {
        // a program replaced or run by a helper with more rights
      }
      found.push({ pid: Number(name), exe, command });
    } catch {
      // gone
    }
  }
  return found;
}

function markedByPs(needle) {
  // -E adds the environment after the command, for this user's own programs (macOS leaves its own system tools out)
  const out = childProcess.spawnSync('ps', ['-axwwE', '-o', 'pid=,command='], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, timeout: 10000 });
  const found = [];
  for (const line of String(out.stdout || '').split('\n')) {
    const m = line.match(/^\s*(\d+)\s+(.*)$/);
    if (!m || !m[2].includes(needle) || Number(m[1]) === process.pid) continue;
    found.push({ pid: Number(m[1]), exe: m[2].split(' ')[0], command: m[2].replace(/ [A-Za-z_][A-Za-z0-9_]*=.*$/s, '') });
  }
  return found;
}

const BROWSERS = /^(?:google[- ]chrome.*|chrome|chromium.*|firefox.*|msedge|microsoft[- ]edge.*|brave.*|opera|vivaldi.*|epiphany.*|safari|librewolf|zen.*)$/i;

/**
 * The member's own browser. An agent's sign-in opens a page with it, and when it was not running yet it becomes a
 * child of ours: it must stay. A browser the robots use names one of our folders (its program or its profile).
 */
function personal({ exe, command }, ours) {
  if (!BROWSERS.test(path.basename(exe || command.split(' ')[0] || ''))) return false;
  return !ours.some((dir) => dir && (command.includes(dir) || (exe || '').startsWith(dir)));
}

function signal(pid, name) {
  try {
    process.kill(pid, name);
    return true;
  } catch {
    return false;
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * End what is left of a run: ask, wait a moment, insist. Returns how many were ended.
 * @param {string[]} ours the folders of the runtime, the app's home and the businesses
 */
async function sweep(mark, { ours = [], graceMs = 1000, platform, proc } = {}) {
  const left = () => marked(mark, { platform, proc }).filter((p) => !personal(p, ours));
  const first = left();
  if (!first.length) return 0;
  for (const p of first) signal(p.pid, 'SIGTERM');
  const until = Date.now() + graceMs;
  while (Date.now() < until && left().length) await sleep(50);
  // twice: a process may have started another one between the look and the signal
  for (let round = 0; round < 2; round += 1) {
    for (const p of left()) signal(p.pid, 'SIGKILL');
    await sleep(50);
  }
  return first.length;
}

/** End the backend and its process group (POSIX) or its tree (Windows), now. */
function killTree(child, { platform = process.platform, spawn = childProcess.spawn } = {}) {
  if (!child || !child.pid) return;
  if (platform === 'win32') {
    if (child.exitCode !== null || child.signalCode !== null) return; // its id may belong to another program by now
    try {
      spawn('taskkill', ['/pid', String(child.pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true }).on('error', () => child.kill());
    } catch {
      child.kill();
    }
    return;
  }
  if (!signal(-child.pid, 'SIGKILL') && child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
}

module.exports = { MARK, newMark, marked, personal, sweep, killTree };
