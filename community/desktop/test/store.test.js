'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { Store, DEFAULTS } = require('../src/store');
const { createLogger, RollingFile } = require('../src/log');
const { scratch } = require('./helpers/backend-kit');

function folder(t) {
  const dir = scratch('store');
  t.after(() => {
    fs.chmodSync(dir, 0o700);
    fs.rmSync(dir, { recursive: true, force: true });
  });
  return dir;
}

test('settings are kept, and only the ones we know with the right kind', (t) => {
  const dir = folder(t);
  const store = new Store({ dir }).load();
  assert.deepEqual(store.data, { ...DEFAULTS });
  assert.equal(store.set('launchAtLogin', true), true);
  store.set('bounds', { x: 1, y: 2, width: 900, height: 700 });
  assert.deepEqual(new Store({ dir }).load().data, { ...DEFAULTS, launchAtLogin: true, bounds: { x: 1, y: 2, width: 900, height: 700 } });
  if (process.platform !== 'win32') assert.equal(fs.statSync(store.file).mode & 0o777, 0o600);
  assert.deepEqual(fs.readdirSync(dir), ['desktop.json']);
  assert.throws(() => store.set('other', 1), /no setting/);

  fs.writeFileSync(store.file, JSON.stringify({ launchAtLogin: 'yes', keepAwake: false, bounds: { x: 1 }, other: 1 }));
  assert.deepEqual(new Store({ dir }).load().data, { ...DEFAULTS, keepAwake: false });
});

test('a damaged file is set aside and the defaults hold', (t) => {
  const dir = folder(t);
  for (const text of ['{"launchAtLogin": tr', '[]', 'null', '']) {
    fs.writeFileSync(path.join(dir, 'desktop.json'), text);
    assert.deepEqual(new Store({ dir }).load().data, { ...DEFAULTS });
    assert.equal(fs.readFileSync(path.join(dir, 'desktop.json.damaged'), 'utf8'), text);
  }
});

test('a setting that cannot be written stays as it was', { skip: (process.platform === 'win32' || process.getuid() === 0) && 'needs folder rights' }, (t) => {
  const dir = folder(t);
  const store = new Store({ dir }).load();
  fs.chmodSync(dir, 0o500);
  assert.equal(store.set('keepAwake', false), false);
  assert.equal(store.get('keepAwake'), true);
});

test('logs roll over, and a folder that is not there breaks nothing', (t) => {
  const dir = folder(t);
  const file = new RollingFile(path.join(dir, 'logs', 'a.log'), { maxBytes: 100 });
  for (let i = 0; i < 30; i += 1) file.write(`line ${i} ........\n`);
  assert.ok(fs.statSync(file.file).size <= 100);
  assert.ok(fs.statSync(`${file.file}.1`).size <= 100);
  assert.match(fs.readFileSync(file.file, 'utf8'), /line 29 /);

  const log = createLogger({ dir: path.join(dir, 'logs') });
  log.info('one\u001b[31m line');
  log.debug('not this');
  assert.match(fs.readFileSync(log.file, 'utf8'), /^\S+Z INFO {2}one \[31m line\n$/);
  new RollingFile(path.join(log.file, 'below-a-file', 'x.log')).write('x');
});
