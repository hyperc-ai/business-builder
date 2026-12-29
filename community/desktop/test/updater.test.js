'use strict';
// A newer version is downloaded, checked and put in place, or nothing changes and the member reads why. GitHub is a
// server on this computer, root is this user, and apt writes down what it was given.
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { Updater, placeOf, FILES } = require('../src/updater');
const words = require('../src/words');

const linux = { skip: process.platform !== 'linux' };
const PAGE = 'https://github.com/a/b/releases';
const digest = (data) => crypto.createHash('sha256').update(data).digest('hex');

/** An updater in a folder of its own. `serve(name, res)` answers for GitHub instead of the plain file. */
async function kit(t, kind, { serve, sums, ...more } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'hcb-updater-'));
  const data = crypto.randomBytes(300000);
  const name = FILES[kind]('2.0.0');
  const file = { version: '2.0.0', name, size: data.length, sha256: digest(data), preview: false };
  const asked = [];
  const server = http.createServer((req, res) => {
    asked.push(req.url);
    const what = path.basename(req.url);
    if (what === 'SHA256SUMS') res.end(sums === undefined ? `${'0'.repeat(64)}  other\n${file.sha256}  ${name}\n` : sums);
    else if (serve) serve(res, data);
    else res.end(data);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const place = { kind, dir: path.join(root, 'updates'), target: kind === 'appimage' ? path.join(root, 'updates', 'Mine.AppImage') : root, room: [[path.join(root, 'updates'), 1.1], [path.join(root, 'not', 'yet'), 4]] };
  fs.mkdirSync(place.dir);
  if (kind === 'appimage') fs.writeFileSync(place.target, 'old', { mode: 0o755 });
  const seen = [];
  const did = [];
  const updater = new Updater({
    page: PAGE,
    place: () => place,
    fetch: (url, options) => {
      assert.ok(url.startsWith(`${PAGE}/download/v2.0.0/`), url);
      return fetch(url.replace('https://github.com', `http://127.0.0.1:${server.address().port}`), options);
    },
    changed: (state) => seen.push(state.name),
    restart: () => did.push('restart'),
    log() {},
    output: path.join(root, 'update.log'),
    ...more,
  });
  t.after(() => {
    updater.cancel();
    server.closeAllConnections();
    server.close();
    fs.rmSync(root, { recursive: true, force: true });
  });
  return { root, data, file, place, updater, seen, did, asked, left: () => fs.readdirSync(place.dir).sort() };
}

test('an AppImage is replaced under its own name, after the member said so twice', linux, async (t) => {
  const k = await kit(t, 'appimage');
  await k.updater.download(k.file);
  assert.equal(k.updater.state.name, 'ready');
  assert.equal(k.seen[0], 'downloading');
  assert.deepEqual(k.seen.slice(-2), ['checking', 'ready']);
  assert.equal(fs.readFileSync(k.place.target, 'utf8'), 'old', 'a download alone changes nothing');
  await k.updater.install();
  assert.deepEqual(k.did, ['restart']);
  assert.ok(fs.readFileSync(k.place.target).equals(k.data));
  assert.equal(fs.statSync(k.place.target).mode & 0o777, 0o755);
  assert.deepEqual(k.left(), ['Mine.AppImage']);
});

test('a file that is not the published one is never kept', async (t) => {
  const cases = {
    'other bytes': [{ serve: (res, data) => res.end(Buffer.from(data).fill(0, 5, 9)) }, /not the one that was published/],
    'too long': [{ serve: (res, data) => res.end(Buffer.concat([data, data])) }, /longer than the one/],
    'cut short': [{ serve: (res, data) => res.end(data.subarray(0, 1000)) }, /did not send the whole file/],
    'broken off': [{ serve: (res, data) => (res.writeHead(200, { 'content-length': data.length }), res.write(data.subarray(0, 1000)), setTimeout(() => res.destroy(), 50)) }, /did not send the whole file/],
    'silent': [{ serve: (res, data) => res.write(data.subarray(0, 1000)), silentMs: 300 }, /did not send the whole file/],
    'refused': [{ serve: (res) => (res.writeHead(404), res.end('no')) }, /did not send the whole file/],
    'no checksum': [{ sums: '' }, /checksum/],
    'another checksum than GitHub\'s': [{ sums: `${'1'.repeat(64)}  ${FILES.win('2.0.0')}\n` }, /checksum/],
    'no room': [{ disk: () => ({ id: 1, free: 300000 * 5 }) }, /free for a while/],
  };
  await Promise.all(
    Object.entries(cases).map(async ([name, [more, why]]) => {
      const k = await kit(t, 'win', more);
      await k.updater.download(k.file);
      assert.equal(k.updater.state.name, 'failed', name);
      assert.match(k.updater.state.why, why, name);
      assert.deepEqual(k.left(), [], name);
      assert.match(words.updating(k.updater.state).title, /could not be downloaded/);
      await k.updater.install();
      assert.deepEqual(k.did, []);
    }),
  );
});

test('a download can be stopped, and started again', async (t) => {
  let slow = true;
  const k = await kit(t, 'win', { serve: (res, data) => (slow ? res.write(data.subarray(0, 1000)) : res.end(data)) });
  const first = k.updater.download(k.file);
  while (k.asked.length < 2) await new Promise((r) => setTimeout(r, 10));
  k.updater.cancel();
  slow = false;
  await first;
  assert.equal(k.updater.state.name, 'idle');
  assert.deepEqual(k.left(), []);
  await k.updater.download(k.file);
  assert.equal(k.updater.state.name, 'ready');
  k.updater.cancel();
  k.asked.length = 0;
  await k.updater.download(k.file);
  assert.equal(k.updater.state.name, 'ready');
  assert.deepEqual(k.asked.map((u) => path.basename(u)), ['SHA256SUMS'], 'what lies there whole is not fetched twice');
});

test('folders on two disks each need their own share', async (t) => {
  const k = await kit(t, 'win', { disk: (dir) => (dir.endsWith('yet') ? { id: 2, free: 1200000 } : { id: 1, free: 330001 }) });
  await k.updater.download(k.file);
  assert.equal(k.updater.state.name, 'ready');
});

test('a slow disk does not count as a silent GitHub', linux, async (t) => {
  const real = fs.fsync;
  fs.fsync = (fd, done) => setTimeout(() => real(fd, done), 900);
  t.after(() => (fs.fsync = real));
  const k = await kit(t, 'win', { silentMs: 400 });
  await k.updater.download(k.file);
  assert.equal(k.updater.state.name, 'ready', k.updater.state.why);
});

test('"Later" counts while GitHub is asked once more, and so does a version that was taken back', async (t) => {
  const k = await kit(t, 'win', { run: () => assert.fail('it was started') });
  await k.updater.download(k.file);
  await k.updater.installAfter(async () => {
    assert.equal(k.updater.state.name, 'asking');
    k.updater.later();
  });
  assert.equal(k.updater.state.name, 'ready');
  await k.updater.installAfter(async () => k.updater.cancel());
  assert.equal(k.updater.state.name, 'idle');
  assert.deepEqual(k.did, []);
});

test('an app that was moved is told so, without a button that cannot help', async (t) => {
  const k = await kit(t, 'win');
  await k.updater.download(k.file);
  k.updater.place = () => null;
  await k.updater.install();
  assert.match(k.updater.state.why, /was moved/);
  assert.deepEqual(words.updating(k.updater.state).actions.map((a) => a.id), ['page', 'later']);
  k.updater.cancel();
  await k.updater.download(k.file);
  assert.equal(k.updater.state.name, 'failed');
});

test('a file that was changed while it waited is not installed', async (t) => {
  const k = await kit(t, 'win', { run: () => assert.fail('it was started') });
  await k.updater.download(k.file);
  fs.writeFileSync(k.updater.state.path, Buffer.from(k.data).fill(1, 0, 3));
  await k.updater.install();
  assert.match(k.updater.state.why, /gone or was changed/);
  assert.deepEqual(k.did, []);
});

test('on Windows the installer is started, and it does the rest', async (t) => {
  const calls = [];
  let code = null;
  const run = (program, args, options) => (calls.push([program, args, options]), spawn(process.execPath, ['-e', code === null ? 'setTimeout(() => {}, 500)' : `process.exit(${code})`], { stdio: 'ignore' }));
  const k = await kit(t, 'win', { run });
  await k.updater.download(k.file);
  await k.updater.install();
  const [[program, args, options]] = calls;
  assert.equal(program, path.join(k.place.dir, k.file.name));
  assert.deepEqual(args, ['--updated', '--force-run']);
  assert.ok(options.detached && options.stdio === 'ignore' && !options.cwd.startsWith(k.place.target));
  assert.equal(k.updater.state.name, 'installing');
  assert.deepEqual(k.did, [], 'the installer asks the app to quit');
  await new Promise((r) => setTimeout(r, 900));
  assert.equal(k.updater.state.name, 'failed', 'it ended and this app still runs');

  const none = await kit(t, 'win', { run: () => spawn('/nowhere/at/all') });
  await none.updater.download(none.file);
  await none.updater.install();
  assert.equal(none.updater.state.name, 'failed');
});

/** pkexec, root's tools: pkexec runs the script as this user, `apt-get` writes down what it got. */
function asRoot(k, { answer = 0, name = 'hyperc-business-builder', before = '' } = {}) {
  const bin = path.join(k.root, 'bin');
  fs.mkdirSync(bin, { recursive: true });
  const tool = (file, body) => fs.writeFileSync(path.join(bin, file), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  tool('dpkg-deb', `echo ${name}`);
  tool('apt-get', `for f; do :; done\ncp "$f" "${k.root}/got.deb"; stat -c '%a' "$f" "$(dirname "$f")" > "${k.root}/modes"; dirname "$f" > "${k.root}/where"; echo "$@" > "${k.root}/args"\nexit ${answer}`);
  return (program, args, options) => {
    assert.equal(program, '/usr/bin/pkexec');
    if (before) spawn('/bin/sh', ['-c', before]);
    return spawn(args[0], args.slice(1), { ...options, env: { PATH: `${bin}:/usr/bin:/bin` } });
  };
}

test('a .deb is copied, checked and installed by root', linux, async (t) => {
  const k = await kit(t, 'deb');
  k.updater.run = asRoot(k);
  await k.updater.download(k.file);
  await k.updater.install();
  assert.deepEqual(k.did, ['restart'], k.updater.state.why);
  assert.ok(fs.readFileSync(path.join(k.root, 'got.deb')).equals(k.data));
  assert.match(fs.readFileSync(path.join(k.root, 'args'), 'utf8'), /install -y \/var\/tmp\/hcb-update\.\w+\/update\.deb$/m);
  assert.equal(fs.readFileSync(path.join(k.root, 'modes'), 'utf8'), '644\n755\n', 'apt reads it as another user');
  assert.ok(!fs.existsSync(fs.readFileSync(path.join(k.root, 'where'), 'utf8').trim()), 'root\'s copy is gone');
  assert.deepEqual(k.left(), []);
});

test('root refuses what is not the checked package, and the member reads what happened', linux, async (t) => {
  for (const [how, why] of [[{ answer: 100 }, /installer stopped \(100\)/], [{ name: 'other' }, /changed just before/]]) {
    const k = await kit(t, 'deb');
    k.updater.run = asRoot(k, how);
    await k.updater.download(k.file);
    await k.updater.install();
    assert.match(k.updater.state.why, why);
    assert.deepEqual(k.did, []);
  }
  // changed between this app's check and root's
  const k = await kit(t, 'deb');
  const run = asRoot(k);
  k.updater.run = (...a) => (fs.writeFileSync(path.join(k.place.dir, k.file.name), Buffer.from(k.data).fill(1, 0, 3)), run(...a));
  await k.updater.download(k.file);
  await k.updater.install();
  assert.match(k.updater.state.why, /changed just before/);
  assert.ok(!fs.existsSync(path.join(k.root, 'got.deb')));
  for (const [code, words_] of [[126, /password, and the question was closed/], [127, /sudo apt install "/]]) {
    const c = await kit(t, 'deb', { run: () => spawn(process.execPath, ['-e', `process.exit(${code})`], { stdio: 'ignore' }) });
    await c.updater.download(c.file);
    await c.updater.install();
    assert.match(c.updater.state.why, words_);
  }
});

test('old downloads go, a newer one that waits and other files stay', async (t) => {
  const k = await kit(t, 'win');
  for (const name of [FILES.win('1.0.0'), FILES.win('0.9.0'), `${FILES.win('3.0.0')}.part`, FILES.win('3.0.0'), 'letter.txt']) fs.writeFileSync(path.join(k.place.dir, name), 'x');
  k.updater.tidy('1.0.0');
  assert.deepEqual(k.left(), [FILES.win('3.0.0'), 'letter.txt'].sort());
  if (process.platform !== 'linux') return;
  const a = await kit(t, 'appimage');
  for (const name of [FILES.appimage('1.0.0'), `.${FILES.appimage('1.0.0')}`, `.${FILES.appimage('3.0.0')}.part`]) fs.writeFileSync(path.join(a.place.dir, name), 'x');
  a.updater.tidy('1.0.0');
  assert.deepEqual(a.left(), [FILES.appimage('1.0.0'), 'Mine.AppImage'].sort(), 'a version the member keeps is theirs');
});

test('only a copy that can be replaced is', () => {
  const win = { packaged: true, platform: 'win32', arch: 'x64', userData: 'C:\\u', resourcesPath: 'C:\\p\\resources', execPath: 'C:\\p\\App.exe', env: {} };
  assert.equal(placeOf({ ...win, has: (f) => f === 'C:\\p\\Uninstall App.exe' }).kind, 'win');
  assert.equal(placeOf({ ...win, has: () => false }), null, 'an unpacked folder');
  const deb = { packaged: true, platform: 'linux', arch: 'x64', userData: '/u', resourcesPath: '/opt/hyperc-business-builder/resources', execPath: '/opt/hyperc-business-builder/hyperc-business-builder-bin', env: {} };
  const { room, ...place } = placeOf({ ...deb, has: () => true });
  assert.deepEqual(place, { kind: 'deb', dir: path.join('/u', 'updates'), target: '/opt/hyperc-business-builder' });
  assert.deepEqual(room.map(([dir]) => dir), ['/u', '/var/tmp', '/opt']);
  for (const missing of ['pkexec', 'apt-get', '.list']) assert.equal(placeOf({ ...deb, has: (f) => !f.endsWith(missing) }), null);
  assert.equal(placeOf({ ...deb, packaged: false, has: () => true }), null);
  assert.equal(placeOf({ ...deb, platform: 'darwin', arch: 'arm64', has: () => true }), null);
  const image = { ...deb, resourcesPath: '/tmp/.mount_x/resources', execPath: '/tmp/.mount_x/app', env: { APPDIR: '/tmp/.mount_x', APPIMAGE: __filename } };
  if (process.platform !== 'linux') return;
  const found = placeOf({ ...image, may: () => true });
  assert.deepEqual([found.kind, found.dir, found.target, found.room[0][0]], ['appimage', __dirname, __filename, __dirname]);
  assert.equal(placeOf({ ...image, may: () => false }), null);
  assert.equal(placeOf({ ...image, env: { ...image.env, APPIMAGE: '/nowhere/x' } }), null);
});
