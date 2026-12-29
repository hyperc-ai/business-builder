'use strict';
// Whether a newer version is out. A minute after the start, and then once a day, it asks GitHub for the list of releases. The
// question says nothing about the member, the app or the computer; GitHub sees the internet address, as any site does. It
// downloads nothing: updater.js does, when the member says so.
//
// A preview is marked as one on GitHub. Who runs a stable version hears of stable ones, who runs a preview of both. A release
// that was taken back has "withdrawn" in its title and is marked as a preview; who runs it is told so.

const FIRST_MS = 60 * 1000;
const EVERY_MS = 24 * 3600 * 1000;
const AGAIN_MS = 3600 * 1000; // after no answer
const MAX_BYTES = 4 * 1024 * 1024;
const MOST_BYTES = 4e9; // of a file to download

const parts = (version) => (/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(version) ? version.split('.').map(Number) : null);

function newer(a, b) {
  const [x, y] = [parts(a), parts(b)];
  if (!x || !y) return false;
  const i = [0, 1, 2].find((n) => x[n] !== y[n]);
  return i !== undefined && x[i] > y[i];
}

/** The address of the list, from the page's: only a repository on github.com has one. */
function listUrl(page) {
  const m = /^https:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/releases\/?$/.exec(page || '');
  return m ? `https://api.github.com/repos/${m[1]}/${m[2]}/releases?per_page=100` : null;
}

/**
 * What GitHub's list means for this version: {newest: "2026.1228.1" or null, withdrawn: whether this one was taken back,
 * kind: "stable", "preview" or null, out: every version that can be had}. `was`: its kind when the list last said it, for
 * a version that was taken back or is older than the list.
 */
function judge(list, current, was = null) {
  const known = (Array.isArray(list) ? list : [])
    .filter((r) => r && typeof r.tag_name === 'string' && !r.draft)
    .map((r) => ({ version: r.tag_name.replace(/^v/, ''), preview: Boolean(r.prerelease), withdrawn: /withdrawn/i.test(String(r.name)) }))
    .filter((r) => parts(r.version));
  const mine = known.find((r) => r.version === current);
  const withdrawn = Boolean(mine && mine.withdrawn);
  const kind = mine && !withdrawn ? (mine.preview ? 'preview' : 'stable') : was;
  const out = known.filter((r) => !r.withdrawn);
  const best = (from) => from.filter((r) => newer(r.version, current)).reduce((top, r) => (!top || newer(r.version, top) ? r.version : top), null);
  const stable = best(out.filter((r) => !r.preview));
  let newest = kind === 'stable' ? stable : best(out);
  if (withdrawn && kind !== 'preview') newest = stable || best(out); // away from the fault, to a preview only when there is no other
  return { newest, withdrawn, kind, out: out.map((r) => r.version) };
}

/** The file of `version` for this system, as GitHub's list names it: {version, name, size, sha256 or null, preview}, or null. */
function fileOf(list, version, name) {
  const release = (Array.isArray(list) ? list : []).find((r) => r && r.tag_name === `v${version}`);
  const a = release && Array.isArray(release.assets) && release.assets.find((x) => x && x.name === name && x.state === 'uploaded');
  if (!a || !Number.isSafeInteger(a.size) || a.size < 1 || a.size > MOST_BYTES) return null;
  const digest = /^sha256:([0-9a-f]{64})$/.exec(a.digest);
  return { version, name, size: a.size, sha256: digest && digest[1], preview: Boolean(release.prerelease) };
}

class Updates {
  /** `fetch` as in browsers; `wanted()`: the member's switch; `found({newest, withdrawn, file, out})` after each answer;
   *  `named(version)`: the name of this system's file, or null where the member installs it; `was()` and `remember(kind)`: judge()'s. */
  constructor({ page, version, fetch, wanted, found, log, named = () => null, was = () => null, remember = () => {} }) {
    Object.assign(this, { url: listUrl(page), version, fetch, wanted, found, log, named, was, remember, timer: null });
  }

  start(wait = FIRST_MS) {
    this.stop();
    if (!this.url || !this.wanted()) return;
    this.timer = setTimeout(async () => this.start((await this.look()) ? EVERY_MS : AGAIN_MS), wait);
    if (this.timer.unref) this.timer.unref();
  }

  stop() {
    clearTimeout(this.timer);
    this.timer = null;
  }

  /** Ask now. `asked`: the member did, so the answer counts whatever the switch says. False when there was no answer. */
  async look({ asked = false } = {}) {
    try {
      const r = await this.fetch(this.url, { headers: { Accept: 'application/vnd.github+json', 'Accept-Language': 'en', 'User-Agent': 'business-builder' }, credentials: 'omit', signal: AbortSignal.timeout(20000) });
      if (!r.ok) throw new Error(`answer ${r.status}`);
      const text = await r.text();
      if (text.length > MAX_BYTES) throw new Error('the answer is too long');
      const list = JSON.parse(text);
      const { kind, ...got } = judge(list, this.version, this.was());
      if (kind && kind !== this.was()) this.remember(kind);
      const name = got.newest && this.named(got.newest);
      if (asked || this.wanted()) this.found({ ...got, file: name ? fileOf(list, got.newest, name) : null });
      return true;
    } catch (err) {
      this.log('info', `no answer about new versions: ${err.message}`);
      return false;
    }
  }
}

module.exports = { Updates, judge, fileOf, listUrl, newer };
