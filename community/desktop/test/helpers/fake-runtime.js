'use strict';
// A small runtime folder in the shape of community/runtime's, whose Python runs the fake backend. For tests and for
// trying the packages without the real runtime of a gigabyte:
//   node test/helpers/fake-runtime.js <folder> [platform]

const fs = require('node:fs');
const path = require('node:path');

function makeRuntime(dir, { platform = 'linux-x64', version = '0.0.1-fake' } = {}) {
  fs.mkdirSync(path.join(dir, 'python', 'bin'), { recursive: true });
  fs.mkdirSync(path.join(dir, 'python', 'lib', '__pycache__'), { recursive: true });
  fs.copyFileSync(path.join(__dirname, 'fake_backend.py'), path.join(dir, 'python', 'lib', 'fake_backend.py'));
  fs.writeFileSync(path.join(dir, 'python', 'lib', '__pycache__', 'kept.cpython-314.pyc'), 'compiled files must be packed too');
  fs.writeFileSync(path.join(dir, 'python', 'lib', 'kept.a'), 'and so must libraries the builder leaves out by default');
  const python = path.join(dir, 'python', 'bin', 'python3.14');
  fs.writeFileSync(python, '#!/bin/sh\nhere=$(dirname "$(readlink -f "$0")")\nexec /usr/bin/python3 "$here/../lib/fake_backend.py" "$0" "$@"\n', { mode: 0o755 });
  if (process.platform === 'win32') fs.copyFileSync(python, path.join(dir, 'python', 'bin', 'python3')); // links ask for rights there
  else fs.symlinkSync('python3.14', path.join(dir, 'python', 'bin', 'python3'));
  const old = new Date('2026-01-02T03:04:05Z');
  fs.utimesSync(path.join(dir, 'python', 'lib', 'fake_backend.py'), old, old);
  fs.writeFileSync(path.join(dir, 'runtime.json'), JSON.stringify({ v: 1, platform, version, python: 'python/bin/python3' }));
  return dir;
}

if (require.main === module) process.stdout.write(`${makeRuntime(path.resolve(process.argv[2]), { platform: process.argv[3] })}\n`);

module.exports = { makeRuntime };
