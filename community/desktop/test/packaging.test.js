'use strict';
// The settings that keep the installers safe and the pieces the build uses. What a finished package does is checked by
// scripts/check-fuses.js and scripts/smoke-packaged.js.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { config, target, runtimeDir } = require('../electron-builder.config');
const { EXPECTED } = require('../scripts/check-fuses');
const launcher = require('../scripts/linux-launcher');
const macSign = require('../scripts/mac-sign');
const icons = require('../scripts/make-icons');
const { describe } = require('../scripts/after-pack');
const { makeRuntime } = require('./helpers/fake-runtime');
const { scratch } = require('./helpers/backend-kit');

const ROOT = path.join(__dirname, '..');
const read = (...p) => fs.readFileSync(path.join(ROOT, ...p), 'utf8');

function folder(t) {
  const dir = scratch('packaging');
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test('the builder burns in the fuses that check-fuses.js reads back', (t) => {
  const env = { HCB_RUNTIME_DIR: makeRuntime(path.join(folder(t), 'rt')) };
  const { electronFuses } = config('linux-x64', env);
  for (const [name, value] of Object.entries(EXPECTED)) assert.equal(electronFuses[name[0].toLowerCase() + name.slice(1)], value, name);
  assert.equal(electronFuses.runAsNode, false);
  assert.equal(electronFuses.onlyLoadAppFromAsar, true);
});

test('each system gets its own names, and no build goes on without a runtime of its kind', (t) => {
  const dir = folder(t);
  assert.equal(target(['node', 'electron-builder', '--win'], 'linux'), 'win-x64');
  assert.equal(target(['node', 'electron-builder'], 'darwin'), 'mac-arm64');
  assert.equal(target([], 'linux'), 'linux-x64');
  const rt = makeRuntime(path.join(dir, 'rt'));
  assert.equal(runtimeDir('linux-x64', { HCB_RUNTIME_DIR: rt }), rt);
  assert.throws(() => runtimeDir('win-x64', { HCB_RUNTIME_DIR: rt }), /is for linux-x64/);
  assert.throws(() => runtimeDir('linux-x64', { HCB_RUNTIME_DIR: dir }), /Build it with community\/runtime/);

  const linux = config('linux-x64', { HCB_RUNTIME_DIR: rt });
  assert.doesNotMatch(linux.productName, /\s/, 'a "#!" line cannot hold a space');
  assert.equal(linux.linux.desktop.entry.Name, 'HyperC Business Builder');
  assert.equal(linux.appId, 'com.hyperc.businessbuilder.community');
  assert.equal(linux.publish, null);

  const mac = makeRuntime(path.join(dir, 'mac'), { platform: 'mac-arm64' });
  const adHoc = config('mac-arm64', { HCB_RUNTIME_DIR: mac }).mac;
  assert.equal(adHoc.identity, '-');
  assert.equal(adHoc.hardenedRuntime, false);
  const signed = config('mac-arm64', { HCB_RUNTIME_DIR: mac, CSC_LINK: 'x', APPLE_API_KEY: 'y' }).mac;
  assert.equal('identity' in signed, false);
  assert.equal(signed.hardenedRuntime, true);
  assert.equal(signed.notarize, true);
});

test('a runtime\'s id changes with any byte, name, right or link in it', { skip: process.platform === 'win32' }, (t) => {
  const dir = folder(t);
  const rt = makeRuntime(path.join(dir, 'a'));
  const first = describe(rt);
  assert.equal(describe(makeRuntime(path.join(dir, 'b'))).id, first.id);
  assert.ok(first.bytes > 1000 && first.files > 8);
  const lib = path.join(rt, 'python', 'lib', 'kept.a');
  const changes = [() => fs.appendFileSync(lib, 'x'), () => fs.chmodSync(lib, 0o700), () => fs.renameSync(lib, `${lib}2`), () => fs.symlinkSync('x', path.join(rt, 'link'))];
  const ids = new Set([first.id]);
  for (const change of changes) {
    change();
    ids.add(describe(rt).id);
  }
  assert.equal(ids.size, 5);
});

test('the Linux launcher keeps the sandbox where there is one, and the process id', { skip: process.platform !== 'linux' }, (t) => {
  const dir = folder(t);
  const exe = path.join(dir, 'app');
  fs.writeFileSync(exe, Buffer.from('\x7fELF-not-really', 'latin1'), { mode: 0o755 });
  launcher.install(dir, 'app');
  launcher.install(dir, 'app');
  assert.equal(fs.readFileSync(path.join(dir, 'app-bin'), 'latin1'), '\x7fELF-not-really');
  fs.writeFileSync(path.join(dir, 'app-bin'), '#!/bin/sh\necho "$$"\nfor a in "$@"; do echo "$a"; done\n', { mode: 0o755 });
  const run = (userns, env = {}) => {
    const bin = path.join(dir, 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'unshare'), `#!/bin/sh\nexit ${userns ? 0 : 1}\n`, { mode: 0o755 });
    const r = spawnSync(exe, ['--hidden', 'two words'], { encoding: 'utf8', env: { PATH: `${bin}:/usr/bin:/bin`, ...env } });
    const [pid, ...args] = r.stdout.trim().split('\n');
    assert.equal(Number(pid), r.pid);
    return args;
  };
  assert.deepEqual(run(true), ['--hidden', 'two words']);
  assert.deepEqual(run(false), ['--no-sandbox', '--hidden', 'two words']);
  assert.deepEqual(run(false, { APPIMAGE: '/x' }), ['--no-sandbox', '--hidden', 'two words']);
  fs.writeFileSync(exe, '#!/bin/sh\necho another program\n');
  assert.throws(() => launcher.install(dir, 'app'), /neither Electron nor its launcher/);
});

test('.deb: an update leaves the profile and the link alone, a removal takes them away', { skip: process.platform !== 'linux' }, (t) => {
  const dir = folder(t);
  const calls = path.join(dir, 'calls');
  const profile = path.join(dir, 'app');
  fs.mkdirSync(path.join(dir, 'bin'));
  for (const name of ['update-alternatives', 'apparmor_status', 'apparmor_parser', 'ischroot']) {
    fs.writeFileSync(path.join(dir, 'bin', name), `#!/bin/sh\necho ${name} "$@" >> '${calls}'\n`, { mode: 0o755 });
  }
  const own = read('packaging', 'after-remove.tpl');
  const script = own.replaceAll("'/etc/apparmor.d/${executable}'", `'${profile}'`).replaceAll('/usr/bin/ischroot', '/nowhere').replaceAll('${executable}', 'app').replaceAll('${sanitizedProductName}', 'app');
  assert.doesNotMatch(script, /\$\{/);
  const run = (...args) => {
    fs.rmSync(calls, { force: true });
    fs.writeFileSync(profile, 'profile');
    const r = spawnSync('bash', ['-c', script, 'postrm', ...args], { encoding: 'utf8', env: { PATH: `${dir}/bin:/usr/bin:/bin` } });
    assert.equal(r.status, 0, r.stderr);
    return [fs.existsSync(profile), fs.existsSync(calls) ? fs.readFileSync(calls, 'utf8') : ''];
  };
  for (const args of [['upgrade', '0.2.0'], ['failed-upgrade', '0.1.0'], ['abort-install'], ['abort-upgrade', '0.1.0'], ['disappear', 'x', '1']]) assert.deepEqual(run(...args), [true, ''], args[0]);
  for (const how of ['remove', 'purge']) {
    const [left, called] = run(how);
    assert.equal(left, false, how);
    assert.match(called, /^update-alternatives --remove app \/opt\/app\/app\n[^]*apparmor_parser --remove /, how);
  }
  // the rest is the builder's own script: when an update of the builder changes it, take the change over
  const theirs = path.join(ROOT, 'node_modules', 'app-builder-lib', 'templates', 'linux', 'after-remove.tpl');
  if (fs.existsSync(theirs)) assert.equal(own.slice(own.indexOf('# Delete the link')).trim(), fs.readFileSync(theirs, 'utf8').replace(/^#!.*\n\n/, '').trim());
});

test('Windows: the installer and the app agree on how to quit and on the login entry\'s name', (t) => {
  const script = read('packaging', 'installer.nsh');
  const main = read('src', 'main.js');
  assert.match(script, /ExecWait '"\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}" --quit'/);
  assert.match(main, /process\.argv\.includes\('--quit'\)/);
  assert.match(script, /DeleteRegValue HKCU ".*\\Run" "\$\{APP_ID\}"/);
  const { appId, nsis } = config('win-x64', { HCB_RUNTIME_DIR: makeRuntime(path.join(folder(t), 'rt'), { platform: 'win-x64' }) });
  assert.ok(main.includes(`setAppUserModelId('${appId}')`), 'Electron names the entry after this id');
  assert.ok(fs.existsSync(path.join(ROOT, nsis.include)));
  assert.equal(nsis.deleteAppDataOnUninstall, false);
});

test('macOS: ad hoc, the app alone gets a lasting requirement and the runtime is left as it came', (t) => {
  const dir = folder(t);
  const app = path.join(dir, 'X.app');
  const lib = path.join(app, 'Contents', 'Resources', 'runtime', 'python', 'lib');
  fs.mkdirSync(lib, { recursive: true });
  const write = (name, bytes) => (fs.writeFileSync(path.join(lib, name), Buffer.from(bytes)), path.join(lib, name));
  const thin = write('a.so', [0xcf, 0xfa, 0xed, 0xfe, 12, 0, 0, 1]);
  const fat = write('b.dylib', [0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 2]);
  const java = write('c.class', [0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 61]);
  const text = write('d.py', 'print(1)');
  assert.deepEqual([thin, fat, java, text, path.join(lib, 'none')].map(macSign.isMachO), [true, true, false, false, false]);

  const base = { app, identity: '-', ignore: (f) => f.endsWith('.kext'), optionsForFile: () => ({ entitlements: 'e.plist', hardenedRuntime: true }) };
  const adHoc = macSign.optionsFor(base, { adHoc: true, appId: 'com.example.app' });
  const ignored = (o, file) => o.ignore.some((f) => f(file));
  assert.equal(adHoc.identity, '-');
  assert.deepEqual(adHoc.optionsForFile(app), { entitlements: 'e.plist', hardenedRuntime: false, timestamp: 'none', requirements: '=designated => identifier "com.example.app"' });
  assert.equal(adHoc.optionsForFile(path.join(app, 'Contents', 'Frameworks', 'H.app')).requirements, undefined);
  assert.ok(ignored(adHoc, thin) && ignored(adHoc, '/x/y.kext'));
  assert.equal(ignored(adHoc, path.join(app, 'Contents', 'MacOS', 'X')), false);

  const own = write('e', [0xcf, 0xfa, 0xed, 0xfe, 12, 0, 0, 1]);
  const runtime = path.join(app, 'Contents', 'Resources', 'runtime');
  fs.writeFileSync(path.join(runtime, 'runtime.json'), '{"sign":"sign.json"}');
  fs.writeFileSync(path.join(runtime, 'sign.json'), JSON.stringify({ files: [{ path: 'python/lib/a.so', entitlements: ['jit'] }, { path: 'python/lib/e', entitlements: [], why: 'not for the notary' }] }));
  const signed = macSign.optionsFor({ ...base, identity: 'ABC' }, { adHoc: false, appId: 'x', signedAlready: (f) => f === fat || f === own });
  assert.deepEqual([thin, fat, text, own].map((f) => ignored(signed, f)), [false, true, true, false]);
  assert.deepEqual(signed.optionsForFile(thin), { entitlements: ['jit'], hardenedRuntime: true });
  assert.equal(signed.optionsForFile(app).hardenedRuntime, true);
  assert.equal(signed.optionsForFile(app).requirements, undefined);
});

test('the app\'s own mark, one and the same in the icons and on the desktop\'s page', () => {
  const pixels = icons.draw(32);
  const at = (x, y) => [...pixels.subarray((y * 32 + x) * 4, (y * 32 + x) * 4 + 4)];
  const [dark, gold] = [[0x0b, 0x10, 0x19, 255], [0xe9, 0xaf, 0x45, 255]];
  assert.deepEqual(at(16, 6), gold, 'the dot');
  assert.deepEqual(at(9, 18), gold, 'the letter\'s left side');
  assert.deepEqual(at(16, 18), dark, 'it is hollow');
  assert.deepEqual(at(23, 18), dark, 'and open to the right');
  assert.equal(at(0, 0)[3], 0);
  const page = read('src', 'ui', 'status.html');
  const { C, DOT } = icons;
  const [dx, dy] = [C.r * Math.cos(C.open), C.r * Math.sin(C.open)];
  assert.ok(page.includes(`<circle cx="${DOT.x}" cy="${DOT.y}" r="${DOT.r}" />`));
  assert.ok(page.includes(`d="M${(C.x + dx).toFixed(2)} ${(C.y - dy).toFixed(2)}A${C.r} ${C.r} 0 1 0 ${(C.x + dx).toFixed(2)} ${(C.y + dy).toFixed(2)}"`));
  assert.ok(read('src', 'ui', 'status.css').includes(`stroke-width: ${C.half * 2};`));
  assert.ok(fs.readFileSync(path.join(ROOT, 'packaging', 'icon.icns')).equals(icons.icns()));
  assert.ok(fs.readFileSync(path.join(ROOT, 'packaging', 'icons', '128x128.png')).equals(icons.png(128)));
});

test('dependencies: exact versions, from the npm registry, with their hashes; none runs in the app', () => {
  const pkg = JSON.parse(read('package.json'));
  const lock = JSON.parse(read('package-lock.json'));
  assert.equal(pkg.dependencies, undefined);
  for (const [name, version] of Object.entries(pkg.devDependencies)) {
    assert.match(version, /^\d+\.\d+\.\d+$/, name);
    assert.equal(lock.packages[`node_modules/${name}`].version, version);
  }
  for (const [where, entry] of Object.entries(lock.packages)) {
    if (!where) continue;
    assert.match(entry.resolved, /^https:\/\/registry\.npmjs\.org\//, where);
    assert.ok(entry.integrity, where);
  }
});

test('the Windows installer leaves no copy of itself behind', () => {
  const macro = read('packaging', 'installer.nsh').match(/!macro customInstall\r?\n([\s\S]*?)!macroend/)[1];
  assert.match(macro, /Delete "\$LOCALAPPDATA\\\$\{APP_INSTALLER_STORE_FILE\}"/);
  assert.match(fs.readFileSync(require.resolve('app-builder-lib/templates/nsis/include/installer.nsh'), 'utf8'), /copyFile "\$EXEPATH" "\$LOCALAPPDATA\\\$\{APP_INSTALLER_STORE_FILE\}"/, 'the builder still makes it there');
});

test('the desktop\'s own page is strict, and the app\'s page gets no bridge', () => {
  const page = read('src', 'ui', 'status.html');
  assert.match(page, /default-src 'none'; script-src 'self'; style-src 'self'/);
  assert.doesNotMatch(page, /<script>|<style>|style="|onclick|https?:\/\/(?!www\.w3\.org)/);
  assert.match(page, /role="status"/);
  assert.match(page, /<progress [^>]*aria-labelledby="title"/);
  assert.doesNotMatch(read('src', 'ui', 'status.js'), /innerHTML|insertAdjacentHTML/);
  const main = read('src', 'main.js');
  assert.equal(main.match(/preload:/g).length, 2, 'two pages have the bridge: the cover and the update\'s window');
  assert.equal(main.match(/webContents\.loadURL\(UI_PAGE\)/g).length, 2, 'and both show the desktop\'s own page');
  assert.match(main, /const isUi = \(\) => uiOf\(contents\) !== null/);
  assert.doesNotMatch(main, /\.loadFile\(|nodeIntegration: true|sandbox: false|contextIsolation: false/);
});
