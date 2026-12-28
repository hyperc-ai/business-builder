'use strict';
// The tray's menu and the window's, as plain templates: what is in them is tested without a screen.
// `act` holds what the entries do (main.js).

const { externalUrl } = require('./policy');

/** The page with the newest version, or null while package.json names none. Only https: it offers programs. */
function releasesPage(pkg) {
  const url = externalUrl(pkg && pkg.releasesPage);
  return url && url.startsWith('https:') ? url : null;
}

/** The switches and links both menus share. */
function common(v, act) {
  return [
    { id: 'awake', label: 'Keep this computer awake while robots work', type: 'checkbox', checked: v.keepAwake, click: (item) => act.keepAwake(item.checked) },
    { id: 'login', label: 'Start when I log in', type: 'checkbox', checked: v.launchAtLogin, click: (item) => act.launchAtLogin(item.checked) },
    ...(v.releasesPage ? [{ id: 'updates', label: 'Tell me about new versions', type: 'checkbox', checked: v.tellUpdates, click: (item) => act.tellUpdates(item.checked) }] : []),
  ];
}

function tray(v, act) {
  return [
    { id: 'status', label: v.status, enabled: false },
    { type: 'separator' },
    { id: 'open', label: 'Open Business Builder', click: () => act.open() },
    ...(v.releasesPage && v.newest ? [{ id: 'releases', label: `Get version ${v.newest}`, click: () => act.releases() }] : []),
    { type: 'separator' },
    ...common(v, act),
    { type: 'separator' },
    { id: 'quit', label: 'Quit and stop robots', click: () => act.quit() },
  ];
}

function application(v, act, { mac = false } = {}) {
  const versions = v.releasesPage ? [{ id: 'releases', label: v.newest ? `Get version ${v.newest}` : 'Get the newest version', click: () => act.releases() }] : [];
  const about = { id: 'about', label: 'About HyperC Business Builder', click: () => act.about() };
  const newWindow = { id: 'window', label: 'New window', accelerator: 'CmdOrCtrl+Shift+N', click: () => act.newWindow() };
  const first = mac
    ? {
        label: 'HyperC Business Builder',
        submenu: [
          about,
          ...versions,
          { type: 'separator' },
          ...common(v, act),
          { type: 'separator' },
          { role: 'hide' },
          { role: 'hideOthers' },
          { role: 'unhide' },
          { type: 'separator' },
          { id: 'quit', label: 'Quit and stop robots', accelerator: 'Cmd+Q', click: () => act.quit() },
        ],
      }
    : {
        label: 'File',
        submenu: [
          newWindow,
          { type: 'separator' },
          ...common(v, act),
          { type: 'separator' },
          { role: 'close', label: 'Close window' },
          { id: 'quit', label: 'Quit and stop robots', accelerator: 'Ctrl+Q', click: () => act.quit() },
        ],
      };
  return [
    first,
    ...(mac ? [{ label: 'File', submenu: [newWindow, { role: 'close', label: 'Close window' }] }] : []),
    { role: 'editMenu' },
    {
      label: 'View',
      submenu: [
        { id: 'back', label: 'Back', accelerator: mac ? 'Cmd+[' : 'Alt+Left', click: (_item, win) => act.history(win, -1) },
        { id: 'forward', label: 'Forward', accelerator: mac ? 'Cmd+]' : 'Alt+Right', click: (_item, win) => act.history(win, 1) },
        { role: 'reload' },
        { type: 'separator' },
        { role: 'resetZoom' },
        { role: 'zoomIn' },
        { role: 'zoomOut' },
        { role: 'togglefullscreen' },
        { type: 'separator' },
        { role: 'toggleDevTools' },
      ],
    },
    { role: 'windowMenu' },
    {
      role: 'help',
      submenu: [{ id: 'logs', label: 'Open the log folder', click: () => act.logs() }, ...(mac ? [] : [...versions, about])],
    },
  ];
}

/** The right-click menu of a page: what a browser offers for text and links. */
function context(p, act) {
  const entries = [];
  if (p.linkURL && externalUrl(p.linkURL)) {
    entries.push(
      { id: 'open-link', label: 'Open link in the browser', click: () => act.openLink(p.linkURL) },
      { id: 'copy-link', label: 'Copy link', click: () => act.copy(p.linkURL) },
      { type: 'separator' },
    );
  }
  if (p.isEditable) entries.push({ role: 'cut' }, { role: 'copy' }, { role: 'paste' }, { type: 'separator' }, { role: 'selectAll' });
  else if (p.selectionText && p.selectionText.trim()) entries.push({ role: 'copy' });
  while (entries.length && entries[entries.length - 1].type === 'separator') entries.pop();
  return entries;
}

module.exports = { tray, application, context, releasesPage };
