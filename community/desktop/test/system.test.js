'use strict';
// What touches the system around the app: start at login, and whether the desktop shows tray icons.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');
const { setAutostart, linuxCommand, linuxEntry, startAfter } = require('../src/autostart');
const { hasTray } = require('../src/tray-host');
const { scratch } = require('./helpers/backend-kit');

test('start at login on Linux names what the member can start again', { skip: process.platform === 'win32' }, (t) => {
  const dir = scratch('autostart');
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const mounted = { APPIMAGE: '/home/m/My Apps/BB.AppImage', APPDIR: '/tmp/.mount_a' };
  assert.deepEqual(linuxCommand({ env: mounted, execPath: '/tmp/.mount_a/hyperc-business-builder-bin', packaged: true, launcher: 'x' }), ['/home/m/My Apps/BB.AppImage']);
  fs.writeFileSync(path.join(dir, 'launcher'), '');
  assert.deepEqual(linuxCommand({ env: mounted, execPath: path.join(dir, 'app-bin'), packaged: true, launcher: 'launcher' }), [path.join(dir, 'launcher')]);

  const env = { XDG_CONFIG_HOME: dir };
  const app = { isPackaged: true, getAppPath: () => '/x' };
  setAutostart(true, { app, platform: 'linux', env, launcher: 'x' });
  const file = path.join(dir, 'autostart', 'hyperc-business-builder.desktop');
  assert.match(fs.readFileSync(file, 'utf8'), /^Exec=".+" "--hidden"$/m);
  const check = spawnSync('desktop-file-validate', [file], { encoding: 'utf8' });
  if (!check.error) assert.equal(check.status, 0, check.stdout);
  setAutostart(false, { app, platform: 'linux', env });
  assert.equal(fs.existsSync(file), false);
  setAutostart(false, { app, platform: 'linux', env });
  assert.match(linuxEntry(['/a "b" $c 100%']), /Exec="\/a \\"b\\" \\\$c 100%%" "--hidden"/);
});

test('start at login elsewhere uses the system\'s own switch', () => {
  const calls = [];
  const app = { isPackaged: true, setLoginItemSettings: (s) => calls.push(s) };
  setAutostart(true, { app, platform: 'win32' });
  setAutostart(false, { app, platform: 'darwin' });
  assert.deepEqual(calls, [{ openAtLogin: true, args: ['--hidden'] }, { openAtLogin: false, args: [] }]);
});

test('a Linux desktop without a tray is known as one', async (t) => {
  assert.equal(await hasTray({ platform: 'win32' }), true);
  assert.equal(await hasTray({ platform: 'darwin' }), true);
  if (process.platform !== 'linux') return;
  const dir = scratch('bus');
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const env = { PATH: `${dir}:/usr/bin:/bin`, XDG_RUNTIME_DIR: dir, DBUS_SESSION_BUS_ADDRESS: 'unix:path=/nowhere' };
  assert.equal(await hasTray({ platform: 'linux', env }), false, 'no session bus');
  const answer = (text) => fs.writeFileSync(path.join(dir, 'gdbus'), `#!/bin/sh\necho '${text}'\n`, { mode: 0o755 });
  answer('(<false>,)');
  assert.equal(await hasTray({ platform: 'linux', env }), false);
  answer('(<true>,)');
  assert.equal(await hasTray({ platform: 'linux', env }), true);
  assert.equal(await hasTray({ platform: 'linux', env: { PATH: '/nowhere' } }), false, 'no program to ask with');
});

test('the app starts again only after its end, and without an AppImage\'s variables', { skip: process.platform !== 'linux' }, async () => {
  const dir = scratch('again');
  const old = spawn('sleep', ['0.8']);
  const env = { ...process.env, APPIMAGE: '/a', APPDIR: '/tmp/.mount_a', ARGV0: 'a', OWD: '/', PATH: `/tmp/.mount_a/usr/bin:${process.env.PATH}` };
  const file = path.join(dir, 'ran $HOME');
  startAfter(['/bin/sh', '-c', 'env > "$1"', 'sh', file], { pid: old.pid, env });
  await new Promise((r) => setTimeout(r, 400));
  assert.ok(!fs.existsSync(file));
  await new Promise((r) => old.on('exit', r));
  for (let i = 0; i < 50 && !(fs.existsSync(file) && fs.statSync(file).size); i += 1) await new Promise((r) => setTimeout(r, 100));
  assert.doesNotMatch(fs.readFileSync(file, 'utf8'), /mount_a|^(?:APPIMAGE|APPDIR|ARGV0|OWD)=/m);
});
