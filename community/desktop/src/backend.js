'use strict';
// The one program this app runs: `python -m hcb_community` (community/DESIGN.md, section 3). Start it, read its one
// line, watch it, start it again when it falls over, and stop it so that nothing survives.
//
// Its stdin is the lifeline: closing it is the signal to stop on every system, and it closes by itself when this
// program is killed. Plain Node, no Electron: test/backend.test.js runs it against a real child.
//
// States: idle → settling → unpacking → starting → running
//         waiting (it fell over; again at `restartAt`), gaveup (too often in a row), failed (it said why it cannot
//         start), restarting (the member asked), stopping, stopped

const childProcess = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const processes = require('./processes');
const { writeAtomic } = require('./store');

const READY = 'HCB_READY ';
const FAILED = 'HCB_FAILED ';
const QUICK_MS = 60000; // up for less than this: it fell over at once
const MOST_CRASHES = 5; // that many in a row and the member is asked
const LONGEST_WAIT_MS = 30000;
const TAIL_LINES = 40;
const MAX_LINE = 64 * 1024;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class Backend extends EventEmitter {
  /**
   * @param {object} o
   * @param {(progress: (share: number) => void, signal: AbortSignal, again: boolean) => Promise<{dir, python, copied}>}
   *   o.locate  finds (or unpacks, `again` even if it has done so before) the runtime
   * @param {(runtime, mark: string) => object} o.env   the child's environment
   * @param {string} o.cwd      an empty folder: Python looks for modules in the folder it starts in
   * @param {string} o.runFile  remembers a run that was not stopped properly
   * @param {{write(data): void}} o.output  where the child's own output goes
   * @param {string[]} [o.args] after `-m hcb_community`
   */
  constructor(o) {
    super();
    this.o = { args: [], log: () => {}, output: { write() {} }, readyMs: 600000, graceMs: 25000, settleMs: 28000, backoffMs: 1000, quickMs: QUICK_MS, ...o };
    this.child = null;
    this.mark = null;
    this.runtime = null;
    this.home = null;
    this.timer = null;
    this.stopped = null; // the promise of a stop in progress
    this.launching = false;
    this.again = false; // restart() is ending the child
    this.copyAgain = false; // repair(): the next start copies the runtime anew
    this.cancel = new AbortController(); // for a runtime that is still being unpacked
    this.state = { name: 'idle' };
    this.crashes = 0;
    this.tail = [];
  }

  /** {name, url, message, code, tail, crashes, progress, restartAt, since, copied}: everything the pages show. */
  view() {
    return { ...this.state, tail: this.tail.slice(), crashes: this.crashes, copied: Boolean(this.runtime && this.runtime.copied) };
  }

  to(name, more = {}) {
    this.state = { name, since: Date.now(), ...more };
    this.o.log('info', `backend: ${name}${more.code ? ` (${more.code})` : ''}${more.url ? ` at ${more.url}` : ''}`);
    this.emit('state', this.view());
  }

  get url() {
    return this.state.name === 'running' ? this.state.url : null;
  }

  // ---- starting ------------------------------------------------------------------------------------------------

  /** Start it, or start it again now because the member asked: earlier crashes no longer count. */
  start() {
    if (this.child || this.stopped || this.launching) return;
    this.crashes = 0;
    this.again = false;
    this.launch();
  }

  /** The member asked for the runtime's copy (runtime.js, an AppImage) to be made again: a file in it may be damaged. */
  repair() {
    if (this.child || this.stopped || this.launching) return;
    this.runtime = null;
    this.copyAgain = true;
    this.start();
  }

  async launch() {
    clearTimeout(this.timer);
    this.timer = null;
    this.launching = true;
    try {
      await this.settle();
      if (this.stopped) return;
      if (!this.runtime) {
        this.to('starting');
        this.runtime = await this.o.locate((share) => {
          if (this.stopped) return;
          if (this.state.name !== 'unpacking') this.to('unpacking', { progress: 0 });
          this.state.progress = share;
          this.emit('state', this.view());
        }, this.cancel.signal, this.copyAgain);
        this.copyAgain = false;
      }
      if (this.stopped) return;
      this.spawn();
    } catch (err) {
      if (this.stopped) return;
      this.o.log('error', `the backend could not be started: ${err.stack}`);
      this.to('failed', { code: err.code || 'internal', message: err.message });
    } finally {
      this.launching = false;
    }
  }

  /**
   * After this program was killed, its last backend may still be stopping its robots: it holds the businesses' folder
   * until it is done. Wait for it as long as a clean stop takes, then end what is left.
   */
  async settle() {
    let last = null;
    try {
      last = JSON.parse(fs.readFileSync(this.o.runFile, 'utf8'));
    } catch {
      return; // the last run ended properly
    }
    if (last.at < Date.now() - os.uptime() * 1000) {
      fs.rmSync(this.o.runFile, { force: true }); // it ended with the computer, and its number may be another's now
      return;
    }
    const alive = () => (process.platform === 'win32' ? pidAlive(last.pid) : processes.marked(last.mark).length > 0);
    const until = Date.now() + this.o.settleMs;
    if (alive()) this.to('settling');
    while (alive() && Date.now() < until && !this.stopped) await sleep(250);
    if (!this.stopped) {
      const ended = await processes.sweep(last.mark, { ours: this.ours() });
      if (ended) this.o.log('warn', `ended ${ended} process(es) left by the last run`);
      fs.rmSync(this.o.runFile, { force: true });
    }
  }

  ours() {
    return [this.runtime && this.runtime.dir, this.home, ...(this.o.ours || [])].filter(Boolean);
  }

  spawn() {
    const { python } = this.runtime;
    const args = ['-X', 'utf8', '-m', 'hcb_community', ...this.o.args];
    this.mark = processes.newMark();
    this.tail = [];
    this.to('starting');
    fs.mkdirSync(this.o.cwd, { recursive: true, mode: 0o700 });
    this.o.output.write(`\n--- ${new Date().toISOString()} starting ${python} ${args.join(' ')}\n`);
    const child = childProcess.spawn(python, args, {
      cwd: this.o.cwd,
      env: this.o.env(this.runtime, this.mark),
      stdio: ['pipe', 'pipe', 'pipe'],
      detached: process.platform !== 'win32', // its own process group, which one signal reaches
      windowsHide: true, // a console program started by a windowed one opens a black window otherwise
    });
    this.child = child;
    const started = Date.now();
    let said = null; // what HCB_FAILED said
    let slow = false;
    if (child.pid) {
      try {
        writeAtomic(this.o.runFile, JSON.stringify({ pid: child.pid, mark: this.mark, at: started }));
      } catch (err) {
        this.o.log('warn', `the run could not be noted: ${err.message}`);
      }
    }
    const deadline = setTimeout(() => {
      slow = true;
      this.end(child); // not at once: it may be in the middle of a change to its database
    }, this.o.readyMs);

    child.stdin.on('error', () => {}); // it ended while we were closing it
    readLines(child.stdout, (line) => {
      if (line.startsWith(READY) && !slow) this.ready(child, line.slice(READY.length), deadline);
      else if (line.startsWith(FAILED)) said = parse(line.slice(FAILED.length)) || {};
      else this.note(line);
    });
    readLines(child.stderr, (line) => this.note(line));

    let over = false;
    const ended = async (what) => {
      if (over) return;
      over = true;
      clearTimeout(deadline);
      this.o.output.write(`--- ${new Date().toISOString()} ended (${what})\n`);
      this.o.log('info', `the backend ended (${what})`);
      await this.clearUp(child);
      this.child = null;
      if (this.stopped) return; // stop() is waiting for this and says so itself
      if (this.again) this.start();
      else if (said) this.to('failed', { code: String(said.code || 'internal'), message: String(said.message || '') });
      else if (slow) this.fellOver(`It was not ready after ${Math.round(this.o.readyMs / 60000)} minutes.`, 0); // never got to work
      else this.fellOver(`It ended with ${what}.`, Date.now() - started);
    };
    child.on('error', (err) => {
      if (child.pid) return; // a signal that could not be sent: 'close' still follows
      if (err.code === 'EACCES') said = { code: 'noexec', message: `This system does not let programs run from ${path.dirname(python)}.` };
      else said = { code: 'runtime', message: `${python} could not be started (${err.code || err.message}).` };
      ended(err.code || 'an error');
    });
    // its last lines arrive with 'close'; but a robot that outlives it holds its output open, and must not hold us up
    child.on('exit', (code, sig) => {
      const what = sig ? `signal ${sig}` : `exit code ${code}`;
      child.on('close', () => ended(what));
      setTimeout(() => ended(what), 500);
    });
  }

  /** Whatever the backend left behind, then forget the run. */
  async clearUp(child) {
    if (process.platform !== 'win32') processes.killTree(child);
    try {
      const left = await processes.sweep(this.mark, { ours: this.ours() });
      if (left) this.o.log('warn', `ended ${left} process(es) the backend left behind`);
    } catch (err) {
      this.o.log('warn', `looking for left processes failed: ${err.message}`);
    }
    fs.rmSync(this.o.runFile, { force: true });
  }

  ready(child, json, deadline) {
    const info = parse(json) || {};
    const port = Number(info.port);
    if (child !== this.child || this.stopped || this.state.name === 'running') return;
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      this.note(`${READY.trim()} without a usable port`);
      return;
    }
    clearTimeout(deadline);
    if (typeof info.home === 'string') this.home = info.home;
    // the address is made from the port, never taken as said: the window shows it with the app's rights
    this.to('running', { url: `http://127.0.0.1:${port}/`, version: String(info.version || '') });
  }

  note(line) {
    this.o.output.write(`${line}\n`);
    if (line.trim()) this.tail = [...this.tail, line.slice(0, 500)].slice(-TAIL_LINES);
  }

  fellOver(message, upMs) {
    this.crashes = upMs < this.o.quickMs ? this.crashes + 1 : 1;
    if (this.crashes >= MOST_CRASHES) {
      this.to('gaveup', { message });
      return;
    }
    const wait = Math.min(LONGEST_WAIT_MS, this.o.backoffMs * 2 ** (this.crashes - 1));
    this.to('waiting', { message, restartAt: Date.now() + wait });
    this.timer = setTimeout(() => this.launch(), wait);
  }

  /** The member does not want to wait for the back-off. */
  startNow() {
    if (this.state.name === 'waiting' && !this.launching) this.launch();
    else this.start();
  }

  // ---- stopping ------------------------------------------------------------------------------------------------

  /** Close its stdin, and end it when it has not stopped within `graceMs`. */
  async end(child) {
    child.stdin.end();
    const until = Date.now() + this.o.graceMs;
    while (this.child === child && !this.hurry && Date.now() < until) await sleep(50);
    if (this.child !== child) return;
    this.o.log('warn', this.hurry ? 'the member did not want to wait: ending the backend' : 'the backend did not stop in time: ending it');
    processes.killTree(child);
    const last = Date.now() + 5000;
    while (this.child === child && Date.now() < last) await sleep(50);
  }

  /** It runs but does not answer, and the member wants it started again. */
  restart() {
    if (!this.url || this.stopped) return;
    this.again = true;
    this.to('restarting');
    this.end(this.child);
  }

  /**
   * The computer shuts down and this program is ended when the call returns: give the backend up to `ms` to stop its
   * robots. No promise and no event, because nothing of this program runs afterwards.
   */
  stopInPlace(ms) {
    if (!this.child) return;
    const { pid, stdin } = this.child;
    stdin.destroy(); // unlike end(), this closes it now
    const until = Date.now() + ms;
    while (pidAlive(pid) && Date.now() < until) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50);
  }

  /** Stop for good. Resolves when nothing is left, at the latest a few seconds after `graceMs`. */
  stop() {
    if (!this.stopped) this.stopped = this.stopNow();
    return this.stopped;
  }

  async stopNow() {
    clearTimeout(this.timer);
    await null; // so that `this.stopped` is set for everything below
    const child = this.child;
    this.to('stopping');
    this.cancel.abort();
    for (let i = 0; i < 100 && this.launching; i += 1) await sleep(50); // the half of a runtime is removed
    if (child) await this.end(child);
    this.to('stopped');
  }

  /** The member pressed "Quit now" while it was stopping. */
  forceStop() {
    this.hurry = true;
    return this.stop();
  }
}

function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function parse(json) {
  try {
    const value = JSON.parse(json);
    return value && typeof value === 'object' ? value : null;
  } catch {
    return null;
  }
}

/** Whole lines of a stream; a line without an end is cut so that it cannot fill the memory. */
function readLines(stream, each) {
  let pending = '';
  stream.setEncoding('utf8');
  stream.on('data', (chunk) => {
    pending += chunk;
    const lines = pending.split('\n');
    pending = lines.pop();
    for (const line of lines) each(line.replace(/\r$/, ''));
    if (pending.length > MAX_LINE) {
      each(pending);
      pending = '';
    }
  });
  stream.on('end', () => pending && each(pending));
  stream.on('error', () => {});
}

module.exports = { Backend, READY, FAILED, MOST_CRASHES };
