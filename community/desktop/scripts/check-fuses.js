#!/usr/bin/env node
'use strict';
// Reads the fuses back from a packed app (electron-builder.config.js, electronFuses) and fails when one is not as it
// must be. The build's own step depends on a call that is not public (scripts/after-pack.js), so this always runs after.
//   node scripts/check-fuses.js                         every packed app of this system in dist/
//   node scripts/check-fuses.js <program or .app> ...

const fs = require('node:fs');
const path = require('node:path');

const EXPECTED = {
  RunAsNode: false,
  EnableNodeOptionsEnvironmentVariable: false,
  EnableNodeCliInspectArguments: false,
  EnableCookieEncryption: true,
  OnlyLoadAppFromAsar: true,
  EnableEmbeddedAsarIntegrityValidation: true,
  GrantFileProtocolExtraPrivileges: false,
};
const STATES = { 0x30: false, 0x31: true };
const BUILDS = [
  'linux-unpacked/hyperc-business-builder-bin', // Electron itself, behind the launcher
  'win-unpacked/HyperC Business Builder.exe',
  'mac-arm64/HyperC Business Builder.app',
];

async function check(file) {
  const { getCurrentFuseWire, FuseV1Options } = require('@electron/fuses');
  const wire = await getCurrentFuseWire(file);
  console.log(file);
  let wrong = 0;
  for (const [name, expected] of Object.entries(EXPECTED)) {
    const actual = STATES[wire[FuseV1Options[name]]];
    if (actual !== expected) wrong += 1;
    console.log(`  ${actual === expected ? 'ok  ' : 'BAD '} ${name}: ${actual === undefined ? 'not set' : actual ? 'on' : 'off'}`);
  }
  return wrong;
}

async function main() {
  const named = process.argv.slice(2).map((p) => path.resolve(p));
  const files = named.length ? named : BUILDS.map((b) => path.join(__dirname, '..', 'dist', b)).filter((p) => fs.existsSync(p));
  if (!files.length) throw new Error('no packed app in dist/: build one first');
  let wrong = 0;
  for (const file of files) wrong += await check(file);
  if (wrong) throw new Error(`${wrong} fuse(s) are wrong`);
}

if (require.main === module) {
  main().catch((err) => {
    console.error(`check-fuses: ${err.message}`);
    process.exit(1);
  });
}

module.exports = { EXPECTED };
