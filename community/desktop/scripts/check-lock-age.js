#!/usr/bin/env node
'use strict';
// Every package npm ci installs (package-lock.json, transitive ones included) must have been
// published at least MIN_AGE_DAYS before today — or before --at=<date> — so freshly
// published (possibly hijacked) code never reaches a build. Exits 1 and lists the offenders.
//
//   node scripts/check-lock-age.js                  (npm run check:deps; CI runs it)
//   node scripts/check-lock-age.js --at=2026-11-03  (as of a date)
//
// To fix a finding: regenerate the lockfile as of the cut-off,
//   npm install --package-lock-only --before=<cut-off date>
// (or pin the package in package.json "overrides"), then npm ci and the tests.

const path = require('node:path');

const MIN_AGE_DAYS = 14;
const REGISTRY = 'https://registry.npmjs.org';
const CONCURRENCY = 12;

function argValue(name) {
  const arg = process.argv.find((a) => a.startsWith(`--${name}=`));
  return arg ? arg.slice(name.length + 3) : null;
}

/** [{name, version}] of every installed package in a lockfile (v2/v3 `packages`). */
function lockedPackages(lock) {
  const seen = new Map();
  for (const [where, entry] of Object.entries((lock && lock.packages) || {})) {
    if (!where || !entry || entry.link || !entry.version) continue; // the root, workspace links
    const name = entry.name || where.slice(where.lastIndexOf('node_modules/') + 'node_modules/'.length);
    seen.set(`${name}@${entry.version}`, { name, version: entry.version });
  }
  return [...seen.values()];
}

async function publishedAt(name, version) {
  const url = `${REGISTRY}/${name.replace('/', '%2f')}`;
  for (let attempt = 1; ; attempt += 1) {
    try {
      const res = await fetch(url, { headers: { accept: 'application/json' } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const doc = await res.json();
      const time = doc.time && doc.time[version];
      if (!time) throw new Error(`no publish time for ${version}`);
      return Date.parse(time);
    } catch (err) {
      if (attempt >= 3) throw new Error(`${name}@${version}: ${err.message}`);
      await new Promise((resolve) => setTimeout(resolve, 500 * attempt));
    }
  }
}

async function main() {
  const lockFile = path.resolve(argValue('lock') || path.join(__dirname, '..', 'package-lock.json'));
  const at = argValue('at') ? Date.parse(argValue('at')) : Date.now();
  if (!Number.isFinite(at)) throw new Error('--at takes a date, e.g. --at=2026-11-03');
  const cutoff = at - MIN_AGE_DAYS * 24 * 3600 * 1000;
  const packages = lockedPackages(require(lockFile));
  const young = [];
  const failures = [];
  let next = 0;
  async function worker() {
    while (next < packages.length) {
      const { name, version } = packages[next++];
      try {
        const t = await publishedAt(name, version);
        if (t > cutoff) young.push(`${name}@${version} published ${new Date(t).toISOString()}`);
      } catch (err) {
        failures.push(err.message);
      }
    }
  }
  await Promise.all(Array.from({ length: CONCURRENCY }, worker));
  const cut = new Date(cutoff).toISOString().slice(0, 10);
  process.stdout.write(`check-lock-age: ${packages.length} packages, cut-off ${cut} (${MIN_AGE_DAYS} days)\n`);
  for (const line of young.sort()) process.stdout.write(`TOO NEW  ${line}\n`);
  for (const line of failures.sort()) process.stdout.write(`UNKNOWN  ${line}\n`);
  if (young.length || failures.length) {
    process.stderr.write(
      `check-lock-age: ${young.length} too new, ${failures.length} unknown. Regenerate with ` +
        `npm install --package-lock-only --before=${cut}\n`,
    );
    process.exit(1);
  }
  process.stdout.write('check-lock-age: every package is old enough\n');
}

if (require.main === module) {
  main().catch((err) => {
    process.stderr.write(`check-lock-age: ${err && err.message}\n`);
    process.exit(1);
  });
}

module.exports = { lockedPackages, MIN_AGE_DAYS };
