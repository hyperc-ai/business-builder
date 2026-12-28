'use strict';
// A Backend with the fake child (fake_backend.py) in a folder of its own, and short waits.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { Backend } = require('../../src/backend');
const { childEnv } = require('../../src/runtime');
const { makeRuntime } = require('./fake-runtime');

function scratch(name) {
  return fs.mkdtempSync(path.join(os.tmpdir(), `hcb-desktop-${name}-`));
}

function kit(t, options = {}) {
  const dir = options.dir || scratch('backend');
  const runtime = fs.existsSync(path.join(dir, 'runtime')) ? path.join(dir, 'runtime') : makeRuntime(path.join(dir, 'runtime'));
  const written = [];
  const states = [];
  const backend = new Backend({
    locate: async () => ({ dir: runtime, python: path.join(runtime, 'python', 'bin', 'python3') }),
    env: (rt, mark) => childEnv({ ...process.env, FAKE_DIR: dir, ...options.extra }, { runtime: rt, mark, version: '0.0.0', packaged: true }),
    cwd: path.join(dir, 'cwd'),
    runFile: path.join(dir, 'run.json'),
    output: { write: (data) => written.push(String(data)) },
    backoffMs: 30,
    graceMs: 4000,
    settleMs: 3000,
    ...options.backend,
  });
  backend.on('state', (s) => states.push(s.name));
  t.after(async () => {
    await backend.forceStop();
    if (!options.dir) fs.rmSync(dir, { recursive: true, force: true });
  });
  return {
    dir,
    backend,
    states,
    output: () => written.join(''),
    set: (name, value) => fs.writeFileSync(path.join(dir, name), value),
    events: () => (fs.existsSync(path.join(dir, 'events.jsonl')) ? fs.readFileSync(path.join(dir, 'events.jsonl'), 'utf8').split('\n').slice(0, -1).map((l) => JSON.parse(l)) : []),
    until: (name, ms = 15000) => until(() => backend.state.name === name, `state ${name} (now ${backend.state.name})`, ms),
  };
}

async function until(fn, what, ms = 15000) {
  const end = Date.now() + ms;
  for (;;) {
    const value = await fn();
    if (value) return value;
    if (Date.now() > end) throw new Error(`waited ${ms} ms for ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
}

function running(pid) {
  try {
    return !/\) Z /.test(fs.readFileSync(`/proc/${pid}/stat`, 'latin1'));
  } catch {
    return false;
  }
}

module.exports = { kit, until, running, scratch };
