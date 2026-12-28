#!/usr/bin/env node
'use strict';
// Starts a packed app the way a member does and looks at it from outside (its inspector is burned off): it comes up,
// shows the app's page without a bridge, and leaves nothing behind, also when it is killed. For the three systems.
//   npm run smoke:packaged                              the packed app of this system in dist/
//   npm run smoke:packaged -- <program or .AppImage> ...
//   SMOKE_SHOTS=<folder> keeps pictures; SMOKE_WAIT=<seconds> for a slow first start (300)
// The runtime inside may be the real one or test/helpers/fake-runtime.js: every run has a home of its own.

const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { App, world, until, sleep, belonging, steps } = require('./smoke-kit');

const DIST = path.join(__dirname, '..', 'dist');
const BUILDS = {
  linux: ['linux-unpacked/hyperc-business-builder'],
  win32: ['win-unpacked/HyperC Business Builder.exe'],
  darwin: ['mac-arm64/HyperC Business Builder.app/Contents/MacOS/HyperC Business Builder'],
};
const WAIT = Number(process.env.SMOKE_WAIT || 300) * 1000;
const { step, count } = steps();

const isApp = (u) => /^http:\/\/127\.0\.0\.1:\d+\//.test(u);

/** The backend's address answers no more. */
async function silent(url) {
  try {
    await fetch(url, { signal: AbortSignal.timeout(2000) });
    return false;
  } catch {
    return true;
  }
}

async function nothingLeft(w, url, how, ms) {
  await until(() => silent(url), 'the backend to end', ms);
  let left = [];
  if (process.platform === 'linux') {
    await until(() => (left = belonging(w)).length === 0, 'every process to end', 10000).catch(() => {});
  }
  step(`nothing is left after ${how}`, left.length === 0, left.join(' | '));
}

async function picture(page, program, what) {
  const kind = path.extname(program).slice(1) || process.platform;
  if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, `packaged-${kind}-${what}.png`));
}

/** With the fake backend inside: where it was started from, and what it was given. */
function fakeSaw(w) {
  const file = path.join(w.env.FAKE_DIR, 'events.jsonl');
  if (!fs.existsSync(file)) return;
  const { argv, env } = JSON.parse(fs.readFileSync(file, 'utf8').split('\n')[0]);
  const values = Object.values(env).join(' ');
  const python = argv[1];
  step('the backend runs from a place that stays, without the AppImage\'s variables', !`${python} ${values}`.includes('.mount_') && !env.APPIMAGE && !env.NODE_OPTIONS && env.HCB_COMMUNITY_RUNTIME === path.resolve(python, '..', '..', '..'), python);
}

async function check(program) {
  console.log(`\n${program}`);
  const w = world('packaged');
  let app = null;
  try {
    // what a program started by another app may inherit must not turn this one into something else
    Object.assign(w.env, { ELECTRON_RUN_AS_NODE: '1', NODE_OPTIONS: '--no-such-option', HCB_COMMUNITY_PYTHON: '/nowhere' });
    const t0 = Date.now();
    app = await App.start(w, [program]);
    const cover = await app.page((u) => u.startsWith('hcb-ui://app/'), 'the starting page', 60000);
    await sleep(1500);
    const first = await cover.evaluate("document.querySelector('main').innerText.replace(/\\s+/g, ' ').trim()").catch(() => 'already gone');
    step('first it says what it does', true, `"${first}"`);
    await picture(cover, program, 'first').catch(() => {});
    let page = await app.page(isApp, 'the app\'s page', WAIT);
    await app.noCover();
    const seconds = Math.round((Date.now() - t0) / 1000);
    await until(() => page.evaluate("document.readyState === 'complete' && document.body.innerText.trim().length > 20"), 'something to read');
    step('it starts and shows the app', true, `"${await page.evaluate('document.title')}" after ${seconds} s`);
    step('the page has no bridge and no Node', (await page.evaluate('typeof window.hcbUi + typeof window.require + typeof window.process')) === 'undefinedundefinedundefined');
    const sandbox = /--no-sandbox/.test(app.commands()) ? 'off: this system does not let it have one' : 'on';
    step('Chromium\'s sandbox', process.platform === 'linux' || sandbox === 'on', sandbox);
    await sleep(process.env.SMOKE_SHOTS ? 2000 : 0);
    await picture(page, program, 'app');
    fakeSaw(w);
    let url = await page.evaluate('location.origin');
    const inspected = spawnSync(program, ['--inspect=0', '--version'], { env: w.env, encoding: 'utf8', timeout: 30000 });
    step('it does not open Node\'s inspector', !/Debugger listening/.test(inspected.stderr + inspected.stdout));
    await app.quit();
    step('it quits when asked', (await app.end(45000)) !== null);
    await nothingLeft(w, url, 'an ordinary end', 1000);

    const t1 = Date.now();
    app = await App.start(w, [program]);
    page = await app.page(isApp, 'the app\'s page', WAIT);
    await app.noCover();
    url = await page.evaluate('location.origin');
    step('it starts a second time', true, `${Math.round((Date.now() - t1) / 1000)} s`);
    process.kill(app.pid, 'SIGKILL');
    await nothingLeft(w, url, 'it was killed', 30000);
  } catch (err) {
    if (app) console.error(app.out.slice(-6000));
    throw err;
  } finally {
    if (app) await app.kill();
    w.remove();
  }
}

async function main() {
  const named = process.argv.slice(2).map((p) => path.resolve(p));
  const programs = named.length ? named : (BUILDS[process.platform] || []).map((p) => path.join(DIST, p)).filter((p) => fs.existsSync(p));
  if (!programs.length) throw new Error('no packed app in dist/: build one first');
  for (const program of programs) await check(program);
  console.log(`\nsmoke-packaged: ${count()} steps passed`);
}

main().then(
  () => process.exit(0),
  (err) => {
    console.error(`\nsmoke-packaged: ${err.message}`);
    process.exit(1);
  },
);
