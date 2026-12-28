'use strict';
// Whether a newer version is out. A minute after the start, and then once a day, it asks GitHub for the list of releases. The
// question says nothing about the member, the app or the computer; GitHub sees the internet address, as any site does. It never downloads or installs: the member does, from the releases page.
//
// A preview is marked as one on GitHub. Who runs a stable version hears of stable ones, who runs a preview of both. A release
// that was taken back has "withdrawn" in its title; who runs it is told so.

const FIRST_MS = 60 * 1000;
const EVERY_MS = 24 * 3600 * 1000;
const AGAIN_MS = 3600 * 1000; // after no answer
const MAX_BYTES = 4 * 1024 * 1024;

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
  return m ? `https://api.github.com/repos/${m[1]}/${m[2]}/releases?per_page=30` : null;
}

/** What GitHub's list means for this version: {newest: "2026.1228.1" or null, withdrawn: whether this one was taken back}. */
function judge(list, current) {
  const known = (Array.isArray(list) ? list : [])
    .filter((r) => r && typeof r.tag_name === 'string' && !r.draft)
    .map((r) => ({ version: r.tag_name.replace(/^v/, ''), preview: Boolean(r.prerelease), withdrawn: /withdrawn/i.test(String(r.name)) }))
    .filter((r) => parts(r.version));
  const mine = known.find((r) => r.version === current);
  const previews = !mine || mine.preview;
  const newest = known.filter((r) => !r.withdrawn && (previews || !r.preview) && newer(r.version, current)).reduce((best, r) => (!best || newer(r.version, best) ? r.version : best), null);
  return { newest, withdrawn: Boolean(mine && mine.withdrawn) };
}

class Updates {
  /** `fetch` as in browsers; `wanted()`: the member's switch; `found({newest, withdrawn})` after each answer. */
  constructor({ page, version, fetch, wanted, found, log }) {
    Object.assign(this, { url: listUrl(page), version, fetch, wanted, found, log, timer: null });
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

  async look() {
    try {
      const r = await this.fetch(this.url, { headers: { Accept: 'application/vnd.github+json', 'Accept-Language': 'en', 'User-Agent': 'business-builder' }, credentials: 'omit', signal: AbortSignal.timeout(20000) });
      if (!r.ok) throw new Error(`answer ${r.status}`);
      const text = await r.text();
      if (text.length > MAX_BYTES) throw new Error('the answer is too long');
      const got = judge(JSON.parse(text), this.version);
      if (this.wanted()) this.found(got);
      return true;
    } catch (err) {
      this.log('info', `no answer about new versions: ${err.message}`);
      return false;
    }
  }
}

module.exports = { Updates, judge, listUrl, newer };
