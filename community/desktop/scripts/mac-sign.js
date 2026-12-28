'use strict';
// Signing on macOS, in place of electron-builder's own call (electron-builder.config.js, mac.sign).
//
// Without a Developer ID the app is signed "ad hoc": Apple silicon runs nothing unsigned. macOS then remembers the app
// by the hash of that one build, so every update would lose the member's permissions and fail an updater's check. An
// explicit requirement, "whoever has this identifier", keeps them. It is given to the app alone: its helpers have
// identifiers of their own and would fail it.
//
// The runtime (Python, Codex and its libraries) lies in Resources, where files are sealed by their hash. Ad hoc it is
// left as it came: Codex has its maker's signature, and Python's parts have their own. With a Developer ID, Apple's
// notary wants every program inside signed by one, so those are signed too, except what already carries one. What each
// may do then (compile code while it runs) is in the runtime's own list, sign.json.

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const MAGIC = new Set([0xfeedface, 0xfeedfacf, 0xcefaedfe, 0xcffaedfe, 0xcafebabe]);

/** A program or library for macOS, by its first bytes. (Java classes share one of them, and have a version there.) */
function isMachO(file) {
  let fd;
  try {
    fd = fs.openSync(file, 'r');
    const head = Buffer.alloc(8);
    if (fs.readSync(fd, head, 0, 8, 0) < 8) return false;
    const magic = head.readUInt32BE(0);
    return MAGIC.has(magic) && (magic !== 0xcafebabe || head.readUInt32BE(4) < 32);
  } catch {
    return false;
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
  }
}

function hasDeveloperId(file) {
  try {
    execFileSync('codesign', ['--verify', '-R=anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13]', file], { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
}

/** The runtime's list of its programs: {path: {entitlements, why}}. `why` says that a maker's signature will not do. */
function listed(runtime) {
  try {
    const name = JSON.parse(fs.readFileSync(path.join(runtime, 'runtime.json'), 'utf8')).sign;
    const { files } = JSON.parse(fs.readFileSync(path.join(runtime, name), 'utf8'));
    return new Map(files.map((f) => [path.join(runtime, f.path), f]));
  } catch {
    return new Map();
  }
}

/** The options for @electron/osx-sign: electron-builder's, with our rules for the app and the runtime. */
function optionsFor(configuration, { adHoc, appId, signedAlready = hasDeveloperId }) {
  const runtime = path.join(configuration.app, 'Contents', 'Resources', 'runtime');
  const list = listed(runtime);
  const asItCame = (file) => adHoc || !isMachO(file) || (!(list.get(file) || {}).why && signedAlready(file));
  const before = configuration.optionsForFile;
  return {
    ...configuration,
    ...(adHoc ? { identity: '-', identityValidation: false } : {}),
    ignore: [
      ...[configuration.ignore].flat().filter(Boolean),
      (file) => file.startsWith(runtime + path.sep) && asItCame(file),
    ],
    optionsForFile: (file) => ({
      ...(before ? before(file) : {}),
      ...(adHoc ? { hardenedRuntime: false, timestamp: 'none' } : {}),
      ...(list.has(file) ? { entitlements: list.get(file).entitlements } : {}),
      ...(adHoc && file === configuration.app ? { requirements: `=designated => identifier "${appId}"` } : {}),
    }),
  };
}

module.exports = async function sign(configuration, packager) {
  const { signAsync } = require('@electron/osx-sign');
  const adHoc = !configuration.identity || configuration.identity === '-';
  await signAsync(optionsFor(configuration, { adHoc, appId: packager.appInfo.id }));
};

module.exports.optionsFor = optionsFor;
module.exports.isMachO = isMachO;
