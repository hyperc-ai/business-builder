'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const words = require('../src/words');
const menus = require('../src/menus');
const { listUrl } = require('../src/updates');
const { atWork, Awake } = require('../src/awake');

const NOW = 1_000_000;

test('every state has a title, words and a way on', () => {
  const states = [
    { name: 'idle' },
    { name: 'settling' },
    { name: 'unpacking', progress: 0.4 },
    { name: 'starting', since: NOW },
    { name: 'waiting', message: 'It ended with exit code 1.', restartAt: NOW + 3500, crashes: 2, tail: ['boom'] },
    { name: 'gaveup', message: 'It ended with exit code 1.', crashes: 5, tail: ['boom'] },
    ...['already_running', 'port', 'seam', 'home', 'internal', 'runtime', 'space'].map((code) => ({ name: 'failed', code, message: 'This went wrong. Do that, then try again.', tail: ['boom'] })),
    { name: 'failed', code: 'noexec', message: 'This system does not let programs run from /x.' },
    { name: 'failed', code: 'noexec', message: 'This system does not let programs run from /x.', copied: true },
    { name: 'silent' },
    { name: 'restarting' },
    { name: 'page', message: 'ERR_FAILED' },
    { name: 'stopping', since: NOW },
  ];
  for (const state of states) {
    const page = words.page(state, NOW);
    assert.ok(page.title && page.text.length > 20, state.name);
    assert.ok(page.busy || page.actions.length, `${state.name} is a dead end`);
    assert.doesNotMatch(`${page.title} ${page.text}`, /undefined|null|NaN|\u2014/, state.name);
  }
});

test('the words change with the wait, and a stop can be hurried only after a moment', () => {
  const starting = (ms) => words.page({ name: 'starting', since: NOW }, NOW + ms).text;
  assert.notEqual(starting(0), starting(10000));
  assert.notEqual(starting(10000), starting(60000));
  assert.deepEqual(words.page({ name: 'stopping', since: NOW }, NOW).actions, []);
  assert.equal(words.page({ name: 'stopping', since: NOW }, NOW + 5000).actions[0].id, 'quit-now');
  assert.match(words.page({ name: 'waiting', message: 'x', restartAt: NOW + 3500, crashes: 2 }, NOW).text, /in 4 s \(try 2 of 4\)/);
});

test('a repair is offered only where there is a copy to make again', () => {
  const ids = (state) => words.page(state).actions.map((a) => a.id);
  const failed = (code, copied) => ({ name: 'failed', code, message: 'x', copied });
  for (const code of ['internal', 'runtime', 'seam']) {
    assert.deepEqual(ids(failed(code, true)), ['retry', 'repair', 'logs', 'quit']);
    assert.deepEqual(ids(failed(code, false)), ['retry', 'logs', 'quit']);
  }
  for (const code of ['already_running', 'port', 'home', 'space', 'noexec']) assert.ok(!ids(failed(code, true)).includes('repair'), code);
  assert.ok(ids({ name: 'gaveup', crashes: 5, message: 'x', copied: true }).includes('repair'));
  assert.doesNotMatch(words.page(failed('noexec', true)).text, /[Ii]nstall it again/);
});

test('questions have words, and their first button never stops a robot by surprise', () => {
  const asked = [words.trayHint('linux'), words.closeStops(), words.newVersion(), words.otherVersion('0.2.0', '0.1.0'), words.moveApp()];
  for (const { message, detail, buttons } of asked) {
    assert.ok(message && detail.length > 20 && buttons.length === 2);
    assert.doesNotMatch(`${message} ${detail} ${buttons}`, /undefined|\u2014/);
  }
  assert.equal(words.closeStops().buttons[0], 'Minimize');
  assert.match(words.otherVersion('0.2.0', '0.1.0').message, /0\.1\.0 is still running/);
  assert.equal(words.status({ name: 'silent' }, true), 'Not answering: open it to see more');
});

test('a second copy is explained without a log, and offers to quit', () => {
  const page = words.page({ name: 'failed', code: 'already_running', message: 'raw', tail: ['x'] });
  assert.match(page.text, /Two copies would run every robot twice/);
  assert.deepEqual(page.log, []);
  assert.deepEqual(page.actions.map((a) => a.id), ['retry', 'quit']);
});

test('the menus have the switches, and the newest version only when package.json names a page', () => {
  const act = new Proxy({}, { get: () => () => {} });
  const v = { status: 'Running', keepAwake: true, launchAtLogin: false, releasesPage: null, tellUpdates: true, newest: null };
  const flat = (items) => items.flatMap((i) => [i, ...(Array.isArray(i.submenu) ? flat(i.submenu) : [])]);
  const ids = (items) => flat(items).map((i) => i.id).filter(Boolean);
  for (const mac of [false, true]) {
    const all = ids(menus.application(v, act, { mac }));
    for (const id of ['quit', 'about', 'awake', 'login', 'logs', 'window']) assert.equal(all.filter((x) => x === id).length, 1, `${id} once, mac ${mac}`);
    assert.ok(!all.includes('update'));
    assert.ok(ids(menus.application({ ...v, releasesPage: 'https://example.com/r' }, act, { mac })).includes('update'));
  }
  assert.equal(flat(menus.tray(v, act)).find((i) => i.id === 'awake').checked, true);
  assert.equal(menus.releasesPage({ releasesPage: '' }), null);
  assert.equal(menus.releasesPage({ releasesPage: 'http://example.com/' }), null);
  assert.equal(menus.releasesPage({ releasesPage: 'https://example.com/r' }), 'https://example.com/r');
  assert.ok(listUrl(menus.releasesPage(require('../package.json'))), 'the page of a repository, so that new versions can be told');
  const found = { ...v, releasesPage: 'https://example.com/r', newest: '2026.1228.1', updateEntry: 'Get version 2026.1228.1' };
  for (const items of [menus.tray(found, act), menus.application(found, act)]) {
    assert.equal(flat(items).find((i) => i.id === 'update').label, 'Get version 2026.1228.1');
    assert.equal(flat(items).find((i) => i.id === 'updates').checked, true);
  }
  const shows = (more) => flat(menus.tray({ ...found, newest: null, ...more }, act)).some((i) => i.id === 'update');
  assert.ok(shows({ updating: true }) && !shows({ updating: false }), 'the tray speaks of a new version only when there is one');
});

test('the menu says what a press does, and each step of an update has its page', () => {
  const entry = (newest, can, name = 'idle') => words.updateEntry({ newest, can, state: { name, version: '2.0.0' } });
  assert.equal(entry('2.0.0', true), 'Update to version 2.0.0…');
  assert.equal(entry('2.0.0', false), 'Get version 2.0.0');
  assert.equal(entry(null, true), 'Check for a new version');
  assert.equal(entry(null, false), 'Get the newest version');
  assert.match(words.updateEntry({ newest: null, withdrawn: true, can: true, state: { name: 'idle' } }), /withdrawn/);
  assert.equal(entry('3.0.0', true, 'downloading'), 'Downloading version 2.0.0…');
  assert.equal(entry('2.0.0', true, 'ready'), 'Install version 2.0.0…');
  const about = { version: '2.0.0', got: 5e6, total: 6e8, why: 'Why.', step: 'install' };
  for (const kind of ['win', 'appimage', 'deb']) {
    for (const name of ['downloading', 'checking', 'ready', 'installing', 'failed']) {
      const page = words.updating({ ...about, kind, name });
      assert.ok(page.title.includes('2.0.0') && page.text.length > 3, `${kind} ${name}`);
      assert.ok(!/undefined|NaN|—/.test(JSON.stringify(page)));
    }
  }
  assert.match(words.updating({ ...about, name: 'ready', kind: 'win', preview: true }).text, /preview.*copy of the folders/);
  const can = words.update({ newest: '2.0.0', file: { size: 6e8, preview: false } }, '1.0.0');
  assert.deepEqual(can.buttons, ['Update now', 'Later', 'Open the download page']);
  assert.match(can.detail, /You have 1\.0\.0\. .*600 MB/);
  assert.match(words.update({ newest: '2.0.0', withdrawn: true, file: { size: 6e8 } }, '1.0.0').message, /1\.0\.0 was withdrawn/);
});

test('the right-click menu offers what fits', () => {
  const act = { openLink() {}, copy() {} };
  const labels = (p) => menus.context(p, act).map((i) => i.id || i.role || i.type);
  assert.deepEqual(labels({}), []);
  assert.deepEqual(labels({ selectionText: 'x' }), ['copy']);
  assert.deepEqual(labels({ linkURL: 'https://example.com/' }), ['open-link', 'copy-link']);
  assert.deepEqual(labels({ linkURL: 'javascript:alert(1)' }), []);
  assert.deepEqual(labels({ isEditable: true }), ['cut', 'copy', 'paste', 'separator', 'selectAll']);
});

test('robots at work keep the computer awake, a paused or archived business does not', () => {
  assert.equal(atWork([{ started: 1, status: 'running' }]), true);
  assert.equal(atWork([{ started: 1, status: 'waiting_data' }]), true);
  assert.equal(atWork([{ started: 0, status: 'running', active_runs: [{ status: 'running' }] }]), true);
  assert.equal(atWork([{ started: 0, status: 'running', active_runs: [] }]), false);
  assert.equal(atWork([{ started: 1, status: 'paused', active_runs: [{ status: 'queued' }] }, { started: 1, status: 'running', archived: true }]), false);
  assert.equal(atWork({ detail: 'log in first' }), false);

  const held = new Set();
  const blocker = { start: (kind) => (assert.equal(kind, 'prevent-app-suspension'), held.add(7), 7), stop: (id) => held.delete(id) };
  const awake = new Awake({ blocker });
  awake.apply(true);
  awake.apply(true);
  assert.equal(held.size, 1);
  awake.apply(false);
  awake.apply(false);
  assert.equal(held.size, 0);
});
