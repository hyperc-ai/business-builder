'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { locate, installed, readRuntime, unpack, inAppImage, childEnv, DONE, STAMP } = require('../src/runtime');
const { describe } = require('../scripts/after-pack');
const { makeRuntime } = require('./helpers/fake-runtime');
const { scratch } = require('./helpers/backend-kit');

const linux = { skip: process.platform !== 'linux' && 'Linux only' };

function folder(t) {
  const dir = scratch('runtime');
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** What electron-builder leaves in an AppImage's resources. */
function packed(dir, version) {
  const from = makeRuntime(path.join(dir, `resources-${version}`, 'runtime'), { version });
  const stamp = path.join(dir, `resources-${version}`, STAMP);
  fs.writeFileSync(stamp, JSON.stringify(describe(from)));
  return { from, stamp, root: path.join(dir, 'data') };
}

test('a runtime is what its manifest says, inside its own folder', linux, (t) => {
  const dir = makeRuntime(path.join(folder(t), 'rt'));
  assert.deepEqual(readRuntime(dir), { dir, python: path.join(dir, 'python', 'bin', 'python3') });
  for (const text of ['{', '{}', '{"python":"../../../bin/sh"}', '{"python":"/bin/sh"}', '{"python":"missing"}']) {
    fs.writeFileSync(path.join(dir, 'runtime.json'), text);
    assert.throws(() => readRuntime(dir), (err) => err.code === 'runtime' && /Install it again/.test(err.message), text);
  }
});

test('the first start of an AppImage copies the runtime whole, the next one does not', linux, async (t) => {
  const dir = folder(t);
  const one = packed(dir, '1');
  const seen = [];
  const current = await unpack({ ...one, progress: (p) => seen.push(p) });
  assert.equal(current, path.join(dir, 'data', 'current'));
  assert.equal(seen[0], 0);
  assert.equal(seen.at(-1), 1);
  assert.equal(fs.readlinkSync(path.join(current, 'python', 'bin', 'python3')), 'python3.14');
  assert.equal(fs.statSync(path.join(current, 'python', 'bin', 'python3.14')).mode & 0o777, 0o755);
  assert.equal(fs.statSync(path.join(current, 'python', 'lib', 'fake_backend.py')).mtimeMs, Date.parse('2026-01-02T03:04:05Z'), 'compiled Python files hold only for that date');
  fs.rmSync(path.join(current, DONE));
  assert.equal(describe(current).id, describe(one.from).id);

  await unpack(one); // no mark of a finished copy: made again
  fs.writeFileSync(path.join(current, 'touched'), '');
  await unpack(one);
  assert.ok(fs.existsSync(path.join(current, 'touched')), 'the finished copy is used as it is');
});

test('a new version takes the old one\'s place at the same path, and leftovers go', linux, async (t) => {
  const dir = folder(t);
  const [one, two] = [packed(dir, '1'), packed(dir, '2')];
  const current = await unpack(one);
  fs.mkdirSync(path.join(dir, 'data', 'new-1'));
  assert.equal(await unpack(two), current);
  assert.equal(JSON.parse(fs.readFileSync(path.join(current, 'runtime.json'), 'utf8')).version, '2');
  assert.deepEqual(fs.readdirSync(path.join(dir, 'data')), ['current']);
});

test('a full disk is said before anything is written, and the old version makes room for the new one', linux, async (t) => {
  const dir = folder(t);
  const [one, two] = [packed(dir, '1'), packed(dir, '2')];
  await assert.rejects(unpack({ ...one, freeBytes: () => 1e8 }), (err) => err.code === 'space' && /needs 0\.2 GB free in .*data, and 0\.1 GB is free/.test(err.message));
  assert.deepEqual(fs.readdirSync(path.join(dir, 'data')), []);
  const current = await unpack(one);
  await unpack({ ...two, freeBytes: () => (fs.existsSync(current) ? 1e8 : 1e10) });
  assert.equal(JSON.parse(fs.readFileSync(path.join(current, 'runtime.json'), 'utf8')).version, '2');
});

test('a copy that fails half way leaves the old version alone', linux, async (t) => {
  const dir = folder(t);
  const [one, two] = [packed(dir, '1'), packed(dir, '2')];
  const current = await unpack(one);
  fs.chmodSync(path.join(two.from, 'python', 'lib', 'kept.a'), 0);
  if (process.getuid() !== 0) await assert.rejects(unpack(two), (err) => err.code === 'runtime' && /could not be copied/.test(err.message));
  assert.deepEqual(fs.readdirSync(path.join(dir, 'data')), ['current']);
  assert.equal(JSON.parse(fs.readFileSync(path.join(current, 'runtime.json'), 'utf8')).version, '1');
});

test('a copy that is cut short ends soon and leaves nothing', linux, async (t) => {
  const dir = folder(t);
  const one = packed(dir, '1');
  const cancel = new AbortController();
  const copying = unpack({ ...one, signal: cancel.signal });
  cancel.abort();
  await assert.rejects(copying, { name: 'AbortError' });
  assert.deepEqual(fs.readdirSync(path.join(dir, 'data')), []);
});

test('a copy is marked as whole only when it is on the disk', linux, async (t) => {
  const dir = folder(t);
  const one = packed(dir, '1');
  const files = [];
  const sync = async (fresh) => files.push(fs.existsSync(path.join(fresh, 'runtime.json')), fs.existsSync(path.join(fresh, DONE)));
  const current = await unpack({ ...one, sync });
  assert.deepEqual(files, [true, false]);
  assert.ok(fs.existsSync(path.join(current, DONE)));

  const cancel = new AbortController();
  const cut = unpack({ ...packed(dir, '2'), signal: cancel.signal, sync: async () => cancel.abort() });
  await assert.rejects(cut, { name: 'AbortError' });
  assert.equal(JSON.parse(fs.readFileSync(path.join(current, 'runtime.json'), 'utf8')).version, '1');

  const said = [];
  await unpack({ ...one, again: true, sync: async () => Promise.reject(new Error('no such program')), log: (level, text) => said.push(`${level} ${text}`) });
  assert.ok(said.includes('warn the copy could not be forced to the disk: no such program'));
});

test('a damaged copy is made again when the member asks, and by itself when it is plainly broken', linux, async (t) => {
  const dir = folder(t);
  const { stamp, root } = packed(dir, '1');
  const start = (again) => locate({ packaged: true, resourcesPath: path.dirname(stamp), env: { APPIMAGE: '/x', APPDIR: dir, XDG_DATA_HOME: dir }, again });
  const first = await start();
  assert.equal(first.copied, true);
  assert.notEqual(first.dir, path.join(root, 'current'));
  const program = path.join(first.dir, 'python', 'lib', 'fake_backend.py');
  fs.truncateSync(program, 0);
  await start();
  assert.equal(fs.statSync(program).size, 0, 'an ordinary start trusts the copy');
  await start(true);
  assert.ok(fs.statSync(program).size > 0);
  fs.truncateSync(path.join(first.dir, 'runtime.json'), 0);
  assert.deepEqual(await start(), first);
});

test('what is installed is named by its version and its runtime, where a stamp says it', linux, (t) => {
  const dir = folder(t);
  assert.equal(installed(dir), null);
  fs.writeFileSync(path.join(dir, STAMP), '{');
  assert.equal(installed(dir), null);
  fs.writeFileSync(path.join(dir, STAMP), '{"id":"abc","files":1,"bytes":1,"app":"0.2.0"}');
  assert.equal(installed(dir), '0.2.0 abc');
});

test('an AppImage is told by where its files are, not by a variable a program inherited', linux, () => {
  const env = { APPIMAGE: '/home/m/Other.AppImage', APPDIR: '/tmp/.mount_OtherX' };
  assert.equal(inAppImage('/tmp/.mount_OtherX/resources', env, 'linux'), true);
  assert.equal(inAppImage('/opt/hyperc-business-builder/resources', env, 'linux'), false);
  assert.equal(inAppImage('/tmp/.mount_OtherXY/resources', env, 'linux'), false);
  assert.equal(inAppImage('/tmp/.mount_OtherX/resources', {}, 'linux'), false);
});

test('installed, the runtime is run from where it lies; a checkout names one', linux, async (t) => {
  const dir = folder(t);
  const rt = makeRuntime(path.join(dir, 'runtime'));
  assert.equal((await locate({ packaged: true, resourcesPath: dir, env: {} })).dir, rt);
  assert.equal((await locate({ packaged: false, env: { HCB_COMMUNITY_RUNTIME: rt } })).dir, rt);
  assert.deepEqual(await locate({ packaged: false, env: { HCB_COMMUNITY_PYTHON: '/x/python' } }), { dir: null, python: '/x/python' });
  await assert.rejects(locate({ packaged: false, env: {} }), /HCB_COMMUNITY_PYTHON/);
  await assert.rejects(locate({ packaged: true, resourcesPath: path.join(dir, 'none'), env: { HCB_COMMUNITY_RUNTIME: rt } }), (err) => err.code === 'runtime');
});

test('the backend gets the member\'s environment without Electron\'s, an AppImage\'s and another Python\'s', linux, () => {
  const base = {
    HOME: '/home/m',
    LANG: 'C.UTF-8',
    HCB_HOME: '/data/hcb',
    PATH: '/tmp/.mount_x:/tmp/.mount_x/usr/sbin:/usr/bin:/bin',
    LD_LIBRARY_PATH: '/tmp/.mount_x/usr/lib',
    XDG_DATA_DIRS: '/tmp/.mount_x/usr/share/:/usr/share/',
    APPDIR: '/tmp/.mount_x',
    APPIMAGE: '/home/m/x.AppImage',
    ARGV0: 'x',
    OWD: '/home/m',
    NODE_OPTIONS: '--inspect',
    ELECTRON_RUN_AS_NODE: '1',
    CHROME_DESKTOP: 'x.desktop',
    HCB_DESKTOP_USER_DATA: '/x',
    PYTHONPATH: '/evil',
    PYTHONHOME: '/evil',
  };
  const env = childEnv(base, { runtime: { dir: '/rt', python: '/rt/p' }, mark: 'abc', version: '1.2.3', packaged: true });
  assert.deepEqual(env, {
    HOME: '/home/m',
    LANG: 'C.UTF-8',
    HCB_HOME: '/data/hcb',
    PATH: '/usr/bin:/bin',
    XDG_DATA_DIRS: '/usr/share/',
    PYTHONUSERBASE: '/data/hcb/community/python',
    HCB_COMMUNITY_RUNTIME: '/rt',
    HCB_STOP_ON_STDIN_EOF: '1',
    HCB_DESKTOP_VERSION: '1.2.3',
    HCB_DESKTOP_RUN: 'abc',
  });
  const dev = childEnv({ PYTHONPATH: '/mine' }, { runtime: { dir: null, python: 'p' }, mark: 'a', version: '1', packaged: false, checkout: '/src', platform: 'linux' });
  assert.equal(dev.PYTHONPATH, '/src:/src/community:/mine');
  assert.equal('HCB_COMMUNITY_RUNTIME' in dev, false);
});
