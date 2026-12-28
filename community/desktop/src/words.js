'use strict';
// What the desktop's own page says in each state of the backend. Every page says what happened and what to do.

const { MOST_CRASHES } = require('./backend');

const FAILED_TITLES = {
  already_running: 'Business Builder is already running',
  port: 'Business Builder could not open its address',
  home: 'Business Builder cannot use its folder',
  space: 'Not enough room on this disk',
  runtime: 'A part of the app is missing',
  noexec: 'The app may not run from its folder',
};

const FAILED_TEXTS = {
  already_running:
    'Another copy on this computer already uses your businesses. Two copies would run every robot twice. Close the other one, then press Try again.',
};

const REPAIR_CODES = new Set(['internal', 'runtime', 'seam']); // what a damaged file of the app itself can look like
const REPAIR_TEXT = ' If it goes on, press Repair: the app copies its own parts again. Your businesses stay as they are.';

const RETRY = { id: 'retry', label: 'Try again', primary: true };
const REPAIR = { id: 'repair', label: 'Repair' };
const LOGS = { id: 'logs', label: 'Open the log folder' };
const QUIT = { id: 'quit', label: 'Quit' };

/**
 * {title, text, actions:[{id,label,primary}], busy, progress|null, log:[line]} for the page.
 * `busy` shows that something is going on; `log` holds the backend's last lines where they may say what went wrong.
 */
function page(state, now = Date.now()) {
  const waited = now - (state.since || now);
  const base = { title: '', text: '', actions: [], busy: false, progress: null, log: [] };
  switch (state.name) {
    case 'settling':
      return { ...base, busy: true, title: 'Finishing the last session', text: 'The app was closed suddenly last time, and its robots are still stopping. This takes up to 30 seconds.' };
    case 'unpacking':
      return {
        ...base,
        busy: true,
        progress: state.progress || 0,
        title: 'Getting ready',
        text: 'The app copies the parts it runs on to your user folder. It does this once for each version.',
      };
    case 'waiting': {
      const left = Math.max(0, Math.ceil((state.restartAt - now) / 1000));
      return {
        ...base,
        busy: true,
        title: 'Business Builder stopped and starts again',
        text: `${state.message} ${left ? `It starts again in ${left} s` : 'It starts again now'} (try ${state.crashes} of ${MOST_CRASHES - 1}).`,
        actions: [{ id: 'retry', label: 'Start now', primary: true }, LOGS],
        log: state.tail || [],
      };
    }
    case 'gaveup':
      return {
        ...base,
        title: 'Business Builder keeps stopping',
        text: `It stopped ${state.crashes} times in a row, so it no longer starts by itself. ${state.message} The last lines of its log may say why. Your businesses stay in their folder.${state.copied ? REPAIR_TEXT : ''}`,
        actions: [{ ...RETRY, label: 'Start again' }, ...(state.copied ? [REPAIR] : []), LOGS, QUIT],
        log: state.tail || [],
      };
    case 'failed': {
      const repair = state.copied && REPAIR_CODES.has(state.code);
      return {
        ...base,
        title: FAILED_TITLES[state.code] || 'Business Builder could not start',
        text: (FAILED_TEXTS[state.code] || state.message || 'It did not say why. The log may.') + (state.code === 'noexec' ? noexecText(state) : '') + (repair ? REPAIR_TEXT : ''),
        actions: state.code === 'already_running' ? [RETRY, QUIT] : [RETRY, ...(repair ? [REPAIR] : []), LOGS, QUIT],
        log: ['already_running', 'space'].includes(state.code) ? [] : state.tail || [],
      };
    }
    case 'silent':
      return {
        ...base,
        title: 'Business Builder does not answer',
        text: 'It runs, but it has not answered for more than a minute. If the computer is very busy, it may come back by itself. If not, start it again: robots that are at work stop and then go on.',
        actions: [{ id: 'restart', label: 'Start it again', primary: true }, LOGS],
      };
    case 'restarting':
      return { ...base, busy: true, title: 'Starting Business Builder again', text: 'It stops first, so that no robot runs twice. This takes up to 30 seconds.' };
    case 'page':
      return { ...base, title: 'The window could not show the app', text: `The app runs, but its page did not load (${state.message}).`, actions: [RETRY, LOGS] };
    case 'stopping':
      return {
        ...base,
        busy: true,
        title: 'Stopping robots',
        text: 'The app stops its robots and then closes, so that nothing keeps running. This takes up to 25 seconds.',
        actions: waited > 4000 ? [{ id: 'quit-now', label: 'Quit now' }] : [],
      };
    default:
      return {
        ...base,
        busy: true,
        title: 'Starting Business Builder',
        text:
          waited < 8000
            ? 'It starts on this computer and opens here in a moment.'
            : waited < 45000
              ? 'The first start takes up to a minute, because the app prepares its files.'
              : 'It is still starting. A virus scanner that checks every new file can slow the first start. Please leave this window open.',
      };
  }
}

/** Installing the app again would not help here, so say what does. */
function noexecText(state) {
  return state.copied
    ? ' The disk may be mounted "noexec". Install the .deb package, which keeps the app outside your user folder, or ask whoever looks after this computer.'
    : ' Ask whoever looks after this computer to allow it.';
}

/** One short line for the tray. */
function status(state, working) {
  switch (state.name) {
    case 'running':
      return working ? 'Robots are working' : 'Running, no robot is working';
    case 'waiting':
      return 'It stopped and starts again';
    case 'gaveup':
    case 'failed':
      return 'Not running: open it to see why';
    case 'silent':
      return 'Not answering: open it to see more';
    case 'stopping':
    case 'stopped':
      return 'Stopping robots';
    default:
      return 'Starting';
  }
}

/** Said once, the first time the window is closed while robots go on. */
function trayHint(platform) {
  const where = platform === 'darwin' ? 'its icon in the Dock' : 'the HyperC icon in the system tray';
  return {
    message: 'Business Builder keeps running',
    detail: `You closed the window, but your robots go on working and may spend from your balance. Use ${where} to open the window again or to quit.`,
    buttons: ['Keep running', 'Quit'],
  };
}

/** The window is closed while robots work, on a desktop without tray icons: nothing could bring the app back. */
function closeStops() {
  return {
    message: 'Closing stops your robots',
    detail: 'They work only while Business Builder is open. Minimize it to let them go on.',
    buttons: ['Minimize', 'Quit and stop robots'],
  };
}

/** The package was replaced by a newer one while the app runs. */
function newVersion() {
  return {
    message: 'A new version is installed',
    detail: 'Restart Business Builder to use it. Robots that are at work stop and then go on. Until then the old version keeps running.',
    buttons: ['Restart now', 'Later'],
  };
}

/** A newer version can be downloaded, or the one that runs was taken back. */
function update({ newest, withdrawn }, ours) {
  const page = { buttons: ['Open the download page', 'Later'] };
  if (withdrawn) {
    return {
      message: `Version ${ours} was withdrawn`,
      detail: `A serious problem was found in it. ${newest ? `Please install version ${newest} over it.` : 'The download page says what to do.'} Your businesses stay.`,
      ...page,
    };
  }
  return { message: `Version ${newest} is out`, detail: `You have ${ours}. Install the new version over this one. Your businesses stay.`, ...page };
}

/** Another version was opened: two cannot run at once, and it is this one that goes on. */
function otherVersion(theirs, ours) {
  return {
    message: `Version ${ours} is still running`,
    detail: `You opened version ${theirs}. To use it, quit this one, then open the other one again. Your robots stop until then.`,
    buttons: ['Quit and stop robots', 'Keep this version'],
  };
}

/** macOS: started from the disk image, or from where the system puts a downloaded app for one run. */
function moveApp() {
  return {
    message: 'Move Business Builder to Applications?',
    detail: 'It was started from a place that does not last, and your robots need the app to stay where it is.',
    buttons: ['Move to Applications', 'Not now'],
  };
}

module.exports = { page, status, trayHint, closeStops, newVersion, update, otherVersion, moveApp };
