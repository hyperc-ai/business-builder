'use strict';
// The supervisor against a real child process (helpers/fake_backend.py): starting, falling over, stopping, and that
// nothing survives. Linux only: the child is a shell script and a system Python.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { kit, until, running } = require('./helpers/backend-kit');
const { marked, MARK } = require('../src/processes');

const linux = { skip: process.platform !== 'linux' && 'Linux only' };

test('it starts, says where it is, and stops when its stdin closes', linux, async (t) => {
  const k = kit(t);
  k.backend.start();
  await k.until('running');
  const { url, version } = k.backend.view();
  assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/$/);
  assert.equal(version, 'fake');
  assert.equal((await fetch(`${url}health`)).status, 200);
  assert.ok(fs.existsSync(path.join(k.dir, 'run.json')), 'the run is noted while it lasts');

  const [start] = k.events();
  assert.deepEqual(start.argv.slice(2), ['-X', 'utf8', '-m', 'hcb_community']);
  assert.equal(start.env.HCB_STOP_ON_STDIN_EOF, '1');
  assert.equal(start.env.HCB_COMMUNITY_RUNTIME, path.join(k.dir, 'runtime'));
  assert.equal(start.cwd, path.join(k.dir, 'cwd'));
  assert.deepEqual(fs.readdirSync(start.cwd), [], 'Python looks for modules in that folder: it is empty');

  const t0 = Date.now();
  await k.backend.stop();
  assert.ok(Date.now() - t0 < 3000, 'a clean stop does not wait for the limit');
  assert.deepEqual(k.events().map((e) => e.event), ['start', 'eof', 'stop']);
  assert.equal(running(start.pid), false);
  assert.equal(fs.existsSync(path.join(k.dir, 'run.json')), false);
  assert.deepEqual(k.states, ['starting', 'starting', 'running', 'stopping', 'stopped']);
  assert.match(k.output(), /an ordinary line on stdout/);
  assert.match(k.output(), /INFO starting the fake backend/);
});

test('a refusal is shown with its words, and is not tried again by itself', linux, async (t) => {
  const k = kit(t);
  k.set('mode', 'already');
  k.backend.start();
  await k.until('failed');
  assert.equal(k.backend.view().code, 'already_running');
  assert.match(k.backend.view().message, /already running/);
  await new Promise((resolve) => setTimeout(resolve, 200));
  assert.equal(k.events().length, 1);
  k.set('mode', 'ready'); // the member closed the other copy and pressed Try again
  k.backend.startNow();
  await k.until('running');
});

test('an exit code 3 without words counts as a crash', linux, async (t) => {
  const k = kit(t);
  k.set('mode', 'die-silent');
  k.backend.start();
  await k.until('waiting');
  assert.match(k.backend.view().message, /exit code 3/);
});

test('it is started again after a crash, a little later each time, and after five the member is asked', linux, async (t) => {
  const k = kit(t);
  k.set('mode', 'crash');
  const waits = [];
  k.backend.on('state', (s) => s.name === 'waiting' && waits.push(Math.round((s.restartAt - s.since) / 10) * 10));
  k.backend.start();
  await k.until('gaveup');
  assert.equal(k.events().length, 5);
  assert.deepEqual(waits, [30, 60, 120, 240]);
  const view = k.backend.view();
  assert.equal(view.crashes, 5);
  assert.match(view.tail.join('\n'), /ValueError: the fake is told to crash/);
  assert.match(view.message, /exit code 1/);

  k.set('mode', 'ready');
  k.backend.startNow();
  await k.until('running');
  assert.equal(k.backend.view().crashes, 0);
});

test('a backend that ran for a while starts the count again when it falls over', linux, async (t) => {
  const k = kit(t, { backend: { quickMs: 1 } });
  k.set('mode', 'crash-after:0.05');
  k.backend.start();
  await until(() => k.events().length >= 7, 'more than five starts');
  assert.notEqual(k.backend.state.name, 'gaveup');
});

test('one that never gets ready is ended and counted', linux, async (t) => {
  const k = kit(t, { backend: { readyMs: 400 } });
  k.set('mode', 'slow:60');
  k.backend.start();
  await k.until('waiting');
  assert.match(k.backend.view().message, /not ready/);
  assert.equal(running(k.events()[0].pid), false);
});

test('one that is too slow every time is given up, however long each try took', linux, async (t) => {
  const k = kit(t, { backend: { readyMs: 200, quickMs: 100, graceMs: 100 } });
  k.set('mode', 'slow:60');
  k.backend.start();
  await k.until('gaveup');
  assert.equal(k.backend.view().crashes, 5);
  assert.match(k.backend.view().message, /not ready/);
});

test('a start that takes too long is asked to stop before it is ended, and a late answer does not count', linux, async (t) => {
  const k = kit(t, { backend: { readyMs: 300, backoffMs: 60000 } });
  k.set('mode', 'slow:1');
  k.backend.start();
  await k.until('waiting');
  assert.deepEqual(k.events().map((e) => e.event), ['start', 'eof', 'stop']);
  assert.ok(!k.states.includes('running'));
});

test('one that hangs is started again when the member asks', linux, async (t) => {
  const k = kit(t, { backend: { graceMs: 300 } });
  k.backend.restart(); // nothing runs yet
  k.backend.start();
  await k.until('running');
  const [{ pid }] = k.events();
  process.kill(pid, 'SIGSTOP');
  k.backend.restart();
  assert.equal(k.backend.state.name, 'restarting');
  await k.until('running');
  assert.equal(running(pid), false);
  assert.equal(k.events().length, 2);
  assert.equal(k.backend.view().crashes, 0);
  assert.ok(!k.states.includes('waiting'));
});

test('a repair asks for a new copy of the runtime, once', linux, async (t) => {
  const asked = [];
  const k = kit(t);
  const { locate } = k.backend.o;
  k.backend.o.locate = async (progress, signal, again) => {
    asked.push(again);
    return { ...(await locate()), copied: true };
  };
  k.set('mode', 'crash');
  k.backend.start();
  await k.until('gaveup');
  assert.equal(k.backend.view().copied, true);
  k.set('mode', 'ready');
  k.backend.repair();
  await k.until('running');
  assert.deepEqual(asked, [false, true]);
  assert.equal(k.backend.copyAgain, false);
});

test('when the computer shuts down the backend stops within the one call that is left', linux, async (t) => {
  const k = kit(t);
  k.backend.stopInPlace(1000); // nothing runs yet
  k.backend.start();
  await k.until('running');
  k.backend.stopInPlace(1500);
  assert.deepEqual(k.events().map((e) => e.event), ['start', 'eof', 'stop']);
  await k.backend.stop();
});

test('a folder whose programs may not run is named, without advice that cannot help', linux, async (t) => {
  const k = kit(t);
  fs.chmodSync(path.join(k.dir, 'runtime', 'python', 'bin', 'python3.14'), 0o644);
  k.backend.start();
  await k.until('failed');
  assert.equal(k.backend.view().code, 'noexec');
  assert.match(k.backend.view().message, /does not let programs run from .*python\/bin/);
});

test('a Python that is not there fails with words, not with a crash loop', linux, async (t) => {
  const k = kit(t, { backend: { locate: async () => ({ dir: null, python: '/nowhere/python3' }) } });
  k.backend.start();
  await k.until('failed');
  assert.equal(k.backend.view().code, 'runtime');
  assert.match(k.backend.view().message, /\/nowhere\/python3 could not be started \(ENOENT\)/);
});

test('robots in sessions of their own do not survive a stop, a crash or a hang', linux, async (t) => {
  for (const how of ['leave', 'crash', 'hang']) {
    const k = kit(t, { backend: { graceMs: 600 } });
    k.set('children', '');
    k.set('stop', how === 'crash' ? 'clean' : how);
    if (how === 'crash') k.set('mode', 'crash-after:0.5');
    k.backend.start();
    await k.until('running');
    const { mark } = k.backend;
    const pids = await until(() => {
      const found = marked(mark);
      return found.length === 3 && found.map((p) => p.pid);
    }, 'the backend and its two children');
    if (how === 'crash') await k.until('waiting');
    else await k.backend.stop();
    assert.deepEqual(marked(mark), [], how);
    for (const pid of pids) assert.equal(running(pid), false, `${how}: ${pid}`);
    await k.backend.stop();
  }
});

test('"Quit now" does not wait for a backend that hangs', linux, async (t) => {
  const k = kit(t, { backend: { graceMs: 60000 } });
  k.set('stop', 'hang');
  k.backend.start();
  await k.until('running');
  const stopping = k.backend.stop();
  await until(() => k.events().some((e) => e.event === 'eof'), 'the signal to stop');
  const t0 = Date.now();
  k.backend.forceStop();
  await stopping;
  assert.ok(Date.now() - t0 < 3000);
  assert.equal(running(k.events()[0].pid), false);
});

test('a stop while it is starting, waiting or not started ends at once', linux, async (t) => {
  const idle = kit(t);
  await idle.backend.stop();
  const starting = kit(t);
  starting.set('mode', 'slow:1');
  starting.backend.start();
  await until(() => starting.events().length === 1, 'the child');
  await starting.backend.stop();
  assert.equal(running(starting.events()[0].pid), false);
  assert.equal(starting.states.at(-1), 'stopped');
  let cancelled = false;
  const locate = (progress, signal) => new Promise((resolve, reject) => {
    progress(0);
    signal.onabort = () => {
      cancelled = true;
      reject(signal.reason);
    };
  });
  const unpacking = kit(t, { backend: { locate } });
  unpacking.backend.start();
  await unpacking.until('unpacking');
  await unpacking.backend.stop();
  assert.ok(cancelled);
  assert.deepEqual(unpacking.states.slice(-2), ['stopping', 'stopped']);
  const waiting = kit(t, { backend: { backoffMs: 60000 } });
  waiting.set('mode', 'crash');
  waiting.backend.start();
  await waiting.until('waiting');
  await waiting.backend.stop();
  assert.equal(waiting.events().length, 1);
});

test('after this program was killed, the next start waits for the old backend and then ends it', linux, async (t) => {
  const k = kit(t, { backend: { settleMs: 700 } });
  const mark = 'f'.repeat(32);
  const old = spawn('sleep', ['987655'], { env: { ...process.env, [MARK]: mark }, detached: true, stdio: 'ignore' });
  t.after(() => old.kill('SIGKILL'));
  k.set('run.json', JSON.stringify({ pid: old.pid, mark, at: Date.now() }));
  const t0 = Date.now();
  k.backend.start();
  await k.until('running');
  assert.equal(k.states[0], 'settling');
  assert.ok(Date.now() - t0 >= 700, 'it had its time to stop by itself');
  assert.equal(running(old.pid), false);
  await k.backend.stop();

  const later = kit(t);
  later.set('run.json', JSON.stringify({ pid: process.pid, mark, at: 1 })); // from before the computer was started
  later.backend.start();
  await later.until('running');
  assert.equal(later.states[0], 'starting');
});

test('a line that never ends does not fill the memory, and only a real port is believed', linux, async (t) => {
  const k = kit(t);
  const bin = path.join(k.dir, 'runtime', 'python', 'bin', 'python3.14');
  fs.writeFileSync(bin, '#!/bin/sh\necho \'HCB_READY {"port":"http://evil.example/"}\'\necho \'HCB_READY nonsense\'\nhead -c 300000 /dev/zero | tr "\\0" x\nsleep 1\necho\necho \'HCB_READY {"port":4567,"url":"http://evil.example/"}\'\ncat\n');
  k.backend.start();
  await k.until('running');
  assert.equal(k.backend.view().url, 'http://127.0.0.1:4567/');
  assert.ok(k.backend.view().tail.every((line) => line.length <= 500));
});
