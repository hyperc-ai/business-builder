'use strict';
// "Start at login" on the three systems. Windows and macOS have a call for it; Linux reads ~/.config/autostart.
// And how Linux starts the app again after its end.

const childProcess = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { dropMount } = require('./runtime');

const HIDDEN = '--hidden'; // started by the computer, not by the member: no window, only the tray
const LINUX_FILE = 'hyperc-business-builder.desktop';

/** An argument inside a desktop entry's Exec line. */
function quote(arg) {
  return `"${String(arg).replace(/(["`$\\])/g, '\\$1').replace(/%/g, '%%')}"`;
}

function linuxEntry(command) {
  return [
    '[Desktop Entry]',
    'Type=Application',
    'Name=HyperC Business Builder',
    'Comment=Keeps your robots running after you log in',
    `Exec=${[...command, HIDDEN].map(quote).join(' ')}`,
    'Icon=hyperc-business-builder',
    'Terminal=false',
    'X-GNOME-Autostart-enabled=true',
    '',
  ].join('\n');
}

function linuxFile(env = process.env) {
  return path.join(env.XDG_CONFIG_HOME || path.join(os.homedir(), '.config'), 'autostart', LINUX_FILE);
}

/**
 * What starts this app again. An AppImage is the file the member keeps, not its mounted copy; an installed Linux app is
 * the launcher beside the program, which checks Chromium's sandbox first (scripts/linux-launcher.js).
 */
function linuxCommand({ env = process.env, execPath = process.execPath, packaged, launcher, appPath }) {
  if (!packaged) return [execPath, appPath];
  if (env.APPIMAGE && env.APPDIR && execPath.startsWith(`${env.APPDIR}/`)) return [env.APPIMAGE];
  const beside = path.join(path.dirname(execPath), launcher);
  return [fs.existsSync(beside) ? beside : execPath];
}

/**
 * Start `command` when the process `pid` has ended. Electron's own way, app.relaunch, waits in a second copy of the
 * running program, and that lies in an AppImage's mounted folder, which goes with the app. So the system's shell waits.
 */
function startAfter(command, { pid = process.pid, env = process.env } = {}) {
  const clean = { ...env };
  dropMount(clean, env.APPDIR);
  for (const key of ['APPIMAGE', 'APPDIR', 'ARGV0', 'OWD']) delete clean[key];
  // An AppImage stays mounted as long as anybody holds a certain open file of the old app: the shell lets go of them all.
  const wait = 'exec 3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&-; pid=$1; shift; while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done; exec "$@"';
  childProcess.spawn('/bin/sh', ['-c', wait, 'sh', String(pid), ...command], { env: clean, cwd: os.homedir(), detached: true, stdio: 'ignore' }).on('error', () => {}).unref();
}

/** Turn it on or off. Throws when the system refuses. */
function setAutostart(on, { app, platform = process.platform, env = process.env, launcher = '' }) {
  if (platform === 'linux') {
    const file = linuxFile(env);
    if (!on) {
      fs.rmSync(file, { force: true });
      return;
    }
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, linuxEntry(linuxCommand({ env, packaged: app.isPackaged, launcher, appPath: app.getAppPath() })));
    return;
  }
  app.setLoginItemSettings({ openAtLogin: on, args: platform === 'win32' ? [HIDDEN] : [] });
}

module.exports = { setAutostart, linuxCommand, linuxEntry, linuxFile, startAfter, HIDDEN };
