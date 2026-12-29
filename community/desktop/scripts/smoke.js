#!/usr/bin/env node
'use strict';
// The desktop app for real, on Linux: stock Electron under a screen of its own (xvfb-run) with the fake backend
// (test/helpers/fake_backend.py) behind it. Everything a member can see or press is tried, and after every end the
// machine is searched for what may have been left.
//   npm run smoke [-- <words of a part's name> ...]
//   SMOKE_PYTHON=<python with the app's packages> also runs the real backend from this checkout
//   SMOKE_SHOTS=<folder> keeps pictures

const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { App, world, until, sleep, belonging, steps, sandboxWorks } = require('./smoke-kit');
const { makeRuntime } = require('../test/helpers/fake-runtime');

const ROOT = path.join(__dirname, '..');
const ELECTRON = [require('electron'), ROOT, ...(sandboxWorks() ? [] : ['--no-sandbox'])];
const SHOTS = process.env.SMOKE_SHOTS;
const { step: ok, count } = steps();

const isApp = (u) => /^http:\/\/127\.0\.0\.1:\d+\/$/.test(u);
const shot = async (cdp, name) => SHOTS && cdp.screenshot(path.join(SHOTS, `${name}.png`));

/** The whole screen as X shows it, with everything on top of everything. */
async function screen(app, name) {
  if (!SHOTS) return;
  const { DISPLAY, XAUTHORITY } = JSON.parse(await app.main.evaluate('JSON.stringify(process.env)'));
  spawnSync('import', ['-window', 'root', path.join(SHOTS, `${name}.png`)], { env: { ...process.env, DISPLAY, XAUTHORITY } });
}

/** Dialogs are answered from a list, else with their default, and remembered. */
const STUBS = `(() => {
  globalThis.electron = require('electron');
  const { dialog } = electron;
  globalThis.smoke = { dialogs: [], answers: [] };
  dialog.showMessageBox = async (...a) => { const o = a.at(-1); smoke.dialogs.push(o.message); return { response: smoke.answers.length ? smoke.answers.shift() : (o.defaultId || 0) }; };
  return true;
})()`;
const MAIN_WINDOW = 'electron.BrowserWindow.getAllWindows().find((w) => /^http:[/]+127[.]0[.]0[.]1:[0-9]+[/]$/.test(w.webContents.getURL()))';

function fakeWorld(name, more) {
  const w = world(name, more);
  w.env.HCB_COMMUNITY_PYTHON = path.join(makeRuntime(path.join(w.dir, 'runtime')), 'python', 'bin', 'python3');
  return w;
}

async function start(w, options) {
  const app = await App.start(w, ELECTRON, { inspect: true, ...options });
  await app.main.evaluate(STUBS);
  return app;
}

async function nothingLeft(w, how) {
  let left = [];
  try {
    await until(() => (left = belonging(w)).length === 0, 'every process to end', 8000);
  } catch {
    // said below
  }
  ok(`nothing is left after ${how}`, left.length === 0, left.join(' | '));
}

const parts = {
  async 'the way to the app and what its page may do'() {
    const w = fakeWorld('app');
    w.set('mode', 'slow:2');
    w.set('children', '');
    const app = await start(w);
    try {
      const cover = await app.cover('Starting Business Builder');
      ok('the starting page is there while the backend starts', true, await cover.evaluate("document.getElementById('text').textContent"));
      ok('it is drawn with its own stylesheet', await cover.evaluate("getComputedStyle(document.body).backgroundColor === 'rgb(11, 16, 25)'"));
      await shot(cover, 'starting');
      await screen(app, 'starting-screen');
      const page = await app.page(isApp, 'the app\'s page');
      await app.noCover();
      ok('the app\'s page takes its place', (await page.evaluate('document.title')) === 'Fake Business Builder');
      const tell = await page.evaluate('window.tell');
      ok('the page has no bridge and no Node', tell.bridge === 'undefined' && tell.node === 'undefinedundefined', JSON.stringify(tell));
      const prefs = await app.main.evaluate(`JSON.stringify(electron.webContents.getAllWebContents().map((c) => { const p = c.getLastWebPreferences(); return [c.getURL(), p.sandbox, p.contextIsolation, p.nodeIntegration, p.preload || null]; }))`);
      ok('every page is sandboxed', JSON.parse(prefs).every(([, sandbox, isolated, node, preload]) => sandbox && isolated && !node && !preload), prefs);
      await shot(page, 'app');
      await screen(app, 'app-screen');

      await page.evaluate("document.getElementById('out').click()", { gesture: true });
      await until(() => w.opened().length === 1, 'the browser');
      ok('a link to another site opens in the system browser', w.opened()[0] === 'https://example.com/market?x=1');
      await page.evaluate("document.getElementById('mail').click()", { gesture: true });
      await until(() => w.opened().length === 2, 'the mail program');
      ok('a mail link opens the mail program', w.opened().pop() === 'mailto:a@example.com?subject=Help');
      await page.evaluate("window.open('file:///etc/passwd'); window.open('ms-calculator:x'); location.href = 'https://example.net/top'; 1", { gesture: true });
      await until(() => w.opened().length >= 3, 'the browser');
      await sleep(500);
      ok('nothing else goes out, and the page stays', w.opened().slice(2).join() === 'https://example.net/top' && (await page.evaluate('location.pathname')) === '/', w.opened().join());
      await page.evaluate("location.href = '/leave'; 1");
      await until(() => w.opened().includes('https://example.org/after'), 'the redirect');
      ok('a redirect to another site goes to the browser too', (await page.evaluate('location.pathname')) === '/');

      await page.evaluate("document.getElementById('same').click()", { gesture: true });
      const second = await app.page((u) => u.endsWith('/second'), 'the second window');
      ok('a link to the app itself opens a second window', await until(() => second.evaluate("document.getElementById('path').textContent === '/second'"), 'its page'));
      const windows = () => app.main.evaluate("electron.BrowserWindow.getAllWindows().map((x) => x.isVisible() + ' ' + x.webContents.getURL()).join(' ')");
      await page.evaluate("window.blank('https://pay.example.com/checkout')", { gesture: true });
      await until(() => w.opened().includes('https://pay.example.com/checkout'), 'the payment page');
      await until(async () => !(await windows()).includes('about:blank'), 'the empty window to close');
      ok('an empty window that is sent to another site becomes a browser tab', true);
      await page.evaluate("window.blank('/third')", { gesture: true });
      await until(async () => /true http:\S+\/third/.test(await windows()), 'the third window');
      ok('one that is sent to the app is shown', true);

      const saved = path.join(w.dir, 'trades.csv');
      await app.main.evaluate(`electron.session.fromPartition('persist:app').on('will-download', (e, item) => { smoke.save = item.getSaveDialogOptions().defaultPath; item.setSavePath(${JSON.stringify(saved)}); }), 1`);
      await page.evaluate("document.getElementById('save').click()", { gesture: true });
      await until(() => fs.existsSync(saved) && fs.readFileSync(saved, 'utf8') === 'a,b\n1,2\n', 'the file');
      const proposed = await app.main.evaluate('smoke.save');
      ok('a file of the app is saved, starting in Downloads', proposed.endsWith('Downloads/trades.csv'), proposed);

      await page.send('Emulation.setFocusEmulationEnabled', { enabled: true }); // only a page in use may copy
      const rights = await page.evaluate(`(async () => ({
        copy: await navigator.clipboard.writeText('copied').then(() => 'yes', (e) => e.name),
        read: await navigator.clipboard.readText().then(() => 'yes', (e) => e.name),
        notify: await Notification.requestPermission(),
        camera: await navigator.mediaDevices.getUserMedia({ video: true }).then(() => 'yes', (e) => e.name),
        place: await new Promise((r) => navigator.geolocation.getCurrentPosition(() => r('yes'), (e) => r('no ' + e.code))),
      }))()`, { gesture: true });
      const copied = await app.main.evaluate('electron.clipboard.readText()');
      ok('the page may copy and notify, and nothing else', rights.copy === 'yes' && copied === 'copied' && rights.notify === 'granted' && rights.read !== 'yes' && rights.camera !== 'yes' && rights.place !== 'yes', JSON.stringify(rights));

      const awake = () => app.main.evaluate("electron.powerSaveBlocker.isStarted(0)");
      w.set('businesses.json', '[{"started":1,"status":"running"}]');
      await until(awake, 'the computer to be kept awake', 70000);
      ok('robots at work keep the computer awake', true);

      await app.main.evaluate(`${MAIN_WINDOW}.hide(), 1`);
      const again = spawnSync('xvfb-run', ['-a', ...ELECTRON], { env: w.env, encoding: 'utf8', timeout: 20000 });
      await until(() => app.main.evaluate(`${MAIN_WINDOW}.isVisible()`), 'the first window');
      ok('a second start ends and shows the first window', again.status === 0, `exit ${again.status}`);

      // closing without a tray quits; the backend stops first
      const close = () => app.main.evaluate(`setTimeout(() => ${MAIN_WINDOW}.close()), 1`);
      await close();
      await until(() => app.main.evaluate('smoke.dialogs.length'), 'the question');
      await sleep(500);
      ok('where there is no tray, closing asks before it stops robots, and Minimize lets them go on', (await app.main.evaluate('smoke.dialogs.join()')) === 'Closing stops your robots' && belonging(w).some((p) => p.includes('fake_backend')));
      w.set('businesses.json', '[]');
      await close();
      ok('without robots at work it quits at once', (await app.end(20000)) === 0);
      await nothingLeft(w, 'an ordinary end');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'falling over and coming back'() {
    const w = fakeWorld('crash');
    const app = await start(w);
    try {
      const page = await app.page(isApp, 'the app\'s page');
      await app.noCover();
      await page.evaluate("document.getElementById('typed').value = 'half a sentence'");
      const pid = () => JSON.parse(fs.readFileSync(path.join(w.env.FAKE_DIR, 'events.jsonl'), 'utf8').trim().split('\n').at(-1)).pid;
      const first = pid();
      w.set('mode', 'slow:1.5');
      process.kill(first, 'SIGKILL');
      const cover = await app.cover('stopped and starts again');
      ok('a crash is said at once, with its log and a way to the folder', (await cover.evaluate("document.getElementById('log').textContent")).includes('INFO starting the fake backend') && (await cover.evaluate("document.querySelector('[data-id=logs]').textContent")) === 'Open the log folder', await cover.evaluate("document.getElementById('text').textContent"));
      await app.noCover();
      ok('it comes back by itself, and what was typed is still there', pid() !== first && (await page.evaluate("document.getElementById('typed').value")) === 'half a sentence');

      page.send('Page.crash').catch(() => {});
      const fresh = await until(async () => {
        const cdp = await app.page(isApp, 'the app\'s page');
        return (await cdp.evaluate("document.getElementById('typed').value === ''")) && cdp;
      }, 'a new page');
      ok('a page that crashes is loaded again', (await fresh.evaluate('document.title')) === 'Fake Business Builder');
      await app.noCover();

      w.set('mode', 'crash');
      process.kill(pid(), 'SIGKILL');
      const waiting = await app.cover('stopped and starts again');
      await until(async () => /Traceback/.test(await waiting.evaluate("document.getElementById('log').textContent")), 'the log\'s lines');
      await shot(waiting, 'crash');
      await screen(app, 'crash-screen');
      const gaveup = await app.cover('keeps stopping', 60000);
      ok('after five quick crashes it stops and asks', /5 times in a row/.test(await gaveup.evaluate("document.getElementById('text').textContent")));
      await shot(gaveup, 'gaveup');
      await gaveup.evaluate("document.querySelector('[data-id=logs]').click()");
      await until(() => w.opened().some((x) => x.endsWith('/logs')), 'the folder');
      ok('the button opens the log folder', fs.readdirSync(path.join(w.profile, 'logs')).join() === 'backend.log,desktop.log', w.opened().at(-1));
      w.set('mode', 'ready');
      await gaveup.evaluate("document.querySelector('[data-id=retry]').click()");
      await app.noCover();
      ok('"Start again" starts it again', true);

      w.set('stop', 'hang');
      await app.main.evaluate("electron.app.quit(), 1");
      const stopping = await app.cover('Stopping robots');
      await shot(stopping, 'stopping');
      await until(() => stopping.evaluate("Boolean(document.querySelector('[data-id=quit-now]'))"), 'the button');
      await shot(stopping, 'stopping-later');
      await stopping.evaluate("document.querySelector('[data-id=quit-now]').click()");
      ok('a stop is shown, and can be hurried', (await app.end(15000)) === 0);
      await nothingLeft(w, 'a hurried end');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'a backend that hangs, and a second window that lost its page'() {
    const w = fakeWorld('hang');
    w.set('children', '');
    const app = await start(w);
    try {
      const page = await app.page(isApp, 'the app\'s page');
      await app.noCover();
      await page.evaluate("document.getElementById('typed').value = 'half a sentence'");
      await page.evaluate("document.getElementById('same').click()", { gesture: true });
      await app.page((u) => u.endsWith('/second'), 'the second window');
      const pid = () => JSON.parse(fs.readFileSync(path.join(w.env.FAKE_DIR, 'events.jsonl'), 'utf8').trim().split('\n').at(-1)).pid;
      const first = pid();
      process.kill(first, 'SIGSTOP');
      await app.cover('does not answer', 200000);
      process.kill(first, 'SIGCONT');
      await app.noCover();
      ok('a backend that does not answer is said, and forgotten when it answers again', pid() === first);
      process.kill(first, 'SIGSTOP');
      const cover = await app.cover('does not answer', 200000);
      await shot(cover, 'silent');
      await app.main.evaluate("electron.BrowserWindow.getAllWindows().find((x) => x.webContents.getURL().endsWith('/second')).webContents.reload(), 1");
      await cover.evaluate("document.querySelector('[data-id=restart]').click()");
      await shot(await app.cover('Starting Business Builder again'), 'restarting');
      await app.noCover();
      ok('"Start it again" ends it and starts another; what was typed is still there', !belonging(w).some((p) => p.startsWith(`${first} `)) && (await page.evaluate("document.getElementById('typed').value")) === 'half a sentence');
      const second = await app.page((u) => u.endsWith('/second'), 'the second window');
      ok('the second window shows its page again', await until(() => second.evaluate("document.getElementById('path').textContent === '/second'"), 'its page'));
      await app.main.evaluate('electron.app.quit(), 1');
      ok('it quits', (await app.end(20000)) === 0);
      await nothingLeft(w, 'that');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'a newer version'() {
    const w = fakeWorld('update');
    let app = await start(w);
    try {
      await app.page(isApp, 'the app\'s page');
      await app.noCover();
      const again = (version) => app.main.evaluate(`electron.app.emit('second-instance', {}, [], '', { version: '${version}' }), 1`);
      const dialogs = (n) => until(async () => (await app.main.evaluate('smoke.dialogs.length')) === n && app.main.evaluate('smoke.dialogs.at(-1)'), `dialog ${n}`);
      await again('99.0.0');
      ok('another version that is opened is explained', (await dialogs(1)).endsWith('is still running') && belonging(w).some((p) => p.includes('fake_backend')));
      fs.writeFileSync(path.join(w.dir, 'runtime-id.json'), '{"id":"new","app":"99.0.0"}');
      await app.main.evaluate(`Object.defineProperty(process, 'resourcesPath', { value: ${JSON.stringify(w.dir)} }), process.getBuiltinModule('node:child_process').spawn = (program, args) => { smoke.relaunch = true; console.log('RELAUNCH', JSON.stringify(args.slice(4))); return { on() { return this; }, unref() {} }; }, smoke.answers.push(1), 1`);
      await again('99.0.0');
      ok('a new version that was installed over this one is said', (await dialogs(2)) === 'A new version is installed');
      ok('"Later" goes on', belonging(w).some((p) => p.includes('fake_backend')) && !(await app.main.evaluate('Boolean(smoke.relaunch)')));
      fs.writeFileSync(path.join(w.dir, 'runtime-id.json'), '{"id":"newer","app":"99.0.1"}');
      ok('it is noticed without a second start too, and "Restart now" quits', (await app.end(150000)) === 0 && /RELAUNCH \[".*electron",/.test(app.out), app.out.match(/RELAUNCH.*/)?.[0]);
      await nothingLeft(w, 'a restart');

      app = await start(w);
      await app.page(isApp, 'the app\'s page');
      await app.noCover();
      w.set('stop', 'clean');
      const quit = spawnSync('xvfb-run', ['-a', ...ELECTRON, '--quit'], { env: w.env, encoding: 'utf8', timeout: 45000 });
      ok('--quit, which the Windows installer calls, returns when the running app has ended', quit.status === 0 && !belonging(w).some((p) => p.includes('fake_backend')), `exit ${quit.status}`);
      ok('the app ended in order', (await app.end(5000)) === 0);
      const nobody = spawnSync('xvfb-run', ['-a', ...ELECTRON, '--quit'], { env: w.env, encoding: 'utf8', timeout: 20000 });
      ok('and at once where nothing runs', nobody.status === 0);
      await nothingLeft(w, 'that');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'update now'() {
    const w = fakeWorld('updatenow');
    const image = path.join(w.dir, 'home', 'Business Builder.AppImage');
    fs.writeFileSync(image, 'old', { mode: 0o755 });
    const name = 'HyperC-Business-Builder-99.0.0-linux-x86_64.AppImage';
    const app = await start(w);
    try {
      await app.page(isApp, 'the app\'s page');
      await app.noCover();
      // this copy is an AppImage now, and GitHub is a list, a checksum and a file that comes slowly
      await app.main.evaluate(`(() => {
        const crypto = process.getBuiltinModule('node:crypto');
        const data = crypto.randomBytes(4000000);
        const sum = crypto.createHash('sha256').update(data).digest('hex');
        Object.assign(smoke, { sum, wrong: true, asked: [] });
        Object.assign(process.env, { APPIMAGE: ${JSON.stringify(image)}, APPDIR: ${JSON.stringify(w.dir)} });
        Object.defineProperty(process, 'resourcesPath', { value: ${JSON.stringify(path.join(w.dir, 'resources'))} });
        Object.defineProperty(electron.app, 'isPackaged', { value: true });
        process.getBuiltinModule('node:child_process').spawn = (program, args) => { smoke.relaunch = true; console.log('RELAUNCH', JSON.stringify(args.slice(4))); return { on() { return this; }, unref() {} }; };
        electron.session.fromPartition('github').protocol.handle('https', async ({ url }) => { // below the app's own filter, as the network is
          smoke.asked.push(url);
          if (smoke.down) return new Response('', { status: 503 });
          if (url.includes('api.github.com')) return new Response(JSON.stringify([{ tag_name: 'v' + electron.app.getVersion(), name: 'mine' + (smoke.mine || ''), prerelease: true }, { tag_name: 'v99.0.0', name: smoke.name || '99.0.0', prerelease: true, assets: [{ name: '${name}', state: 'uploaded', size: data.length, digest: 'sha256:' + sum }] }]));
          if (url.endsWith('SHA256SUMS')) return new Response(sum + '  ${name}\\n');
          let at = 0;
          return new Response(new ReadableStream({ async pull(c) {
            if (at >= data.length) return c.close();
            await new Promise((r) => setTimeout(r, 150));
            const piece = Buffer.from(data.subarray(at, at + 200000));
            if (smoke.wrong) piece[0] ^= 1;
            c.enqueue(piece);
            at += 200000;
          } }));
        });
        return true;
      })()`);
      ok('the session for new versions reaches GitHub and nothing else', (await app.main.evaluate("electron.session.fromPartition('github').fetch('https://example.com/').then(() => 'reached', (e) => e.message)")).includes('BLOCKED') && !(await app.main.evaluate('smoke.asked.length')));
      const closed = () => until(async () => !(await app.targets()).some((t) => t.url.startsWith('hcb-ui://')), 'the window to close');
      const press = () => app.main.evaluate("electron.Menu.getApplicationMenu().getMenuItemById('update').click(), 1");
      const label = () => app.main.evaluate("electron.Menu.getApplicationMenu().getMenuItemById('update').label");
      const count = () => app.main.evaluate('smoke.dialogs.length');
      const hide = (then = '') => app.main.evaluate(`(smoke.win = smoke.win || electron.BrowserWindow.getAllWindows()[0]).hide(), ${then} 1`);
      const look = async () => { // the switch, off and on, asks at once
        const asked = await app.main.evaluate('smoke.asked.length');
        await app.main.evaluate("for (const checked of [false, true]) electron.Menu.getApplicationMenu().getMenuItemById('updates').click({ checked }); 1");
        await until(async () => (await app.main.evaluate('smoke.asked.length')) > asked, 'the question');
        await sleep(500);
      };
      await hide();
      await look();
      const id = path.join(w.dir, 'resources', 'runtime-id.json');
      fs.mkdirSync(path.dirname(id), { recursive: true });
      fs.writeFileSync(id, '{"id":"new","app":"99.0.0"}');
      ok('nobody is asked while there is no window', (await count()) === 0);
      await app.main.evaluate("smoke.answers.push(1), electron.app.emit('second-instance', {}, [], '', { version: '99.0.0' }), 1");
      await sleep(3000);
      ok('a version that lies here already is not offered once more', (await count()) === 1 && (await app.main.evaluate('smoke.dialogs[0]')) === 'A new version is installed');
      fs.rmSync(id);
      await hide('smoke.down = true, smoke.answers.push(1),');
      fs.chmodSync(w.profile, 0o500); // the store cannot keep what was told
      await press();
      await sleep(3000);
      await hide('smoke.win.show(),');
      await sleep(2000);
      fs.chmodSync(w.profile, 0o700);
      ok('news is told once, also without GitHub and with a full disk', (await count()) === 2 && (await app.main.evaluate('smoke.dialogs[1]')) === 'Version 99.0.0 is out', String(await app.main.evaluate('smoke.dialogs')));
      await app.main.evaluate('smoke.down = false, 1');
      await press();
      const small = await app.page((u) => u.startsWith('hcb-ui://app/'), 'the update\'s window');
      const says = (title) => until(async () => (await small.evaluate("document.getElementById('title').textContent")).includes(title), `"${title}"`);
      await says('Downloading version 99.0.0');
      ok('"Update now" downloads, and the app goes on beside it', (await app.main.evaluate('smoke.dialogs.at(-1)')) === 'Version 99.0.0 is out' && belonging(w).some((p) => p.includes('fake_backend')));
      ok('the menu says so', (await label()) === 'Downloading version 99.0.0…');
      await until(async () => (await small.evaluate("document.getElementById('bar').value")) > 20, 'some progress');
      await shot(small, 'update-downloading');
      await says('could not be downloaded');
      ok('a file with another checksum is refused in words', (await small.evaluate("document.getElementById('text').textContent")).includes('not the one that was published') && fs.readFileSync(image, 'utf8') === 'old');
      await shot(small, 'update-refused');
      await app.main.evaluate('smoke.wrong = false, 1');
      await small.evaluate("document.querySelector('[data-id=again]').click()");
      await says('is ready');
      ok('a checked file waits for the member', fs.readFileSync(image, 'utf8') === 'old' && (await label()) === 'Install version 99.0.0…');
      await shot(small, 'update-ready');
      await screen(app, 'update-ready-screen');
      await small.evaluate("document.querySelector('[data-id=later]').click()").catch(() => {});
      await closed();
      await press();
      const again = await app.page((u) => u.startsWith('hcb-ui://app/'), 'the window again');
      await until(async () => (await again.evaluate("document.getElementById('title').textContent")).includes('is ready'), 'the same page');
      ok('"Later" keeps it, and the menu brings it back', true);
      await again.evaluate("document.querySelector('[data-id=later]').click()").catch(() => {});
      await closed();
      await app.main.evaluate("smoke.mine = ' (withdrawn)', 1");
      const before = await count();
      await look();
      const told = await until(async () => (await count()) > before && app.main.evaluate('smoke.dialogs.at(-1)'), 'the words about this version');
      ok('a member who has an update waiting is told that their own version was withdrawn', told.endsWith('was withdrawn') && !told.includes('99.0.0'), told);
      const shown = await app.page((u) => u.startsWith('hcb-ui://app/'), 'the waiting update');
      await shown.evaluate("document.querySelector('[data-id=later]').click()").catch(() => {});
      await closed();
      await app.main.evaluate("smoke.mine = '', 1");
      await app.main.evaluate("smoke.name = 'WITHDRAWN 99.0.0', 1");
      await press();
      const third = await app.page((u) => u.startsWith('hcb-ui://app/'), 'the window once more');
      await until(() => third.evaluate("Boolean(document.querySelector('[data-id=install]'))"), 'its button');
      await third.evaluate("document.querySelector('[data-id=install]').click()").catch(() => {});
      await until(async () => (await app.main.evaluate('smoke.dialogs.at(-1)')) === 'Version 99.0.0 was withdrawn', 'the words about it');
      ok('a version that was taken back meanwhile is not installed, and that is said', fs.readFileSync(image, 'utf8') === 'old' && (await label()) === 'Check for a new version');
      await closed();
      await app.main.evaluate("smoke.name = '', 1");
      await press();
      const last = await app.page((u) => u.startsWith('hcb-ui://app/'), 'the window after that');
      await until(() => last.evaluate("Boolean(document.querySelector('[data-id=install]'))"), 'the checked file again');
      await app.main.evaluate(`Object.defineProperty(process, 'execPath', { value: ${JSON.stringify(path.join(w.dir, 'app'))} }), 1`);
      const sum = await app.main.evaluate('smoke.sum');
      await last.evaluate("document.querySelector('[data-id=install]').click()").catch(() => {}); // (it may close before it answers)
      ok('"Install and restart" stops the robots, quits and starts the same path again', (await app.end(45000)) === 0 && app.out.includes(`RELAUNCH [${JSON.stringify(image)}]`), app.out.match(/RELAUNCH.*/)?.[0]);
      ok('the new version lies in the old one\'s place, and nothing beside it', require('node:crypto').createHash('sha256').update(fs.readFileSync(image)).digest('hex') === sum && !fs.readdirSync(path.dirname(image)).some((n) => n.includes('99.0.0')));
      await nothingLeft(w, 'an update');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'when it cannot start'() {
    const w = fakeWorld('refused');
    w.set('mode', 'already');
    let app = await start(w);
    try {
      const cover = await app.cover('already running');
      await shot(cover, 'already-running');
      ok('a second copy is explained', true, await cover.evaluate("document.getElementById('text').textContent"));
      await cover.evaluate("document.querySelector('[data-id=quit]').click()");
      ok('"Quit" quits', (await app.end(15000)) === 0);
      await nothingLeft(w, 'a refusal');

      app = await start(w);
      await app.cover('already running');
      process.kill(app.pid, 'SIGTERM'); // with nothing to stop, the end comes inside the signal's own call
      ok('SIGTERM ends it there too', (await app.end(15000)) === 0);
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'the end of a stop that hangs, and of the app itself'() {
    const w = fakeWorld('kill');
    w.set('children', '');
    w.set('stop', 'leave'); // its robots would stay
    let app = await start(w);
    try {
      await app.page(isApp, 'the app\'s page');
      await app.noCover();
      process.kill(app.pid, 'SIGTERM');
      ok('SIGTERM quits like the menu', (await app.end(20000)) === 0);
      await nothingLeft(w, 'SIGTERM, with a backend that forgets its robots');

      w.set('stop', 'clean');
      app = await start(w);
      await app.page(isApp, 'the app\'s page');
      await app.noCover();
      process.kill(app.pid, 'SIGKILL');
      await app.end();
      await until(() => !belonging(w).some((p) => p.includes('fake_backend') || p.includes('9876')), 'the backend to stop by itself', 10000);
      ok('when the app is killed, its backend stops by itself', true);

      app = await start(w);
      await app.noCover().catch(() => {});
      await app.page(isApp, 'the app\'s page');
      ok('and the next start works', true);
      w.set('stop', 'hang');
      const t0 = Date.now();
      await app.main.evaluate("electron.app.quit(), 1");
      const code = await app.end(40000);
      ok('a backend that hangs is ended after 25 seconds', code === 0 && Date.now() - t0 > 24000, `${Math.round((Date.now() - t0) / 1000)} s`);
      await nothingLeft(w, 'a hang');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'signing in with the browser'() {
    const w = fakeWorld('signin');
    const app = await start(w);
    try {
      const page = await app.page(isApp, 'the app\'s page');
      await app.noCover();
      w.set('state.json', '{"signin":{"state":"waiting"}}');
      await page.evaluate("window.open('https://api.hyperc.com/app/connect?state=x&redirect_uri=' + encodeURIComponent(location.origin + '/community/signed-in')), 1", { gesture: true });
      await until(() => w.opened().length === 1, 'the browser');
      ok('the sign-in page opens in the system browser', w.opened()[0].startsWith('https://api.hyperc.com/app/connect?'));
      await app.main.evaluate(`${MAIN_WINDOW}.hide(), 1`);
      await sleep(1500);
      ok('nothing happens while the member is there', !(await app.main.evaluate(`${MAIN_WINDOW}.isVisible()`)));
      w.set('state.json', '{"signin":{"state":"done"}}');
      await until(() => app.main.evaluate(`${MAIN_WINDOW}.isVisible()`), 'the window', 5000);
      ok('when it is done the window comes to the front', true);
      await app.main.evaluate("electron.app.quit(), 1");
      ok('it quits', (await app.end(15000)) === 0);
      await nothingLeft(w, 'that');
    } finally {
      await app.kill();
      w.remove();
    }
  },

  async 'a desktop with a tray'() {
    const w = fakeWorld('tray');
    w.set('children', '');
    // a session bus of this run's own, with somebody on it who shows tray icons
    delete w.env.DBUS_SESSION_BUS_ADDRESS;
    const helpers = path.join(ROOT, 'test', 'helpers');
    const items = path.join(w.dir, 'items.txt');
    const wrap = ['dbus-run-session', '--config-file', path.join(helpers, 'bus.conf'), '--', 'sh', '-c', `/usr/bin/python3 '${path.join(helpers, 'tray_watcher.py')}' '${items}' & "$@"; code=$?; kill $!; exit $code`, 'sh'];
    const app = await start(w, { wrap });
    try {
      await app.page(isApp, 'the app\'s page');
      await app.noCover();
      await app.main.evaluate(`setTimeout(() => ${MAIN_WINDOW}.close()), 1`);
      await until(async () => !(await app.main.evaluate(`${MAIN_WINDOW}.isVisible()`)), 'the window to go');
      ok('closing the window leaves the app in the tray, and says so', (await app.main.evaluate('smoke.dialogs.join()')) === 'Business Builder keeps running');
      await until(() => fs.existsSync(items), 'the icon');
      ok('the icon is shown', true, fs.readFileSync(items, 'utf8').trim());
      ok('the backend goes on', belonging(w).some((p) => p.includes('fake_backend')));
      await app.main.evaluate("electron.app.emit('second-instance'), 1");
      await until(() => app.main.evaluate(`${MAIN_WINDOW}.isVisible()`), 'the window');
      await app.main.evaluate(`setTimeout(() => ${MAIN_WINDOW}.close()), 1`);
      await until(async () => !(await app.main.evaluate(`${MAIN_WINDOW}.isVisible()`)), 'the window to go');
      ok('it says so only once', (await app.main.evaluate('smoke.dialogs.length')) === 1);
      const settings = JSON.parse(fs.readFileSync(path.join(w.profile, 'desktop.json'), 'utf8'));
      ok('that and the window\'s place are remembered', settings.trayHintShown && settings.bounds.width > 0, JSON.stringify(settings));
      const click = (id) => app.main.evaluate(`(() => { const find = (m) => { for (const i of m.items) { if (i.id === '${id}') return i; const s = i.submenu && find(i.submenu); if (s) return s; } }; find(electron.Menu.getApplicationMenu()).click(); return true; })()`);
      await click('login');
      const entry = path.join(w.env.HOME, '.config', 'autostart', 'hyperc-business-builder.desktop');
      ok('"Start when I log in" writes the entry', fs.readFileSync(entry, 'utf8').includes('"--hidden"'));
      await click('login');
      ok('and takes it away again', !fs.existsSync(entry));
      await click('quit');
      ok('"Quit and stop robots" quits', (await app.end(20000)) === 0);
      await nothingLeft(w, 'a quit from the tray');

      fs.rmSync(items);
      const hidden = await start(w, { wrap, args: ['--hidden'] });
      try {
        await until(() => fs.existsSync(items), 'the icon');
        ok('started at login there is an icon and no window', (await hidden.main.evaluate("electron.BrowserWindow.getAllWindows().length")) === 0);
        process.kill(hidden.pid, 'SIGTERM');
        await hidden.end();
        await nothingLeft(w, 'that');
      } finally {
        await hidden.kill();
      }
    } finally {
      await app.kill();
      w.remove();
    }
  },
};

if (process.env.SMOKE_PYTHON) {
  parts['the real app'] = async () => {
    const w = world('real');
    w.env.HCB_COMMUNITY_PYTHON = process.env.SMOKE_PYTHON;
    let app = await start(w);
    try {
      const t0 = Date.now();
      const page = await app.page(isApp, 'the app\'s page', 180000);
      await app.noCover();
      const words = () => page.evaluate("document.readyState === 'complete' && document.body.innerText.replace(/\\s+/g, ' ').trim()");
      await until(async () => (await words()).length > 100, 'the first page');
      ok('the app is there', true, `${Math.round((Date.now() - t0) / 1000)} s, "${(await words()).slice(0, 150)}"`);
      await sleep(2000);
      await shot(page, 'real-first');
      const policy = await page.evaluate("fetch('/').then((r) => r.headers.get('content-security-policy'))");
      ok('it answers its own page', (await page.evaluate("fetch('/api/businesses').then((r) => r.status)")) === 200, `CSP: ${policy}`);
      await screen(app, 'real-screen');
      const marked = () => belonging(w).filter((p) => p.includes('hcb_community'));
      const [first] = marked();
      process.kill(Number(first.split(' ')[0]), 'SIGKILL');
      await app.cover('starts again');
      await app.noCover();
      ok('killed, it comes back by itself', marked().length > 0 && marked()[0] !== first && (await page.evaluate("fetch('/api/businesses').then((r) => r.status)")) === 200);
      await sleep(3000);
      await shot(page, 'real-again');
      const t1 = Date.now();
      await app.main.evaluate('electron.app.quit(), 1');
      ok('it quits', (await app.end(40000)) === 0, `${((Date.now() - t1) / 1000).toFixed(1)} s`);
      await nothingLeft(w, 'that');

      // as Windows tells it; only the real backend holds its page's stream open, which would cost five seconds here
      app = await start(w);
      await app.page(isApp, 'the app\'s page', 60000);
      await app.noCover();
      await sleep(2500);
      const log = path.join(w.env.HCB_HOME, 'logs', 'community.log');
      const before = fs.statSync(log).size;
      const t2 = Date.now();
      await app.main.evaluate("setTimeout(() => electron.BrowserWindow.getAllWindows()[0].emit('session-end', {}), 1), 1");
      await until(() => fs.readFileSync(log, 'utf8').slice(before).includes('] stopped'), 'the backend\'s last word', 10000);
      ok('when the computer shuts down it stops in time', Date.now() - t2 < 3000, `${((Date.now() - t2) / 1000).toFixed(1)} s`);
      await app.end(15000);
      await nothingLeft(w, 'a shutdown');
    } catch (err) {
      console.error(app.out.slice(-5000));
      throw err;
    } finally {
      await app.kill();
      w.remove();
    }
  };
}

async function main() {
  if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
  const wanted = process.argv.slice(2);
  for (const [name, run] of Object.entries(parts)) {
    if (wanted.length && !wanted.some((x) => name.includes(x))) continue;
    console.log(`\n${name}`);
    await run();
  }
  console.log(`\nsmoke: ${count()} steps passed`);
}

main().then(
  () => process.exit(0),
  (err) => {
    console.error(`\nsmoke: ${err.stack}`);
    process.exit(1);
  },
);
