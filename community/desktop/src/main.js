'use strict';
// HyperC Business Builder, community edition: the desktop program.
//
// It runs one child, the app's Python backend (backend.js), and shows its page. The page comes from
// http://127.0.0.1:<port>/ in a sandboxed window without any bridge to this program. While there is nothing to show
// (starting, fallen over, stopping) the desktop's own small page lies on top of it, so a page with something half
// typed in it is still there when the app is back.

const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');
const { app, BrowserWindow, WebContentsView, Tray, Menu, shell, dialog, ipcMain, protocol, session, screen, nativeImage, clipboard, powerMonitor, powerSaveBlocker } = require('electron');

const { setAutostart, linuxCommand, startAfter, HIDDEN } = require('./autostart');
const { Awake, atWork } = require('./awake');
const { Backend } = require('./backend');
const { createLogger, RollingFile } = require('./log');
const menus = require('./menus');
const policy = require('./policy');
const runtime = require('./runtime');
const { Store } = require('./store');
const { hasTray } = require('./tray-host');
const { Updater, placeOf, FILES } = require('./updater');
const { Updates, newer } = require('./updates');
const words = require('./words');
const pkg = require('../package.json');

const NAME = 'HyperC Business Builder';
const MAC = process.platform === 'darwin';
const PARTITION = 'persist:app';
const GITHUB = 'github'; // a session for new versions alone, kept in memory: the desktop's own loads nothing from a network
const UI_SCHEME = 'hcb-ui';
const UI_PAGE = `${UI_SCHEME}://app/status.html`;
const UI_DIR = path.join(__dirname, 'ui');
const UI_FILES = Object.freeze({
  'status.html': 'text/html; charset=utf-8',
  'status.js': 'text/javascript; charset=utf-8',
  'status.css': 'text/css; charset=utf-8',
});
const UI_CSP = "default-src 'none'; script-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const ASSETS = path.join(__dirname, '..', 'assets');
const BACKGROUND = '#0b1019';
const LOOK_EVERY_MS = 60000; // how often it asks whether robots work
const LOOK_AGAIN_MS = 10000; // and how soon after no answer
const MOST_MISSED = 3; // so many questions without an answer, of up to 20 s each, and the member is told
const LAST_MOMENT_MS = 4000; // Windows ends a program five seconds after it said that the session ends
const SIGN_IN_MS = 15 * 60000; // how long it waits for a sign-in in the browser
const BLANK_WINDOW_MS = 120000; // an empty window that nobody points anywhere is closed after this

runtime.dropMount(process.env, process.env.APPDIR); // the member's browser is started with this environment
// The system's keyring may ask for a password to guard the key of our cookies, and the app keeps no secret in them.
if (process.platform === 'linux') app.commandLine.appendSwitch('password-store', 'basic');
if (MAC) app.commandLine.appendSwitch('use-mock-keychain');
// The Windows installer starts the app with this before it replaces it (packaging/installer.nsh).
const QUITS_OTHER = process.argv.includes('--quit');
// Before anything reads the profile. (No space in it on Linux, as everything else there.)
if (process.env.HCB_DESKTOP_USER_DATA) app.setPath('userData', path.resolve(process.env.HCB_DESKTOP_USER_DATA));
else if (process.platform === 'linux') app.setPath('userData', path.join(app.getPath('appData'), pkg.name));
if (process.platform === 'win32') app.setAppUserModelId('com.hyperc.businessbuilder.community');
protocol.registerSchemesAsPrivileged([{ scheme: UI_SCHEME, privileges: { standard: true, secure: true } }]);
// `--no-sandbox` comes only from the Linux launcher, on a system that offers Chromium no sandbox at all.
const SANDBOXED = !app.commandLine.hasSwitch('no-sandbox');
if (SANDBOXED) app.enableSandbox();

const LOGS = path.join(app.getPath('userData'), 'logs');
const log = createLogger({ dir: LOGS, echo: !app.isPackaged, level: process.env.HCB_DESKTOP_DEBUG === '1' ? 'debug' : 'info' });

let store = null;
let backend = null;
let appUrl = null; // the app's address, kept while the backend is away: its pages stay its pages
let awake = null;
let updates = null;
let news = { newest: null, withdrawn: false, file: null, out: [] }; // the newer version that can be downloaded, and its file for this system
let updater = null;
let updateWindow = null; // the small window that shows an update
let updateWas = 'idle'; // the updater's state before
let tray = null;
let trayShows = '';
let main = null; // the main window
let mainPage = { origin: null, ok: false, problem: null, tries: 0 }; // what its page is, below the desktop's own
let cover = null; // the desktop's own page on top of it, while there is one
let coverTimer = null;
let working = false; // robots are at work
let missed = 0; // questions in a row that the backend left without an answer
let installedSeen = null; // what lay on the disk at the last look
const startedAs = runtime.installed(process.resourcesPath); // what runs
let installedKnown = startedAs; // or what the member was told about
let talking = 0; // open questions about versions: one at a time
let told = ''; // the news that was told, also where the store cannot keep it
let closing = false; // the close button was pressed and is being answered
const lost = new WeakSet(); // second windows whose page could not be loaded
let quitting = false;
let finished = false;
let signInTurn = 0;
let asking = false; // the member asked for a newer version, and GitHub has not answered yet

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const alive = (win) => Boolean(win) && !win.isDestroyed();

// ---- one program at a time, and its end ------------------------------------------------------------------------

if (QUITS_OTHER) quitOther();
else if (!app.requestSingleInstanceLock({ version: app.getVersion() })) app.quit();
else {
  app.on('second-instance', (_event, _argv, _dir, other) => secondStart(other || {}));
  app.on('activate', () => app.isReady() && showMain());
  app.on('window-all-closed', () => {}); // robots go on without a window; quit() ends the program
  app.on('before-quit', (event) => {
    if (finished || !backend) return;
    event.preventDefault();
    quit();
  });
  app.on('web-contents-created', (_event, contents) => harden(contents));
  for (const name of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(name, () => app.quit());
  process.on('uncaughtException', (err) => log.error(`uncaught: ${err && err.stack}`));
  process.on('unhandledRejection', (err) => log.error(`unhandled rejection: ${err && (err.stack || err)}`));
  app
    .whenReady()
    .then(onReady)
    .catch((err) => {
      log.error(`start-up failed: ${err && err.stack}`);
      dialog.showErrorBox(`${NAME} could not start`, `${err && err.message}\n\nThe log is in ${LOGS}`);
      finished = true;
      app.exit(1);
    });
}

/** `--quit`: ask the running app to end, which stops its robots first, and return when it is gone. */
async function quitOther() {
  const until = Date.now() + 40000;
  while (!app.requestSingleInstanceLock({ quit: true }) && Date.now() < until) await sleep(500);
  app.exit(0);
}

/** Somebody started the app again: they want to see it, or it is the installer. */
async function secondStart(other) {
  if (other.quit) {
    app.quit();
    return;
  }
  showMain();
  if (!store || quitting || (await toldOfNewVersion())) return;
  const theirs = other.version;
  if (typeof theirs !== 'string' || !/^[\w.+-]{1,40}$/.test(theirs) || theirs === app.getVersion()) return;
  if ((await question({ type: 'question', defaultId: 1, cancelId: 1, ...words.otherVersion(theirs, app.getVersion()) })) === 0) app.quit();
}

/** A question about versions; while it is open, tellNews() asks none. */
async function question(options) {
  talking += 1;
  try {
    const all = { type: 'info', title: NAME, defaultId: 0, noLink: true, ...options };
    return (await (alive(main) && main.isVisible() ? dialog.showMessageBox(main, all) : dialog.showMessageBox(all))).response;
  } finally {
    talking -= 1;
    setTimeout(tellNews, 1000); // what came meanwhile
  }
}

/** Whether a newer package took the place of this one; the member is asked once whether to restart. */
async function toldOfNewVersion() {
  const now = runtime.installed(process.resourcesPath);
  if (!now || now === installedKnown || quitting || updater?.state.name === 'installing') return false;
  installedKnown = now;
  log.info('another version was installed over this one');
  if ((await question({ cancelId: 1, ...words.newVersion() })) === 0) startAgain();
  return true;
}

/** End this app, robots first, and start what lies in its place now. (Linux; on Windows the installer does it.) */
function startAgain() {
  if (quitting) return; // the member chose Quit while it was installed: the new version comes at the next start
  const command = linuxCommand({ packaged: app.isPackaged, launcher: pkg.name, appPath: app.getAppPath() });
  app.once('quit', () => startAfter(command)); // not before: the member can still change their mind while the robots stop
  app.quit();
}

/** An answer about new versions. */
function onUpdates(got) {
  news = got;
  // What was downloaded and waits is not the newest any more, or was taken back. (It stays when only this version became a
  // stable one, whose members hear of no previews: the member chose it before.)
  const { name, version } = updater.state;
  if (['ready', 'asking', 'failed'].includes(name) && (!got.out.includes(version) || (got.newest && newer(got.newest, version)))) {
    const seen = alive(updateWindow);
    updater.cancel();
    if (seen && name !== 'failed' && !got.newest) question(words.takenBack(version, app.getVersion()));
  }
  buildMenus();
  tellNews();
}

const newsKey = () => (news.withdrawn ? `withdrawn ${app.getVersion()}, ${news.newest}` : news.newest);

/** Each is told once, and stays in the menu. While the app is in the tray only it waits for the window (createMain). */
async function tellNews() {
  const key = newsKey();
  if (!key || asking || talking || quitting || !updater || told === key || store.get('updateTold') === key || !(alive(main) && main.isVisible())) return;
  if (runtime.installed(process.resourcesPath) !== startedAs) return; // another version lies here already: toldOfNewVersion()
  const { name, version } = updater.state;
  if (name === 'idle') await offerUpdate();
  else if (news.withdrawn && ['ready', 'failed'].includes(name)) {
    tellOnce(key);
    if ((await question({ type: 'warning', cancelId: 1, ...words.withdrawnWaiting(version, app.getVersion()) })) === 0 && updater.state.name !== 'idle') showUpdate();
  }
}

function tellOnce(key) {
  told = key;
  store.set('updateTold', key);
}

async function offerUpdate() {
  tellOnce(newsKey());
  const got = { ...news, file: updater.can(news.file) ? news.file : null };
  const response = await question({ type: got.withdrawn ? 'warning' : 'info', cancelId: 1, ...words.update(got, app.getVersion()) });
  if (quitting || response === 1) return;
  if (response === 0 && got.file) {
    showUpdate();
    updater.download(got.file);
  } else ACTIONS.releases();
}

/** The menu's entry: what is under way, else the newest version, asked for anew. */
async function update() {
  if (asking || quitting) return;
  if (talking) {
    showMain(); // the question is there
    return;
  }
  if (updater.state.name !== 'idle') {
    showUpdate();
    return;
  }
  if (runtime.installed(process.resourcesPath) !== startedAs) {
    installedKnown = startedAs; // it is here already, and needs a restart only
    showMain();
    await toldOfNewVersion();
    return;
  }
  if (!placeHere()) {
    ACTIONS.releases();
    return;
  }
  asking = true;
  const answered = await updates.look({ asked: true });
  asking = false;
  if (quitting || updater.state.name !== 'idle') return;
  const some = newsKey(); // from now, or without an answer from before
  if (some) tellOnce(some); // or the window that is shown now would tell it too
  showMain();
  if (some) {
    await offerUpdate();
    return;
  }
  if ((await question({ cancelId: 0, ...words.noUpdate(answered, app.getVersion()) })) === 1) ACTIONS.releases();
}

/** What this version was published as when GitHub last said it. */
function versionKind() {
  const [version, kind] = store.get('versionKind').split(' ');
  return version === app.getVersion() && ['stable', 'preview'].includes(kind) ? kind : null;
}

const placeHere = () => placeOf({ packaged: app.isPackaged, userData: app.getPath('userData'), resourcesPath: process.resourcesPath });

/** News of an update: the taskbar, the menu, the small window. */
function onUpdater(state) {
  if (alive(main)) main.setProgressBar(state.name === 'downloading' ? state.got / state.total : ['checking', 'installing'].includes(state.name) ? 2 : -1);
  buildMenus();
  if (state.name === 'idle') {
    if (alive(updateWindow)) updateWindow.destroy();
  } else if (['ready', 'failed'].includes(state.name) && updateWas !== 'asking' && !quitting) showUpdate({ quietly: true });
  updateWas = state.name;
  drawUpdate();
}

function drawUpdate() {
  if (alive(updateWindow) && updater.state.name !== 'idle') updateWindow.webContents.send('ui:page', words.updating(updater.state));
}

/** Closing it stops nothing: the menu brings it back. */
function showUpdate({ quietly = false } = {}) {
  if (!alive(updateWindow)) {
    const win = new BrowserWindow({ ...windowOptions(), width: 560, height: 420, minWidth: 420, minHeight: 320, maximizable: false, fullscreenable: false, show: false, webPreferences: { ...PAGE_PREFS, preload: path.join(UI_DIR, 'preload.js') } });
    updateWindow = win;
    win.removeMenu();
    win.on('closed', () => {
      if (updateWindow === win) updateWindow = null;
      updater.later();
    });
    win.webContents.loadURL(UI_PAGE).catch((err) => log.error(`the update's page did not load: ${err.message}`));
  }
  if (quietly && updateWindow.isVisible()) return;
  if (quietly) updateWindow.showInactive();
  else updateWindow.show();
}

function actUpdate(id) {
  const { state } = updater;
  if (id === 'cancel') updater.cancel();
  else if (id === 'install') installUpdate();
  else if (id === 'again' && state.name === 'failed') updater.download(state.file);
  else if (id === 'page') ACTIONS.releases();
  else if (id === 'later') {
    if (state.name === 'failed') updater.cancel();
    else if (alive(updateWindow)) updateWindow.close();
  }
}

/** It may have waited for days: a version that was taken back, or is no longer the newest, is not installed. */
async function installUpdate() {
  if (asking || updater.state.name !== 'ready') return;
  await updater.installAfter(async () => {
    asking = true;
    await updates.look({ asked: true }); // (onUpdates puts it aside; without an answer it goes on)
    asking = false;
    if (quitting) updater.later();
  });
  if (!quitting && updater.state.name === 'idle' && news.newest) offerUpdate();
}

async function onReady() {
  if (await movedToApplications()) return;
  log.info(`${NAME} ${app.getVersion()} on ${process.platform}/${process.arch}, Electron ${process.versions.electron}${SANDBOXED ? '' : ', WITHOUT a sandbox: this system offers none'}`);
  store = new Store({ dir: app.getPath('userData'), log }).load();
  awake = new Awake({ blocker: powerSaveBlocker, log });
  const output = new RollingFile(path.join(LOGS, 'backend.log'), { maxBytes: 5 * 1024 * 1024 });
  const home = os.homedir();
  backend = new Backend({
    locate: (progress, signal, again) => runtime.locate({ packaged: app.isPackaged, resourcesPath: process.resourcesPath, progress, signal, again, log }),
    env: (rt, mark) => runtime.childEnv(process.env, { runtime: rt, mark, version: app.getVersion(), packaged: app.isPackaged, checkout: path.resolve(__dirname, '..', '..', '..') }),
    cwd: path.join(app.getPath('userData'), 'cwd'),
    runFile: path.join(app.getPath('userData'), 'run.json'),
    ours: [process.env.HCB_HOME || path.join(home, '.hyperc-business'), process.env.HCB_WORKDIR || path.join(home, 'hyperc-business')],
    output,
    log,
  });
  backend.on('state', onBackend);
  updates = new Updates({ page: menus.releasesPage(pkg), version: app.getVersion(), fetch: (url, options) => session.fromPartition(GITHUB).fetch(url, options), wanted: () => store.get('tellUpdates'), found: onUpdates, named: (version) => FILES[placeHere()?.kind]?.(version) || null, was: versionKind, remember: (kind) => store.set('versionKind', `${app.getVersion()} ${kind}`), log: (level, text) => log[level](text) });
  updater = new Updater({ page: menus.releasesPage(pkg), place: placeHere, fetch: (url, options) => session.fromPartition(GITHUB).fetch(url, options), changed: onUpdater, restart: startAgain, log: (level, text) => log[level](text), output: path.join(LOGS, 'update.log') });
  if (app.isPackaged) {
    updates.start();
    setTimeout(() => updater.tidy(app.getVersion()), 90000).unref(); // (the installer that started this version is gone by then)
  }

  prepareSessions();
  ipcMain.on('ui:hello', (event) => ({ cover: drawCover, update: drawUpdate })[fromUi(event)]?.());
  ipcMain.on('ui:act', (event, id) => ({ cover: act, update: actUpdate })[fromUi(event)]?.(id));
  powerMonitor.on('shutdown', (event) => {
    event.preventDefault();
    app.quit();
  });
  if (store.get('launchAtLogin')) applyAutostart(true); // the app may have moved since
  buildMenus();
  setTimeout(watch, LOOK_EVERY_MS).unref();

  backend.start();
  if (startedByComputer()) startHidden();
  else showMain();
}

/** macOS runs an app from the .dmg, or a downloaded one, at a path that is gone at the next start. (Not tried on a Mac.) */
async function movedToApplications() {
  if (!MAC || !app.isPackaged || startedByComputer() || !policy.isPassingPlace(process.execPath) || app.isInApplicationsFolder()) return false;
  const { response } = await dialog.showMessageBox({ type: 'question', title: NAME, defaultId: 0, cancelId: 1, noLink: true, ...words.moveApp() });
  if (response !== 0) return false;
  try {
    return app.moveToApplicationsFolder(); // it starts again from there by itself
  } catch (err) {
    log.warn(`the app could not be moved to Applications: ${err.message}`);
    return false;
  }
}

function startedByComputer() {
  return process.argv.includes(HIDDEN) || (MAC && app.getLoginItemSettings().wasOpenedAtLogin);
}

/** Started at login: only the tray, once the desktop shows it; where it never does, a minimised window. */
async function startHidden() {
  if (MAC) return;
  if (process.platform === 'win32') createMain(); // Windows tells only windows that the session ends
  for (let i = 0; i < 12 && !quitting; i += 1) {
    if (await ensureTray()) return;
    await sleep(5000);
  }
  if (!alive(main) && !quitting) showMain({ minimized: true });
}

// ---- the backend -----------------------------------------------------------------------------------------------

function onBackend(state) {
  missed = 0;
  if (state.name === 'running') {
    appUrl = state.url;
    const { origin } = new URL(state.url);
    if (alive(main) && (!mainPage.ok || mainPage.origin !== origin)) loadApp();
    for (const win of BrowserWindow.getAllWindows()) if (win !== main) bringBack(win, origin);
    setTimeout(look, 5000);
  } else {
    setWorking(false);
  }
  if ((state.name === 'failed' || state.name === 'gaveup') && !quitting && !(alive(main) && main.isVisible())) showMain({ quietly: true });
  drawCover();
  buildMenus();
}

/** A second window goes on at the app's new address, when its old port was taken, and loads what it could not load. */
function bringBack(win, origin) {
  const url = win.webContents.getURL();
  const was = policy.originOf(url);
  if (was && (was !== origin || lost.has(win.webContents))) win.loadURL(origin + url.slice(was.length)).catch(() => {});
}

/** GET a page of the backend as JSON: null when it answers something else, undefined when it does not answer. */
async function ask(pathname, ms = 20000) {
  if (!backend.url) return null;
  try {
    const res = await fetch(new URL(pathname, backend.url), { signal: AbortSignal.timeout(ms) });
    return res.ok ? await res.json().catch(() => null) : null;
  } catch {
    return undefined;
  }
}

/** Whether robots work, and whether the backend answers at all. */
async function look() {
  const { url } = backend;
  const list = await ask('api/businesses');
  if (backend.url !== url) return; // it stopped or started meanwhile
  missed = list === undefined ? missed + 1 : 0;
  if (list) setWorking(atWork(list));
  buildMenus();
  drawCover();
}

async function watch() {
  await look();
  setTimeout(watch, missed ? LOOK_AGAIN_MS : LOOK_EVERY_MS).unref();
  const now = runtime.installed(process.resourcesPath);
  if (now === installedSeen) toldOfNewVersion(); // not at the first sight: the installer may still be at work
  installedSeen = now;
}

/** The backend's state, or "silent" while it runs and answers nothing. */
function stateNow() {
  const state = backend.view();
  return state.name === 'running' && missed >= MOST_MISSED ? { ...state, name: 'silent' } : state;
}

function setWorking(on) {
  working = on && Boolean(backend.url);
  awake.apply(working && store.get('keepAwake'));
  buildMenus();
}

// ---- windows ---------------------------------------------------------------------------------------------------

const PAGE_PREFS = Object.freeze({
  contextIsolation: true,
  sandbox: true,
  nodeIntegration: false,
  nodeIntegrationInSubFrames: false,
  webSecurity: true,
  webviewTag: false,
  navigateOnDragDrop: false,
  safeDialogs: true,
  spellcheck: false, // Chromium fetches its dictionaries from Google
});

function windowOptions(more = {}) {
  return {
    width: 1280,
    height: 860,
    minWidth: 480,
    minHeight: 400,
    title: NAME,
    icon: MAC ? undefined : path.join(ASSETS, 'icon.png'),
    backgroundColor: BACKGROUND,
    webPreferences: { ...PAGE_PREFS, partition: PARTITION },
    ...more,
  };
}

/** The last place of the window, if a screen still shows it. */
function lastBounds() {
  const b = store.get('bounds');
  if (!b) return {};
  const area = screen.getDisplayMatching(b).workArea;
  const seen = Math.min(b.x + b.width, area.x + area.width) - Math.max(b.x, area.x) > 200 && b.y >= area.y - 10 && b.y < area.y + area.height - 100;
  return seen ? b : { width: Math.min(b.width, area.width), height: Math.min(b.height, area.height) };
}

/** Bring the main window to the front, or make it. `quietly`: show it without taking the keyboard from the member. */
function showMain({ quietly = false, minimized = false } = {}) {
  if (!store) return; // a second start in the first moment: the window comes anyway
  if (!alive(main)) createMain();
  if (minimized) main.minimize();
  else if (quietly) main.showInactive();
  else {
    if (main.isMinimized()) main.restore();
    main.show();
    main.focus();
  }
}

function createMain() {
  main = new BrowserWindow(windowOptions({ ...lastBounds(), show: false }));
  mainPage = { origin: null, ok: false, problem: null, tries: 0 };
  const win = main;
  const contents = win.webContents;
  win.on('show', () => setTimeout(tellNews, 1000)); // what came while there was no window
  win.on('close', (event) => {
    if (finished) return;
    event.preventDefault();
    if (!win.isMinimized()) store.set('bounds', win.getNormalBounds());
    if (quitting) win.hide();
    else closeMain();
  });
  win.on('closed', () => {
    if (main === win) main = null;
    cover = null;
  });
  win.on('resize', placeCover);
  win.on('session-end', sessionEnds); // Windows alone sends it
  contents.on('dom-ready', () => {
    if (mainPage.problem || !policy.sameOrigin(contents.getURL(), appUrl)) return;
    mainPage = { origin: policy.originOf(contents.getURL()), ok: true, problem: null, tries: 0 };
    drawCover();
  });
  contents.on('did-fail-load', (_event, code, description, _url, isMainFrame) => {
    if (!isMainFrame || code === -3) return; // -3: another navigation took its place
    log.warn(`the app's page did not load: ${description} (${code})`);
    pageFailed(description);
  });
  contents.on('render-process-gone', (_event, details) => {
    if (details.reason === 'clean-exit') return;
    log.warn(`the app's page stopped (${details.reason})`);
    pageFailed(`the page stopped: ${details.reason}`);
  });
  if (backend.url) loadApp();
  drawCover();
}

function loadApp({ again = false } = {}) {
  if (!again) mainPage.tries = 0;
  // the same place in the app as before: its pages are named after the "#"
  const hash = mainPage.origin ? safeHash(main.webContents.getURL()) : '';
  mainPage = { ...mainPage, ok: false, problem: null };
  main.webContents.loadURL(backend.url + hash).catch(() => {}); // failures arrive as did-fail-load
  drawCover();
}

function safeHash(url) {
  try {
    return new URL(url).hash;
  } catch {
    return '';
  }
}

/** Try again three times; then the cover says so and offers a button. While the backend is away its return reloads. */
function pageFailed(problem) {
  mainPage = { ...mainPage, ok: false, problem, tries: mainPage.tries + 1 };
  if (backend.url && mainPage.tries <= 3) {
    setTimeout(() => alive(main) && backend.url && mainPage.problem && loadApp({ again: true }), 1000 * mainPage.tries);
  }
  drawCover();
}

/** Close was pressed: one answer at a time. */
async function closeMain() {
  if (closing) return;
  closing = true;
  try {
    await hideOrQuit();
  } finally {
    closing = false;
  }
}

/** Robots go on in the background where the member can find the app again; else it quits, and asks first if they work. */
async function hideOrQuit() {
  const busy = !['failed', 'gaveup'].includes(backend.state.name);
  if (!busy || !(MAC || (await ensureTray()))) {
    const list = await ask('api/businesses', 2000); // the last look may be a minute old
    if (list) setWorking(atWork(list));
    if (working) {
      const { response } = await dialog.showMessageBox(main, { type: 'warning', title: NAME, defaultId: 0, cancelId: 0, noLink: true, ...words.closeStops() });
      if (response !== 1) {
        if (alive(main) && !quitting) main.minimize();
        return;
      }
    }
    app.quit();
    return;
  }
  if (!store.get('trayHintShown')) {
    const hint = words.trayHint(process.platform);
    const { response } = await dialog.showMessageBox(main, { type: 'info', title: NAME, defaultId: 0, cancelId: 0, noLink: true, ...hint });
    store.set('trayHintShown', true);
    if (response === 1) {
      app.quit();
      return;
    }
  }
  if (alive(main) && !quitting) main.hide();
}

// ---- the desktop's own page, on top of the main window -----------------------------------------------------------

/** What it says now, or null while the app itself can be seen. */
function coverPage() {
  const state = stateNow();
  if (state.name !== 'running') return words.page(state);
  if (mainPage.ok) return null;
  if (mainPage.problem && mainPage.tries > 3) return words.page({ name: 'page', message: mainPage.problem });
  return words.page({ name: 'starting', since: state.since });
}

function drawCover() {
  if (!alive(main)) return;
  const page = coverPage();
  if (!page) {
    removeCover();
    return;
  }
  if (!cover) {
    cover = new WebContentsView({ webPreferences: { ...PAGE_PREFS, preload: path.join(UI_DIR, 'preload.js') } });
    cover.setBackgroundColor(BACKGROUND);
    main.contentView.addChildView(cover);
    placeCover();
    cover.webContents.loadURL(UI_PAGE).catch((err) => log.error(`the status page did not load: ${err.message}`));
    coverTimer = setInterval(drawCover, 1000); // seconds that count down, words that change with the wait
  }
  cover.webContents.send('ui:page', page);
}

function placeCover() {
  if (!cover || !alive(main)) return;
  const [width, height] = main.getContentSize();
  cover.setBounds({ x: 0, y: 0, width, height });
}

function removeCover() {
  if (!cover) return;
  clearInterval(coverTimer);
  const focused = cover.webContents.isFocused();
  main.contentView.removeChildView(cover);
  cover.webContents.close();
  cover = null;
  if (focused) main.webContents.focus();
}

/** Which of the desktop's own pages this is, or null. */
function uiOf(contents) {
  if (cover && contents === cover.webContents) return 'cover';
  return alive(updateWindow) && contents === updateWindow.webContents ? 'update' : null;
}

/** Only the desktop's own pages, in their own frame, may press a button. */
function fromUi(event) {
  const frame = event.senderFrame;
  const which = frame && !frame.parent && frame.url === UI_PAGE ? uiOf(event.sender) : null;
  if (!which) log.warn('refused a message from a page that may not send one');
  return which;
}

function act(id) {
  if (id === 'retry') {
    if (backend.url) loadApp();
    else backend.startNow();
  } else if (id === 'repair') backend.repair();
  else if (id === 'restart') backend.restart();
  else if (id === 'logs') openLogs();
  else if (id === 'quit') app.quit();
  else if (id === 'quit-now' && quitting) backend.forceStop();
}

// ---- what pages may do -------------------------------------------------------------------------------------------

function prepareSessions() {
  const own = session.defaultSession; // the desktop's page
  own.protocol.handle(UI_SCHEME, uiResponse);
  own.webRequest.onBeforeRequest((details, done) => done({ cancel: !/^(?:hcb-ui|devtools):/.test(details.url) }));
  session.fromPartition(GITHUB).webRequest.onBeforeRequest((details, done) => done({ cancel: !policy.isGithub(details.url) }));
  own.setPermissionRequestHandler((_contents, _permission, done) => done(false));
  own.setPermissionCheckHandler(() => false);

  const pages = session.fromPartition(PARTITION); // the app's
  pages.setPermissionRequestHandler((_contents, permission, done, details) => done(mayUse(permission, details.requestingUrl)));
  pages.setPermissionCheckHandler((_contents, permission, origin) => mayUse(permission, origin));
  pages.setDevicePermissionHandler(() => false);
  pages.on('will-download', onDownload);
}

function mayUse(permission, url) {
  return policy.permissionAllowed({ permission, url, appUrl });
}

/** Exactly the files of src/ui, by name. */
function uiResponse(request) {
  const name = request.url.startsWith(`${UI_SCHEME}://app/`) ? request.url.slice(`${UI_SCHEME}://app/`.length) : '';
  if (request.method !== 'GET' || !Object.hasOwn(UI_FILES, name)) return new Response('not found', { status: 404 });
  return new Response(fs.readFileSync(path.join(UI_DIR, name)), {
    headers: { 'content-type': UI_FILES[name], 'content-security-policy': UI_CSP, 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' },
  });
}

/** A file of the app: the system's own save dialog, starting in Downloads. Anything else is the browser's to fetch. */
function onDownload(event, item, contents) {
  const url = item.getURL();
  if (!/^data:/i.test(url) && !policy.sameOrigin(url, appUrl)) {
    event.preventDefault();
    openExternal(url);
    return;
  }
  item.setSaveDialogOptions({ defaultPath: path.join(app.getPath('downloads'), item.getFilename()) });
  item.once('done', (_done, state) => {
    log.info(`a download ended: ${state}`);
    if (state !== 'interrupted' || quitting) return;
    dialog.showMessageBox({ type: 'warning', title: NAME, message: `${item.getFilename()} was not saved`, detail: 'The download stopped before its end. Check the room on the disk, then download it again.' });
  });
  closeIfBlank(contents);
}

function openExternal(url) {
  const safe = policy.externalUrl(url);
  if (!safe) {
    log.warn('did not open a link that is neither a web address nor a mail address');
    return;
  }
  shell.openExternal(safe).catch((err) => {
    const [, to] = safe.match(/^mailto:([^?]+)/) || [];
    log.warn(`the ${to ? 'mail program' : 'browser'} could not be opened: ${err.message}`);
    clipboard.writeText(to || safe);
    dialog.showMessageBox({
      type: 'warning',
      title: NAME,
      message: to ? 'Your mail program could not be opened' : 'Your browser could not be opened',
      detail: to ? `The address ${to} was copied. Write to it from where you read your mail.` : 'The address was copied. Paste it into your browser.',
    });
  });
  if (policy.isSignIn(safe, appUrl)) watchSignIn();
}

/** While the member signs in with the browser: come to the front when it is done, so that they need not look for us. */
async function watchSignIn() {
  signInTurn += 1;
  const turn = signInTurn;
  const until = Date.now() + SIGN_IN_MS;
  while (turn === signInTurn && Date.now() < until && !quitting) {
    await sleep(1000);
    const answer = await ask('api/community/state');
    const state = answer && answer.signin && answer.signin.state;
    if (state === 'done' || state === 'failed') {
      if (turn === signInTurn) toFront();
      return;
    }
    if (state === 'idle') return; // cancelled in the app
  }
}

function toFront() {
  showMain();
  if (MAC) app.focus({ steal: true });
  else if (process.platform === 'win32') {
    main.setAlwaysOnTop(true); // Windows lets no other program take the front, but it does obey this
    main.setAlwaysOnTop(false);
  }
  if (!main.isFocused()) main.flashFrame(true);
  main.once('focus', () => alive(main) && main.flashFrame(false));
}

/** An empty window that turned out to be a link to elsewhere, or a download. */
function closeIfBlank(contents) {
  if (!contents || contents.isDestroyed() || !policy.isBlank(contents.getURL())) return;
  const win = BrowserWindow.fromWebContents(contents);
  if (alive(win) && win !== main) setImmediate(() => alive(win) && win.close());
}

function harden(contents) {
  const isUi = () => uiOf(contents) !== null;

  function decide(event, url, isMainFrame) {
    const decision = policy.navigationDecision({ url, appUrl, fromUi: isUi(), isMainFrame });
    if (decision === 'allow') {
      const win = isMainFrame ? BrowserWindow.fromWebContents(contents) : null;
      if (alive(win) && win !== main && !win.isVisible()) win.show(); // a blank window that became a page of the app
      return;
    }
    event.preventDefault();
    if (decision === 'external') openExternal(url);
    else log.warn('stopped a frame from another site');
    if (isMainFrame) closeIfBlank(contents);
  }

  contents.on('did-fail-load', (_event, code, _description, _url, isMainFrame) => isMainFrame && code !== -3 && lost.add(contents));
  contents.on('did-navigate', () => lost.delete(contents));
  contents.on('will-attach-webview', (event) => event.preventDefault());
  contents.on('will-navigate', (event) => decide(event, event.url, true));
  contents.on('will-frame-navigate', (event) => !event.isMainFrame && decide(event, event.url, false));
  contents.on('will-redirect', (event) => decide(event, event.url, event.isMainFrame));
  contents.setWindowOpenHandler(({ url }) => {
    const decision = policy.openDecision({ url, appUrl, fromUi: isUi() });
    if (decision !== 'external') {
      return { action: 'allow', overrideBrowserWindowOptions: windowOptions({ width: 1100, height: 800, show: decision === 'window' }) };
    }
    openExternal(url);
    return { action: 'deny' };
  });
  contents.on('did-create-window', (win) => {
    if (win.isVisible()) return;
    setTimeout(() => alive(win) && !win.isVisible() && policy.isBlank(win.webContents.getURL()) && win.destroy(), BLANK_WINDOW_MS).unref();
  });
  contents.on('will-prevent-unload', (event) => {
    // a page asks to stay; Electron would keep it without a word
    const win = BrowserWindow.fromWebContents(contents);
    const choice = dialog.showMessageBoxSync(win || main, { type: 'question', title: NAME, message: 'Leave this page?', detail: 'What you typed on it is lost.', buttons: ['Stay', 'Leave'], defaultId: 0, cancelId: 0, noLink: true });
    if (choice === 1) event.preventDefault();
  });
  contents.on('context-menu', (_event, params) => {
    const template = menus.context(params, { openLink: openExternal, copy: (text) => clipboard.writeText(text) });
    if (template.length) Menu.buildFromTemplate(template).popup({ window: BrowserWindow.fromWebContents(contents) || main });
  });
}

// ---- menus and the tray --------------------------------------------------------------------------------------------

const ACTIONS = {
  open: () => showMain(),
  quit: () => app.quit(),
  logs: openLogs,
  about,
  releases: () => openExternal(menus.releasesPage(pkg)),
  update,
  tellUpdates: (on) => {
    store.set('tellUpdates', on);
    if (!on) news = { newest: null, withdrawn: false, file: null, out: [] };
    updates.start(on ? 0 : undefined);
    buildMenus();
  },
  newWindow: () => {
    if (backend.url && mainPage.ok) new BrowserWindow(windowOptions({ width: 1100, height: 800 })).loadURL(backend.url).catch(() => {});
    else showMain();
  },
  history: (win, step) => {
    const history = alive(win) && win.webContents.navigationHistory;
    if (history && history.canGoToOffset(step)) history.goToOffset(step);
  },
  keepAwake: (on) => {
    store.set('keepAwake', on);
    setWorking(working);
  },
  launchAtLogin: (on) => {
    if (applyAutostart(on)) store.set('launchAtLogin', on);
    buildMenus();
  },
};

function applyAutostart(on) {
  try {
    if (app.isPackaged || process.platform === 'linux') setAutostart(on, { app, launcher: pkg.name });
    return true;
  } catch (err) {
    log.warn(`start at login could not be changed: ${err.message}`);
    dialog.showMessageBox({ type: 'warning', title: NAME, message: 'Start at login could not be changed', detail: `The system refused it (${err.message}). You can add the app to your system's start-up programs yourself.` });
    return false;
  }
}

function openLogs() {
  shell.openPath(LOGS).then((problem) => problem && log.warn(`the log folder could not be opened: ${problem}`));
}

function about() {
  dialog.showMessageBox({
    type: 'info',
    title: NAME,
    message: `${NAME}, community edition`,
    detail: `Version ${app.getVersion()}\nApp ${backend.state.version || 'not running'}\nElectron ${process.versions.electron}\n\nThe app and its robots run on this computer. Logs are in ${LOGS}`,
  });
}

async function ensureTray() {
  if (tray) return true;
  if (!(await hasTray())) return false;
  if (tray) return true; // asked twice at once
  try {
    tray = new Tray(nativeImage.createFromPath(path.join(ASSETS, process.platform === 'win32' ? 'tray.ico' : 'tray.png')));
  } catch (err) {
    log.warn(`no tray icon: ${err.message}`);
    return false;
  }
  tray.on('click', () => showMain());
  trayShows = '';
  buildMenus();
  return true;
}

/** Both menus, made again when something in them changed. */
function buildMenus() {
  const v = {
    status: words.status(stateNow(), working),
    keepAwake: store.get('keepAwake'),
    launchAtLogin: store.get('launchAtLogin'),
    releasesPage: menus.releasesPage(pkg),
    tellUpdates: store.get('tellUpdates'),
    newest: news.newest,
    withdrawn: news.withdrawn,
    updating: updater.state.name !== 'idle',
    updateEntry: words.updateEntry({ newest: news.newest, withdrawn: news.withdrawn, can: news.newest ? updater.can(news.file) : Boolean(placeHere()), state: updater.state }),
  };
  const key = JSON.stringify([v, Boolean(tray)]);
  if (key === trayShows) return;
  trayShows = key;
  Menu.setApplicationMenu(Menu.buildFromTemplate(menus.application(v, ACTIONS, { mac: MAC })));
  if (!tray) return;
  tray.setToolTip(`${NAME}: ${v.status}`);
  tray.setContextMenu(Menu.buildFromTemplate(menus.tray(v, ACTIONS)));
}

// ---- the end ---------------------------------------------------------------------------------------------------------

/** Windows shuts down or logs out, and ends this program when this returns: the backend gets a moment for its robots. */
function sessionEnds() {
  if (finished || !backend) return;
  log.info('the session ends');
  for (const win of BrowserWindow.getAllWindows()) win.webContents.stop(); // it waits five seconds for an open page
  backend.stopInPlace(LAST_MOMENT_MS);
  app.quit(); // for the case that it does not end after all
}

/** Stop the backend and everything it started, saying so, then end. */
async function quit() {
  if (quitting) return;
  quitting = true;
  log.info('quitting');
  if (['downloading', 'checking'].includes(updater?.state.name)) updater.cancel();
  for (const win of BrowserWindow.getAllWindows()) if (win !== main) win.destroy();
  // from the tray there is no window: one appears only when the stop takes longer than a moment
  const late = setTimeout(() => !(alive(main) && main.isVisible()) && showMain({ quietly: true }), 1500);
  await backend.stop();
  clearTimeout(late);
  awake.apply(false);
  finished = true;
  log.info('everything is stopped');
  // Not at once: when nothing had to be waited for, this still runs inside the first quit, which then calls it all off
  setImmediate(() => app.quit());
}
