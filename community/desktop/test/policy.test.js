'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const policy = require('../src/policy');

const appUrl = 'http://127.0.0.1:8800/';

test('only the exact address of the app is the app', () => {
  for (const url of ['http://127.0.0.1:8800/', 'http://127.0.0.1:8800/x?y#z', 'blob:http://127.0.0.1:8800/0-1']) assert.ok(policy.sameOrigin(url, appUrl), url);
  for (const url of ['http://127.0.0.1:8801/', 'https://127.0.0.1:8800/', 'http://localhost:8800/', 'http://127.0.0.1:8800.evil.example/', 'http://127.0.0.1@evil.example:8800/', 'blob:https://evil.example/1', 'file:///etc/passwd', 'about:blank', '', null]) {
    assert.equal(policy.sameOrigin(url, appUrl), false, String(url));
  }
  assert.equal(policy.sameOrigin('about:blank', null), false);
  assert.equal(policy.sameOrigin('http://127.0.0.1:8800/', null), false);
});

test('the browser gets web addresses, the mail program a letter, and nothing else goes out', () => {
  assert.equal(policy.externalUrl('https://api.hyperc.com/app/connect?a=b'), 'https://api.hyperc.com/app/connect?a=b');
  assert.equal(policy.externalUrl('HTTP://Example.com'), 'http://example.com/');
  assert.equal(policy.externalUrl('mailto:support@hyperc.com'), 'mailto:support@hyperc.com');
  assert.equal(policy.externalUrl('mailto:support@hyperc.com?subject=More%20room&body=a%0Ab%26c'), 'mailto:support@hyperc.com?subject=More%20room&body=a%0Ab%26c');
  assert.equal(policy.externalUrl('mailto:a+b@example.com?attach=/etc/passwd&cc=x@example.com&subject=1+1'), 'mailto:a+b@example.com?subject=1%2B1');
  for (const url of ['mailto:', 'mailto:nobody', 'mailto:a@example.com,b@example.com', 'mailto:--attach=/etc/passwd', 'mailto:a@example.com%0d%0abcc:x@example.com', 'mailto:a@example.com?subject=%zz%', 'mailto:"x y"@example.com']) {
    assert.ok([null, 'mailto:a@example.com?subject=%25zz%25'].includes(policy.externalUrl(url)), url);
  }
  for (const url of ['file:///etc/passwd', 'javascript:alert(1)', 'ms-msdt:/id', 'smb://host/x', 'https://user:pw@example.com/', '//example.com', 'not a url', `https://example.com/${'x'.repeat(9000)}`, null, undefined, 5]) {
    assert.equal(policy.externalUrl(url), null, String(url).slice(0, 40));
  }
});

test('what a new window becomes', () => {
  const open = (url, fromUi) => policy.openDecision({ url, appUrl, fromUi });
  assert.equal(open('http://127.0.0.1:8800/agent.md'), 'window');
  assert.equal(open('about:blank'), 'blank');
  assert.equal(open(''), 'blank');
  assert.equal(open('https://example.com/'), 'external');
  assert.equal(open('http://127.0.0.1:9999/'), 'external');
  assert.equal(open('about:blank', true), 'external', 'the desktop\'s own page opens no window');
});

test('where a page may go', () => {
  const go = (url, more) => policy.navigationDecision({ url, appUrl, ...more });
  assert.equal(go('http://127.0.0.1:8800/#/b/1'), 'allow');
  assert.equal(go('https://example.com/'), 'external');
  assert.equal(go('file:///etc/passwd'), 'external'); // externalUrl() then refuses it
  assert.equal(go('https://example.com/', { isMainFrame: false }), 'block');
  assert.equal(go('about:srcdoc', { isMainFrame: false }), 'allow');
  assert.equal(go('http://127.0.0.1:8800/', { fromUi: true }), 'external', 'nothing replaces the desktop\'s own page');
  assert.equal(go('http://127.0.0.1:8800/', { fromUi: true, isMainFrame: false }), 'block');
});

test('macOS: a place that does not last is known', () => {
  for (const at of ['/Volumes/HyperC Business Builder 0.1.0/HyperC Business Builder.app/Contents/MacOS/x', '/private/var/folders/a/b/T/AppTranslocation/C-D/d/HyperC Business Builder.app/Contents/MacOS/x']) assert.equal(policy.isPassingPlace(at), true, at);
  for (const at of ['/Applications/HyperC Business Builder.app/Contents/MacOS/x', '/Users/m/Downloads/HyperC Business Builder.app/Contents/MacOS/x']) assert.equal(policy.isPassingPlace(at), false, at);
});

test('two rights, for the app only', () => {
  const may = (permission, url) => policy.permissionAllowed({ permission, url, appUrl });
  assert.ok(may('clipboard-sanitized-write', 'http://127.0.0.1:8800'));
  assert.ok(may('notifications', 'http://127.0.0.1:8800/'));
  assert.equal(may('notifications', 'https://example.com/'), false);
  for (const p of ['clipboard-read', 'media', 'geolocation', 'openExternal', 'fullscreen', 'hid', 'serial', 'unknown']) assert.equal(may(p, appUrl), false, p);
});

test('the sign-in page is known by its way back to this app', () => {
  const url = (back) => `https://api.hyperc.com/app/connect?state=x&redirect_uri=${encodeURIComponent(back)}`;
  assert.equal(policy.isSignIn(url('http://127.0.0.1:8800/community/signed-in'), appUrl), true);
  assert.equal(policy.isSignIn(url('http://127.0.0.1:9000/community/signed-in'), appUrl), false);
  assert.equal(policy.isSignIn(url('http://127.0.0.1:8800/other'), appUrl), false);
  assert.equal(policy.isSignIn('https://example.com/', appUrl), false);
});

test('new versions come from GitHub alone', () => {
  for (const url of ['https://api.github.com/repos/a/b/releases?per_page=30', 'https://github.com/a/b/releases/download/v1/x', 'https://release-assets.githubusercontent.com/x?y=z', 'https://objects.githubusercontent.com/x']) assert.ok(policy.isGithub(url), url);
  for (const url of ['http://github.com/a', 'https://github.com.example.com/', 'https://example.com/github.com', 'https://github.com:444/', 'https://xgithub.com/', 'https://a.githubusercontent.com.evil.example/', 'file:///etc/passwd', 'hcb-ui://app/', '']) assert.ok(!policy.isGithub(url), url);
});
