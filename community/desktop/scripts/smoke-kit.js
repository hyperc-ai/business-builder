'use strict';
// Drives a real Electron for smoke.js and smoke-packaged.js: pages through Chromium's DevTools protocol, the main
// process (stock Electron only) through Node's inspector. Every run has a home, a profile and a system browser of its
// own, and no session bus: nothing reaches the desktop of whoever runs the tests.

const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(fn, what, ms = 30000) {
  const end = Date.now() + ms;
  let last;
  for (;;) {
    try {
      const value = await fn();
      if (value) return value;
      last = null;
    } catch (err) {
      last = err;
    }
    if (Date.now() > end) throw new Error(`waited ${ms / 1000} s for ${what}${last ? ` (${last.message})` : ''}`);
    await sleep(50);
  }
}

class Cdp {
  static connect(url) {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(url);
      ws.addEventListener('open', () => resolve(new Cdp(ws)));
      ws.addEventListener('error', () => reject(new Error(`no answer from ${url}`)));
    });
  }

  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.waiting = new Map();
    ws.addEventListener('message', (event) => {
      const msg = JSON.parse(event.data);
      const one = this.waiting.get(msg.id);
      this.waiting.delete(msg.id);
      if (one) (msg.error ? one.reject(new Error(msg.error.message)) : one.resolve(msg.result));
    });
    ws.addEventListener('close', () => {
      for (const one of this.waiting.values()) one.reject(new Error('the page is gone'));
      this.waiting.clear();
    });
  }

  send(method, params = {}) {
    this.id += 1;
    const { id } = this;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`${method} did not answer`)), 15000);
      const settle = (fn) => (value) => (clearTimeout(timer), fn(value));
      this.waiting.set(id, { resolve: settle(resolve), reject: settle(reject) });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evaluate(expression, { gesture = false } = {}) {
    const r = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, includeCommandLineAPI: true, userGesture: gesture });
    if (r.exceptionDetails) throw new Error(`${r.exceptionDetails.text} ${(r.exceptionDetails.exception || {}).description || ''}`);
    return r.result.value;
  }

  async screenshot(file) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(file, Buffer.from(data, 'base64'));
  }

  close() {
    this.ws.close();
  }
}

/** Windows itself needs its variables; the member's folders are this run's. */
function windowsEnv(dir) {
  const keep = ['PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'SYSTEMDRIVE', 'TEMP', 'TMP', 'PROGRAMDATA', 'PROGRAMFILES', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'OS'];
  const kept = Object.entries(process.env).filter(([k]) => keep.includes(k.toUpperCase()));
  for (const sub of ['Roaming', 'Local']) fs.mkdirSync(path.join(dir, 'home', 'AppData', sub), { recursive: true });
  return { ...Object.fromEntries(kept), USERPROFILE: path.join(dir, 'home'), APPDATA: path.join(dir, 'home', 'AppData', 'Roaming'), LOCALAPPDATA: path.join(dir, 'home', 'AppData', 'Local') };
}

/** A folder for one run: {dir, env, opened()}. `xdg-open` and `xdg-email` there write the address down, no more. */
function world(name, more = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `hcb-smoke-${name}-`));
  for (const sub of ['bin', 'home', 'run', 'profile', 'fake', 'home/Downloads']) fs.mkdirSync(path.join(dir, sub), { mode: 0o700 });
  fs.mkdirSync(path.join(dir, 'home', '.config'));
  fs.writeFileSync(path.join(dir, 'home', '.config', 'user-dirs.dirs'), 'XDG_DOWNLOAD_DIR="$HOME/Downloads"\n');
  const opened = path.join(dir, 'opened.txt');
  for (const name of ['xdg-open', 'xdg-email']) fs.writeFileSync(path.join(dir, 'bin', name), `#!/bin/sh\nprintf '%s\\n' "$1" >> '${opened}'\n`, { mode: 0o755 });
  const env = {
    ...(process.platform === 'win32' ? windowsEnv(dir) : { PATH: `${path.join(dir, 'bin')}:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin` }),
    HOME: path.join(dir, 'home'),
    LANG: 'C.UTF-8',
    TMPDIR: os.tmpdir(),
    XDG_RUNTIME_DIR: path.join(dir, 'run'),
    DBUS_SESSION_BUS_ADDRESS: 'unix:path=/nowhere',
    FAKE_DIR: path.join(dir, 'fake'),
    HCB_HOME: path.join(dir, 'home', 'hcb'),
    HCB_WORKDIR: path.join(dir, 'home', 'work'),
    ...more,
  };
  return {
    dir,
    env,
    profile: path.join(env.HOME, '.config', 'hyperc-business-builder'),
    set: (file, value) => fs.writeFileSync(path.join(env.FAKE_DIR, file), value),
    opened: () => (fs.existsSync(opened) ? fs.readFileSync(opened, 'utf8').trim().split('\n') : []),
    remove: () => fs.rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }),
  };
}

/** Whether Chromium can have its sandbox here. (Stock Electron, unlike the packages, has no launcher that looks.) */
function sandboxWorks() {
  return spawnSync('unshare', ['--user', '--map-root-user', 'true']).status === 0;
}

class App {
  /** Start `command`, on Linux under a screen of its own. Resolves when Chromium answers. */
  static async start(w, command, { inspect = false, wrap = [], args = [] } = {}) {
    const flags = ['--remote-debugging-port=0', '--disable-gpu', ...(inspect ? ['--inspect=0'] : []), ...args];
    const own = process.platform === 'linux' ? ['xvfb-run', '-a', '-s', '-screen 0 1400x1000x24'] : [];
    const [program, ...rest] = [...wrap, ...own, ...command, ...flags];
    const app = new App();
    app.world = w;
    app.out = '';
    app.child = spawn(program, rest, { env: w.env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    app.ended = new Promise((resolve) => app.child.on('exit', (code, signal) => resolve(code === null ? signal : code)));
    for (const s of [app.child.stdout, app.child.stderr]) s.on('data', (d) => (app.out += d));
    let over = false;
    app.ended.then(() => (over = true));
    const devtools = await until(() => over || app.out.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:(\d+)\/\S+)/), 'DevTools', 60000);
    if (over) throw new Error(`it ended at once: ${app.out.slice(-2000)}`);
    [, app.devtools, app.port] = devtools;
    if (inspect) app.main = await Cdp.connect(app.out.match(/Debugger listening on (ws:\S+)/)[1]);
    return app;
  }

  async targets() {
    return (await (await fetch(`http://127.0.0.1:${this.port}/json/list`)).json()).filter((t) => t.type === 'page' || t.type === 'webview' || t.type === 'other');
  }

  /** A connection to the page whose address passes `test`. */
  async page(test, what, ms) {
    const target = await until(async () => (await this.targets()).find((t) => test(t.url)), what, ms);
    return Cdp.connect(target.webSocketDebuggerUrl);
  }

  /** The desktop's own page, once its title says `title`. */
  async cover(title, ms = 30000) {
    const cdp = await this.page((u) => u.startsWith('hcb-ui://app/'), 'the desktop\'s own page', ms);
    await until(async () => (await cdp.evaluate("document.getElementById('title').textContent")).includes(title), `"${title}"`, ms);
    return cdp;
  }

  async noCover() {
    await until(async () => !(await this.targets()).some((t) => t.url.startsWith('hcb-ui://')), 'the desktop\'s own page to go');
  }

  /** The id of Electron's main process. On Linux wrapper scripts started it, and an AppImage has a program for its mount. */
  get pid() {
    if (process.platform !== 'linux') return this.child.pid;
    return Number((this.commands().split('\n').find((l) => !l.includes('--type=') && !/^\d+ (?:\S*\/)?(?:sh|bash|dbus-run-session|xvfb-run|\S+\.AppImage) /.test(l)) || '').split(' ')[0]) || null;
  }

  /** The commands of this run that carry its flags, one per line: id and command. */
  commands() {
    if (process.platform === 'win32') return '';
    const lines = spawnSync('ps', ['-ax', '-o', 'pid=,ppid=,args='], { encoding: 'utf8' }).stdout.split('\n').map((l) => l.match(/^\s*(\d+)\s+(\d+)\s+(.*)$/)).filter(Boolean);
    const below = new Set([this.child.pid]);
    for (let before = 0; before !== below.size; ) {
      before = below.size;
      for (const [, pid, ppid] of lines) if (below.has(Number(ppid))) below.add(Number(pid));
    }
    return lines.filter(([, pid, , args]) => below.has(Number(pid)) && /--(?:remote-debugging-port|type)=/.test(args)).map(([, pid, , args]) => `${pid} ${args}`).join('\n');
  }

  /** Ask it to quit, as the menu does, from outside. */
  async quit() {
    const cdp = await Cdp.connect(this.devtools);
    await cdp.send('Browser.close').catch(() => {}); // it ends instead of answering
    cdp.close();
  }

  /** Wait for the end: its exit code, or null when it is still there after `ms`. */
  async end(ms = 20000) {
    if (this.main) this.main.close(); // Node waits at its end for whoever watches it
    return Promise.race([this.ended, sleep(ms).then(() => null)]);
  }

  /** End everything of this run that is still there. */
  async kill() {
    if (this.main) this.main.close();
    try {
      if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(this.child.pid), '/T', '/F']);
      else process.kill(-this.child.pid, 'SIGKILL');
    } catch {
      // ended
    }
    await Promise.race([this.ended, sleep(3000)]);
  }
}

/** The processes that belong to a run: they name its folder in their command or environment. */
function belonging(w) {
  const found = [];
  for (const pid of fs.readdirSync('/proc').filter((n) => /^\d+$/.test(n) && Number(n) !== process.pid)) {
    try {
      const command = fs.readFileSync(`/proc/${pid}/cmdline`, 'latin1').replaceAll('\0', ' ').trim();
      if ((command + fs.readFileSync(`/proc/${pid}/environ`, 'latin1')).includes(w.dir)) found.push(`${pid} ${command.slice(0, 160)}`);
    } catch {
      // gone, or not ours to read
    }
  }
  return found;
}

/** `step` prints a line, counts it, and throws when it failed. */
function steps() {
  let done = 0;
  return {
    step(name, ok, detail = '') {
      console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `: ${detail}` : ''}`);
      if (!ok) throw new Error(`failed: ${name}`);
      done += 1;
    },
    count: () => done,
  };
}

module.exports = { Cdp, App, world, until, sleep, belonging, steps, sandboxWorks };
