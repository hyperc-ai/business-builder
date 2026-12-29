'use strict';
// What a page may open, load or ask for. Pure decisions, no Electron, so `node --test` covers them; main.js applies them.
//
// There are two kinds of page: the app's own, from http://127.0.0.1:<port>, which gets no bridge to this program at
// all, and the desktop's own (hcb-ui://app/...), which has a small one and may never show anything from elsewhere.

const MAX_URL = 8192;

/** The origin a page of the app has, or null for anything that is not a web page ("blob:" counts as its maker's). */
function originOf(url) {
  try {
    const u = new URL(url);
    if (u.protocol === 'blob:') return originOf(u.pathname);
    return u.protocol === 'http:' || u.protocol === 'https:' ? u.origin : null;
  } catch {
    return null;
  }
}

/** Where new versions come from (updates.js, updater.js): GitHub, and the place it sends a download to. */
function isGithub(url) {
  try {
    const u = new URL(url);
    return u.protocol === 'https:' && !u.port && /^(?:(?:api\.)?github\.com|[\w-]+\.githubusercontent\.com)$/.test(u.hostname);
  } catch {
    return false;
  }
}

function sameOrigin(url, appUrl) {
  const origin = originOf(url);
  return origin !== null && origin === originOf(appUrl);
}

function isBlank(url) {
  return typeof url === 'string' && (url === '' || /^about:blank(?:[?#].*)?$/i.test(url));
}

/**
 * The address the system browser or mail program may be given, normalised, or null. Only the web and mail: a page must
 * never start another program through file:, a custom scheme or a name with a password in it.
 */
function externalUrl(url) {
  if (typeof url !== 'string' || url.length > MAX_URL) return null;
  try {
    const u = new URL(url);
    if (u.protocol === 'mailto:') return mailUrl(u);
    if ((u.protocol !== 'https:' && u.protocol !== 'http:') || !u.hostname || u.username || u.password) return null;
    return u.href;
  } catch {
    return null;
  }
}

/** A letter to one address, with a subject and a text at most: some mail programs attach files that a link names. */
function mailUrl(u) {
  const to = decodeURIComponent(u.pathname);
  if (!/^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$/.test(to)) return null;
  const given = new URLSearchParams(u.search.replaceAll('+', '%2B')); // here a plus is a plus, not a space
  const kept = ['subject', 'body'].filter((key) => given.has(key)).map((key) => `${key}=${encodeURIComponent(given.get(key))}`);
  return `mailto:${to}${kept.length ? `?${kept.join('&')}` : ''}`;
}

/**
 * window.open() or a link with target=_blank.
 *   'window'    a page of the app: a second app window
 *   'blank'     about:blank, which the app opens in the click and points somewhere a moment later (payments): a hidden
 *               window until its first real address says what it is
 *   'external'  everything else: the system browser or mail program, if externalUrl() lets it
 */
function openDecision({ url, appUrl, fromUi = false }) {
  if (fromUi) return 'external';
  if (isBlank(url)) return 'blank';
  return sameOrigin(url, appUrl) ? 'window' : 'external';
}

/** A page or frame about to go to `url`: 'allow', 'external' (stop it and use the system browser) or 'block'. */
function navigationDecision({ url, appUrl, fromUi = false, isMainFrame = true }) {
  if (fromUi) return isMainFrame ? 'external' : 'block';
  if (sameOrigin(url, appUrl)) return 'allow';
  if (isMainFrame) return 'external';
  return isBlank(url) || /^(?:about:srcdoc|data:)/i.test(url) ? 'allow' : 'block';
}

/** The page's rights beyond an ordinary page's: writing to the clipboard, and notifications. Only the app's own origin. */
const PERMISSIONS = new Set(['clipboard-sanitized-write', 'notifications']);

function permissionAllowed({ permission, url, appUrl }) {
  return PERMISSIONS.has(permission) && sameOrigin(url, appUrl);
}

/**
 * The sign-in page of HyperC's console, told by the way back it carries: this app's own callback. While the member is
 * there, main.js asks the backend whether it is done and then brings the window to the front.
 */
function isSignIn(url, appUrl) {
  try {
    const back = new URL(url).searchParams.get('redirect_uri');
    return Boolean(back) && sameOrigin(back, appUrl) && new URL(back).pathname === '/community/signed-in';
  } catch {
    return false;
  }
}

/** macOS: a path that is gone after the next start, from an open .dmg or where the system runs downloaded apps. */
function isPassingPlace(execPath) {
  return /^\/Volumes\/|\/AppTranslocation\//.test(execPath);
}

module.exports = { originOf, isGithub, sameOrigin, isBlank, externalUrl, openDecision, navigationDecision, permissionAllowed, isSignIn, isPassingPlace };
