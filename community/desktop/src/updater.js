'use strict';
// Puts a newer version in the place of this one. Only when the member says so, and twice: to download it, and to restart.
//
// The file comes from the release on GitHub and is installed only when its SHA-256 is the one in that release's
// SHA256SUMS. That says the file is the published one. It says nothing about who published it: the installers are not
// signed yet.
//
//   Windows    the installer is started with --updated. It asks this app to quit (packaging/installer.nsh), which stops
//              the robots first, and starts the new version at the end
//   AppImage   the new file takes the old one's place, under the old one's name, so what points at it goes on working
//   .deb       pkexec asks for the password. Root makes a copy that nobody else can change, checks that, and gives it to apt
//   others     (a Mac, whose updater needs a signed app; a package somebody unpacked) the member gets the download page

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { Readable } = require('node:stream');
const { pipeline } = require('node:stream/promises');
const { inAppImage, dataDir } = require('./runtime');
const { newer } = require('./updates');

const DEB = 'hyperc-business-builder'; // the package and its folder below /opt
const FILES = {
  win: (v) => `HyperC-Business-Builder-${v}-win-x64.exe`,
  appimage: (v) => `HyperC-Business-Builder-${v}-linux-x86_64.AppImage`,
  deb: (v) => `HyperC-Business-Builder-${v}-linux-amd64.deb`,
};
const OURS = /^\.?HyperC-Business-Builder-(\d+\.\d+\.\d+)-(?:win-x64\.exe|linux-x86_64\.AppImage|linux-amd64\.deb)(\.part)?$/;
const UNPACKED = 4; // times the file's size, at most: what is in it, beside the old version
const COPY = 1.1; // the file itself, and a little
const MOVED = 'The app was moved, or may not be changed where it is. Please use the download page.';
const SILENT_MS = 60000; // no byte for so long: the download is over

/** A problem with words for the member. `final`: trying again cannot help. */
class UpdateProblem extends Error {
  constructor(message, { final = false } = {}) {
    super(message);
    this.final = final;
  }
}

const exists = (file) => fs.existsSync(file);
function writable(...files) {
  try {
    for (const file of files) fs.accessSync(file, fs.constants.W_OK);
    return true;
  } catch {
    return false;
  }
}

/** How this copy can be replaced: {kind, dir: where the download goes, target, room: [[folder, times the file's size]]}, or
 *  null where only the member can do it. */
function placeOf({ packaged, userData, resourcesPath, platform = process.platform, arch = process.arch, env = process.env, execPath = process.execPath, has = exists, may = writable }) {
  if (!packaged || arch !== 'x64') return null;
  if (platform === 'win32') {
    const dir = path.win32.dirname(execPath);
    const uninstaller = `Uninstall ${path.win32.basename(execPath)}`;
    return has(path.win32.join(dir, uninstaller)) ? { kind: 'win', dir: path.join(userData, 'updates'), target: dir, room: [[userData, COPY], [dir, UNPACKED + 2]] } : null; // (the installer copies itself, and its archive, for a while)
  }
  if (platform !== 'linux') return null;
  if (inAppImage(resourcesPath, env, platform)) {
    let target;
    try {
      target = fs.realpathSync(env.APPIMAGE);
    } catch {
      return null; // moved or deleted since it was started
    }
    return may(target, path.dirname(target)) ? { kind: 'appimage', dir: path.dirname(target), target, room: [[path.dirname(target), COPY], [dataDir(env), UNPACKED]] } : null;
  }
  const installed = execPath.startsWith(`/opt/${DEB}/`) && has(`/var/lib/dpkg/info/${DEB}.list`) && has('/usr/bin/pkexec') && has('/usr/bin/apt-get');
  return installed ? { kind: 'deb', dir: path.join(userData, 'updates'), target: `/opt/${DEB}`, room: [[userData, COPY], ['/var/tmp', COPY], ['/opt', UNPACKED]] } : null;
}

/** What root does. $1 the file, $2 its SHA-256, $3 its size. The member's own programs can change the file up to the last
 *  moment, so what is checked and installed is a copy in a folder that only root can open until it is checked. */
const AS_ROOT = `set -e
umask 077
d=$(mktemp -d /var/tmp/hcb-update.XXXXXXXXXX)
trap 'rm -rf "$d"' EXIT
test -f "$1"
head -c "$3" -- "$1" > "$d/update.deb"
echo "$2  $d/update.deb" | sha256sum --check --status || exit 90
test "$(dpkg-deb --field "$d/update.deb" Package)" = ${DEB} || exit 90
chmod 755 "$d"
chmod 644 "$d/update.deb"
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=120 install -y "$d/update.deb"
`;

async function sha256(file) {
  const hash = crypto.createHash('sha256');
  await pipeline(fs.createReadStream(file), hash);
  return hash.digest('hex');
}

/** The disk of a folder, which need not be there yet: {id, free}. */
function diskOf(dir) {
  let at = path.resolve(dir);
  while (!fs.existsSync(at) && path.dirname(at) !== at) at = path.dirname(at);
  const s = fs.statfsSync(at);
  return { id: fs.statSync(at).dev, free: s.bavail * s.bsize };
}

const gb = (bytes) => `${(bytes / 1e9).toFixed(1)} GB`;

class Updater {
  /**
   * `page`: the releases page on GitHub; `place()`: as placeOf() says; `fetch` as in browsers; `changed()` after every
   * news of `state`; `restart()`: end this app and start what lies in its place now; `log(level, text)`; `output`: the
   * file that takes what apt says.
   */
  constructor({ page, place, fetch, changed, restart, log, output, run = spawn, disk = diskOf, silentMs = SILENT_MS }) {
    Object.assign(this, { page, place, fetch, changed, restart, log, output, run, disk, silentMs });
    this.state = { name: 'idle' };
    this.turn = null; // what can be cancelled
  }

  set(state) {
    this.state = state;
    this.changed(state);
  }

  /** It downloads, checks or installs. */
  get busy() {
    return ['downloading', 'checking', 'installing'].includes(this.state.name);
  }

  /** Whether it can put a version here that comes with this file (updates.js, fileOf). */
  can(file) {
    return Boolean(file && this.place());
  }

  /** Download `file` = {version, name, size, sha256, preview} and check it. Ends in "ready", "failed" or "idle". */
  async download(file) {
    if (this.busy) return;
    const place = this.place();
    if (!place) {
      this.fail({ version: file.version, preview: file.preview, file }, 'download', new UpdateProblem(MOVED, { final: true }));
      return;
    }
    const about = { version: file.version, preview: file.preview, kind: place.kind, file };
    const turn = new AbortController();
    this.turn = turn;
    this.set({ ...about, name: 'downloading', got: 0, total: file.size });
    const full = path.join(place.dir, (place.kind === 'appimage' ? '.' : '') + file.name);
    const part = `${full}.part`;
    try {
      fs.mkdirSync(place.dir, { recursive: true, mode: 0o700 });
      const want = await this.published(file, turn.signal);
      if (!(await this.lies(full, file.size, want))) {
        for (const old of [part, full]) fs.rmSync(old, { force: true });
        this.room(place, file.size);
        await this.get(file, part, turn, (got) => this.set({ ...about, name: 'downloading', got, total: file.size }));
        this.set({ ...about, name: 'checking' });
        if ((await sha256(part)) !== want) throw new UpdateProblem('The file is not the one that was published, so it was deleted. Try again. If it happens again, please tell HyperC.');
        turn.signal.throwIfAborted();
        fs.renameSync(part, full);
      }
      turn.signal.throwIfAborted();
      this.log('info', `version ${file.version} is downloaded and checked`);
      this.set({ ...about, name: 'ready', path: full, sha256: want });
    } catch (err) {
      try {
        fs.rmSync(part, { force: true });
      } catch {
        // tidy() tries again at the next start
      }
      if (this.turn !== turn) return; // cancelled, and maybe started anew
      this.fail(about, 'download', err);
    } finally {
      if (this.turn === turn) this.turn = null;
    }
  }

  /** Stop the download, or put a finished one aside. */
  cancel() {
    if (this.state.name === 'installing') return;
    const { turn } = this;
    this.turn = null;
    if (turn) turn.abort();
    if (this.state.name !== 'idle') this.set({ name: 'idle' });
  }

  fail(about, step, err) {
    this.log('warn', `version ${about.version}, ${step}: ${err.stack || err.message}`);
    const why =
      err instanceof UpdateProblem ? err.message
      : ['ENOSPC', 'EDQUOT'].includes(err.code) ? 'The disk is full. Make room, then try again.'
      : ['EACCES', 'EPERM', 'EROFS', 'EBUSY'].includes(err.code) ? `The system did not let the app write its file (${err.code}). A virus scanner may hold it. Try again, or use the download page.`
      : step === 'download' ? 'GitHub did not send the whole file. Check your connection, then try again.'
      : `The system said: ${err.message}`;
    this.set({ ...about, name: 'failed', step, why, final: Boolean(err.final) });
  }

  /** Before a byte is fetched: a disk that fills up while a version is replaced leaves none that works. */
  room(place, size) {
    const disks = new Map();
    for (const [dir, times] of place.room) {
      const { id, free } = this.disk(dir);
      const need = (disks.get(id) || 0) + times * size;
      disks.set(id, need);
      if (free < need) throw new UpdateProblem(`It needs ${gb(need)} free for a while on the disk of ${dir}, and ${gb(free)} is free. Make room there, then try again.`);
    }
  }

  /** Whether the whole file is there from the last time. */
  async lies(full, size, want) {
    try {
      return fs.lstatSync(full).isFile() && fs.statSync(full).size === size && (await sha256(full)) === want;
    } catch {
      return false;
    }
  }

  url(file, name) {
    return `${this.page.replace(/\/$/, '')}/download/v${file.version}/${name}`;
  }

  async ask(url, signal) {
    const r = await this.fetch(url, { headers: { 'Accept-Language': 'en', 'User-Agent': 'business-builder' }, credentials: 'omit', signal });
    if (!r.ok || !r.body) throw new Error(`answer ${r.status}`);
    return r;
  }

  /** The SHA-256 that the release's own list names, which must be what GitHub counted itself. */
  async published(file, signal) {
    const r = await this.ask(this.url(file, 'SHA256SUMS'), AbortSignal.any([signal, AbortSignal.timeout(this.silentMs)]));
    const text = await r.text();
    const found = text.slice(0, 1e5).split('\n').map((line) => /^([0-9a-f]{64}) [ *](.+)$/.exec(line.trim())).filter((m) => m && m[2] === file.name);
    if (found.length !== 1 || (file.sha256 && file.sha256 !== found[0][1])) {
      throw new UpdateProblem('The checksum that was published with this version does not fit its file, so it was not downloaded. Please tell HyperC.');
    }
    return found[0][1];
  }

  async get(file, part, turn, tell) {
    const quiet = new AbortController();
    let timer = null;
    let got = 0;
    const heard = () => {
      clearTimeout(timer);
      if (got === file.size) return; // all is here, and a slow disk may take its time
      timer = setTimeout(() => quiet.abort(new Error('nothing came for a minute')), this.silentMs);
    };
    const signal = AbortSignal.any([turn.signal, quiet.signal]);
    let told = 0;
    try {
      heard();
      const r = await this.ask(this.url(file, file.name), signal);
      await pipeline(
        Readable.fromWeb(r.body),
        async function* counted(chunks) {
          for await (const chunk of chunks) {
            got += chunk.length;
            heard();
            if (got > file.size) throw new UpdateProblem('The file is longer than the one that was published, so it was deleted.');
            if (Date.now() - told > 500 && !signal.aborted) {
              told = Date.now();
              tell(got);
            }
            yield chunk;
          }
        },
        fs.createWriteStream(part, { flags: 'wx', mode: 0o600, flush: true }),
        { signal },
      );
    } finally {
      clearTimeout(timer);
    }
    if (got !== file.size) throw new Error(`${got} of ${file.size} bytes came`);
  }

  /** Before an install: `ask()` whether it is still the right version. The member can say "Later" while it does. */
  async installAfter(ask) {
    if (this.state.name !== 'ready') return;
    this.set({ ...this.state, name: 'asking' });
    const mine = this.state;
    await ask();
    if (this.state !== mine) return;
    this.later();
    await this.install();
  }

  /** Not now: a checked file waits. */
  later() {
    if (this.state.name === 'asking') this.set({ ...this.state, name: 'ready' });
  }

  /** Put the downloaded version in this one's place. The file is checked again: it may have waited for days. */
  async install() {
    const { name, path: full, sha256: want, ...about } = this.state;
    if (name !== 'ready') return;
    const place = this.place();
    this.set({ ...about, name: 'installing' });
    try {
      if (!place || place.kind !== about.kind) throw new UpdateProblem(MOVED, { final: true });
      if (!(await this.lies(full, about.file.size, want))) throw new UpdateProblem('The downloaded file is gone or was changed. Try again to download it anew.');
      if (place.kind === 'appimage') {
        fs.chmodSync(full, 0o755);
        fs.renameSync(full, place.target);
      } else if (place.kind === 'deb') await this.apt(full, want, about.file.size);
      else {
        await this.installer(full, about);
        return; // it asks this app to quit
      }
      this.log('info', `version ${about.version} is installed`);
      fs.rmSync(full, { force: true });
      this.restart();
    } catch (err) {
      this.fail(about, 'install', err);
    }
  }

  apt(full, want, size) {
    return new Promise((resolve, reject) => {
      const out = fs.openSync(this.output, 'a', 0o600);
      const child = this.run('/usr/bin/pkexec', ['/bin/sh', '-c', AS_ROOT, 'sh', full, want, String(size)], { detached: true, stdio: ['ignore', out, out], cwd: '/' });
      fs.closeSync(out);
      child.on('error', reject);
      child.on('exit', (code, signal) => {
        if (code === 0) resolve();
        else if (code === 126) reject(new UpdateProblem('It needs your password, and the question was closed. Nothing was changed.'));
        else if (code === 127) reject(new UpdateProblem(`Your system did not allow it, or could not ask for your password. Nothing was changed. To install it in a terminal: sudo apt install "${full}"`));
        else if (code === 90) reject(new UpdateProblem('The downloaded file was changed just before it was installed, so it was refused. Nothing was changed.'));
        else reject(new UpdateProblem(`Your system's installer stopped (${signal || code}). ${path.basename(this.output)} in the log folder says why.`));
      });
    });
  }

  installer(full, about) {
    return new Promise((resolve, reject) => {
      // (its folder: Windows cannot replace the one a program stands in)
      const child = this.run(full, ['--updated', '--force-run'], { detached: true, stdio: 'ignore', cwd: os.tmpdir() });
      child.on('error', reject);
      child.on('spawn', () => {
        child.unref();
        resolve();
      });
      child.on('exit', (code) => {
        if (this.state.name === 'installing') this.fail(about, 'install', new UpdateProblem(`The installer ended before it was done (${code}). Your version is unchanged. Try again, or use the download page.`));
      });
    });
  }

  /** Delete what earlier downloads left: pieces, and versions that are not newer than this one. */
  tidy(current) {
    const place = this.place();
    if (!place || this.busy || ['ready', 'asking'].includes(this.state.name)) return;
    let names = [];
    try {
      names = fs.readdirSync(place.dir);
    } catch {
      return; // nothing was ever downloaded
    }
    for (const name of names) {
      const m = OURS.exec(name);
      if (!m || (place.kind === 'appimage' && !name.startsWith('.')) || (!m[2] && newer(m[1], current))) continue;
      try {
        fs.rmSync(path.join(place.dir, name), { force: true });
      } catch (err) {
        this.log('info', `an old download stays for now: ${err.code}`); // the installer that started us may still run
      }
    }
  }
}

module.exports = { Updater, UpdateProblem, placeOf, FILES, AS_ROOT };
