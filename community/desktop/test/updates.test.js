'use strict';
// Which new versions a member hears of, and that the question tells nothing about them.
const test = require('node:test');
const assert = require('node:assert/strict');
const { Updates, judge, fileOf, listUrl, newer } = require('../src/updates');
const words = require('../src/words');

const release = (version, more = {}) => ({ tag_name: `v${version}`, name: version, prerelease: false, draft: false, ...more });
const preview = (version, more = {}) => release(version, { prerelease: true, ...more });

test('versions are compared as numbers', () => {
  assert.ok(newer('2027.101.1', '2026.1231.9'));
  assert.ok(newer('2026.1228.10', '2026.1228.9'));
  for (const [a, b] of [['2026.1228.1', '2026.1228.1'], ['1.0.0', '2.0.0'], ['x', '1.0.0'], ['1.0.0-beta', '0.1.0']]) assert.ok(!newer(a, b));
});

const brief = (...a) => (({ newest, withdrawn }) => ({ newest, withdrawn }))(judge(...a));

test('a stable version hears of stable ones, a preview of both', () => {
  const list = [preview('2026.1230.1'), release('2026.1229.1'), preview('2026.1228.1'), release('2026.1227.1')];
  assert.deepEqual(brief(list, '2026.1227.1'), { newest: '2026.1229.1', withdrawn: false });
  assert.deepEqual(brief(list, '2026.1228.1'), { newest: '2026.1230.1', withdrawn: false });
  assert.deepEqual(brief(list, '2026.1230.1'), { newest: null, withdrawn: false });
  assert.deepEqual(brief(list, '0.1.0'), { newest: '2026.1230.1', withdrawn: false }, 'a version nobody published');
});

test('a withdrawn release is offered to nobody, and who has it is told', () => {
  const list = [preview('2026.1230.1', { name: '2026.1230.1 (withdrawn)' }), release('2026.1229.1'), release('2026.1231.1', { draft: true })];
  assert.deepEqual(brief(list, '2026.1229.1'), { newest: null, withdrawn: false });
  assert.deepEqual(brief(list, '2026.1230.1'), { newest: null, withdrawn: true });
  assert.match(words.update({ newest: null, withdrawn: true }, '2026.1230.1').message, /was withdrawn/);
  assert.match(words.update({ newest: '2.0.0', withdrawn: false }, '1.0.0').message, /^Version 2\.0\.0 is out$/);
});

test('an answer that is no list means nothing', () => {
  for (const odd of [null, {}, 'x', [null, {}, { tag_name: 5 }, { tag_name: 'v../../x' }]]) assert.deepEqual(brief(odd, '1.0.0'), { newest: null, withdrawn: false });
});

test('what a version was published as is remembered when the list says it no more', () => {
  const list = [preview('2026.1230.1'), release('2026.1229.1'), preview('2026.1227.1', { name: '2026.1227.1 (withdrawn)' })];
  assert.equal(judge(list, '2026.1229.1').kind, 'stable');
  assert.equal(brief(list, '2026.1101.1', 'stable').newest, '2026.1229.1', 'older than the list');
  assert.equal(brief(list, '2026.1101.1', 'preview').newest, '2026.1230.1');
  assert.deepEqual(brief(list, '2026.1227.1', 'stable'), { newest: '2026.1229.1', withdrawn: true }, 'a withdrawn one is marked as a preview');
  assert.equal(brief(list, '2026.1227.1').newest, '2026.1229.1');
  assert.equal(brief(list, '2026.1227.1', 'preview').newest, '2026.1230.1');
  assert.deepEqual(brief([list[0], list[2]], '2026.1227.1', 'stable'), { newest: '2026.1230.1', withdrawn: true }, 'away from the fault');
  assert.deepEqual(judge(list, '2026.1229.1').out, ['2026.1230.1', '2026.1229.1']);
});

test('the file for this system is taken from the list, and only a whole one', () => {
  const name = 'HyperC-Business-Builder-2.0.0-win-x64.exe';
  const file = (more) => fileOf([release('1.0.0'), preview('2.0.0', { assets: [{ name: 'SHA256SUMS' }, { name, state: 'uploaded', size: 5, digest: `sha256:${'a'.repeat(64)}`, ...more }] })], '2.0.0', name);
  assert.deepEqual(file(), { version: '2.0.0', name, size: 5, sha256: 'a'.repeat(64), preview: true });
  assert.equal(file({ digest: null }).sha256, null);
  for (const more of [{ state: 'starter' }, { size: 0 }, { size: 5e9 }, { size: '5' }, { name: 'other' }]) assert.equal(file(more), null);
  for (const list of [null, [release('2.0.0')], [release('2.0.0', { assets: 'x' })]]) assert.equal(fileOf(list, '2.0.0', name), null);
});

test('only the releases page of a repository on GitHub is asked', () => {
  assert.equal(listUrl('https://github.com/a/b/releases'), 'https://api.github.com/repos/a/b/releases?per_page=100');
  for (const page of [null, '', 'https://example.com/a/b/releases', 'http://github.com/a/b/releases', 'https://github.com/a/b']) assert.equal(listUrl(page), null);
});

test('the question carries nothing about the member, and is not asked when they said no', async () => {
  const asked = [];
  const found = [];
  let wanted = true;
  const updates = new Updates({
    page: 'https://github.com/a/b/releases',
    version: '1.0.0',
    fetch: async (url, options) => (asked.push([url, options.headers, options.credentials]), { ok: true, text: async () => JSON.stringify([release('1.0.1')]) }),
    wanted: () => wanted,
    found: (got) => found.push(got),
    log() {},
  });
  assert.equal(await updates.look(), true);
  assert.deepEqual(asked, [['https://api.github.com/repos/a/b/releases?per_page=100', { Accept: 'application/vnd.github+json', 'Accept-Language': 'en', 'User-Agent': 'business-builder' }, 'omit']]);
  assert.deepEqual(found, [{ newest: '1.0.1', withdrawn: false, out: ['1.0.1'], file: null }]);
  wanted = false;
  updates.start(0);
  assert.equal(updates.timer, null);
  await updates.look();
  assert.equal(found.length, 1, 'an answer that came after the no counts nothing');
  await updates.look({ asked: true });
  assert.equal(found.pop().newest, '1.0.1', 'the menu asks all the same');
  updates.fetch = async () => ({ ok: false, status: 403 });
  assert.equal(await updates.look(), false);
  assert.equal(found.length, 1);
});
