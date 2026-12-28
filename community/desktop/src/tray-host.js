'use strict';
// Whether this desktop shows tray icons. Windows and macOS always do. On Linux a tray icon can be made anywhere and
// still be shown nowhere (GNOME without its extension), and a member who closed the window could then never reach the
// app again. So the session bus is asked whether somebody shows them.

const { execFile } = require('node:child_process');

const WATCHER = 'org.kde.StatusNotifierWatcher';
const QUESTIONS = [
  ['gdbus', ['call', '--session', '--timeout', '3', '--dest', WATCHER, '--object-path', '/StatusNotifierWatcher', '--method', 'org.freedesktop.DBus.Properties.Get', WATCHER, 'IsStatusNotifierHostRegistered']],
  ['busctl', ['--user', '--timeout=3', 'get-property', WATCHER, '/StatusNotifierWatcher', WATCHER, 'IsStatusNotifierHostRegistered']],
  ['dbus-send', ['--session', '--print-reply', '--reply-timeout=3000', `--dest=${WATCHER}`, '/StatusNotifierWatcher', 'org.freedesktop.DBus.Properties.Get', `string:${WATCHER}`, 'string:IsStatusNotifierHostRegistered']],
];

function ask(program, args, env) {
  return new Promise((resolve) => {
    execFile(program, args, { timeout: 5000, env }, (err, stdout) => resolve({ missing: Boolean(err) && err.code === 'ENOENT', yes: !err && /\btrue\b/.test(stdout) }));
  });
}

async function hasTray({ platform = process.platform, env = process.env } = {}) {
  if (platform !== 'linux') return true;
  for (const [program, args] of QUESTIONS) {
    const answer = await ask(program, args, env);
    if (!answer.missing) return answer.yes;
  }
  return false;
}

module.exports = { hasTray };
