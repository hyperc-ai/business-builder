'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { marked, personal, sweep, newMark, killTree, MARK } = require('../src/processes');
const { until, running } = require('./helpers/backend-kit');

const linux = { skip: process.platform !== 'linux' && 'Linux only' };

function start(command, args, mark, t) {
  const child = spawn(command, args, { env: { PATH: process.env.PATH, ...(mark ? { [MARK]: mark } : {}) }, detached: true, stdio: 'ignore' });
  t.after(() => child.kill('SIGKILL'));
  return child;
}

test('only processes with this run\'s mark are found and ended', linux, async (t) => {
  const [mark, other] = [newMark(), newMark()];
  const ours = start('sleep', ['987651'], mark, t);
  const theirs = start('sleep', ['987651'], other, t);
  const plain = start('sleep', ['987651'], null, t);
  await until(() => marked(mark).length === 1, 'the process');
  assert.equal(marked(mark)[0].pid, ours.pid);
  assert.equal(await sweep(mark), 1);
  assert.equal(running(ours.pid), false);
  assert.ok(running(theirs.pid) && running(plain.pid));
  assert.equal(await sweep(mark), 0);
});

test('one that ignores the request is ended all the same', linux, async (t) => {
  const mark = newMark();
  const child = start('sh', ['-c', 'trap "" TERM; while :; do sleep 0.1; done'], mark, t);
  await until(() => marked(mark).length >= 1, 'the shell');
  await new Promise((resolve) => setTimeout(resolve, 200));
  await sweep(mark, { graceMs: 200 });
  assert.equal(running(child.pid), false);
  assert.deepEqual(marked(mark), []);
});

test('the member\'s own browser stays, a robot\'s browser does not', () => {
  const ours = ['/home/m/.hyperc-business', '/opt/hyperc-business-builder/resources/runtime'];
  const p = (exe, command = exe) => personal({ exe, command }, ours);
  assert.equal(p('/opt/google/chrome/chrome'), true);
  assert.equal(p('/usr/lib/firefox/firefox', 'firefox https://auth.example.com/'), true);
  assert.equal(p('/snap/chromium/1/usr/lib/chromium-browser/chrome'), true);
  assert.equal(p('/opt/google/chrome/chrome', 'chrome --user-data-dir=/home/m/.hyperc-business/profiles/x'), false);
  assert.equal(p('/home/m/.hyperc-business/browsers/chromium/chrome'), false);
  assert.equal(p('/usr/bin/bash', 'bash -c firefox'), false);
  assert.equal(p('/opt/hyperc-business-builder/resources/runtime/codex/bin/codex'), false);
});

test('killTree on Windows walks the tree with taskkill, and never aims at an id that may be reused', () => {
  const calls = [];
  const spawnFake = (...args) => {
    calls.push(args);
    return { on() {} };
  };
  killTree({ pid: 42, exitCode: null, signalCode: null }, { platform: 'win32', spawn: spawnFake });
  assert.deepEqual(calls[0].slice(0, 2), ['taskkill', ['/pid', '42', '/T', '/F']]);
  assert.equal(calls[0][2].windowsHide, true);
  killTree({ pid: 42, exitCode: 0, signalCode: null }, { platform: 'win32', spawn: spawnFake });
  assert.equal(calls.length, 1);
});
