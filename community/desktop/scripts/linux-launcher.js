'use strict';
// The program Linux starts: a short script in front of Electron.
//
// Chromium keeps its pages in a sandbox made of a user namespace, or, where it may not make one, with its setuid helper
// chrome-sandbox. Ubuntu 24.04 and later let only programs that AppArmor names make user namespaces, and the files of
// an AppImage can never be setuid. There Electron would stop before its first line ("The SUID sandbox helper binary was
// found, but is not configured correctly"). So the executable's name belongs to this script, Electron lies beside it as
// <name>-bin, and the script adds --no-sandbox only where the system offers neither. The .deb brings an AppArmor
// profile for both (packaging/apparmor-profile.tpl), so an installed app always has its sandbox.
//
// It uses exec: the app keeps the process id its starter knows.

const fs = require('node:fs');
const path = require('node:path');

const MARK = '# HyperC Business Builder launcher';

function script(electron) {
  return `#!/bin/sh
${MARK}: see scripts/linux-launcher.js in the desktop app's source.
here=$(dirname "$(readlink -f "$0")")

sandbox_works() {
  # The setuid helper, when root has made it so. Never inside an AppImage: its files are mounted nosuid.
  if [ -z "$APPIMAGE" ] && [ -u "$here/chrome-sandbox" ] &&
     [ "$(stat -c %u "$here/chrome-sandbox" 2>/dev/null)" = 0 ]; then
    return 0
  fi
  # A user namespace with this user's id in it, which is what Chromium tries first.
  unshare --user --map-root-user true >/dev/null 2>&1
}

if sandbox_works; then
  exec "$here/${electron}" "$@"
fi
exec "$here/${electron}" --no-sandbox "$@"
`;
}

function electronName(executable) {
  return `${executable}-bin`;
}

/** Put the script in front of the packed Electron in `dir`. Running it twice changes nothing. */
function install(dir, executable) {
  const file = path.join(dir, executable);
  const electron = path.join(dir, electronName(executable));
  const head = fs.readFileSync(file).subarray(0, 128).toString('latin1');
  if (head.startsWith('\x7fELF')) fs.renameSync(file, electron);
  else if (!head.includes(MARK) || !fs.existsSync(electron)) throw new Error(`${file} is neither Electron nor its launcher`);
  fs.writeFileSync(file, script(electronName(executable)), { mode: 0o755 });
  fs.chmodSync(file, 0o755);
}

module.exports = { install, script, electronName };
