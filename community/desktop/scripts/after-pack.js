'use strict';
// electron-builder calls this when the app's folder is complete, before it is signed and made into packages.
//
// Linux: note what is inside (an AppImage copies the runtime once per version, and a running app sees that a .deb took its
// place: src/runtime.js), burn in the fuses, then put
// the launcher in front of Electron. The builder's own fuse step comes after this one and would find a script where it
// looks for Electron, so it is done here and switched off there. generateFuseConfig is not a public call: when an update
// of the builder breaks it, scripts/check-fuses.js fails the build.

const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const launcher = require('./linux-launcher');
const { STAMP } = require('../src/runtime');

/** {id, files, bytes} of a folder: the id changes with any name, mode, link or byte in it. */
function describe(dir) {
  const hash = crypto.createHash('sha256');
  const found = { files: 0, bytes: 0 };
  const walk = (sub) => {
    const entries = fs.readdirSync(path.join(dir, sub), { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : 1));
    for (const entry of entries) {
      const rel = sub ? `${sub}/${entry.name}` : entry.name;
      const full = path.join(dir, rel);
      found.files += 1; // folders too: this counts the steps of a copy
      if (entry.isDirectory()) {
        hash.update(`d ${rel}\n`);
        walk(rel);
      } else if (entry.isSymbolicLink()) {
        hash.update(`l ${rel} ${fs.readlinkSync(full)}\n`);
      } else {
        const { mode, size } = fs.statSync(full);
        found.bytes += size;
        hash.update(`f ${rel} ${mode & 0o777} ${crypto.createHash('sha256').update(fs.readFileSync(full)).digest('hex')}\n`);
      }
    }
  };
  walk('');
  return { id: hash.digest('hex'), ...found };
}

module.exports = async function afterPack(context) {
  if (context.electronPlatformName !== 'linux') return;
  const { packager } = context;
  const { config } = packager;
  const resources = path.join(context.appOutDir, 'resources');
  const stamp = describe(path.join(resources, 'runtime'));
  fs.writeFileSync(path.join(resources, STAMP), JSON.stringify({ ...stamp, app: packager.appInfo.version }));

  if (config.electronFuses) {
    await packager.addElectronFuses(context, await packager.generateFuseConfig(config.electronFuses));
    config.electronFuses = null;
  }
  launcher.install(context.appOutDir, packager.executableName);
  console.log(`  • runtime ${stamp.id.slice(0, 12)}: ${stamp.files} files, ${(stamp.bytes / 1e6).toFixed(0)} MB; launcher installed`);
};

module.exports.describe = describe;
