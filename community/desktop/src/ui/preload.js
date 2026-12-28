'use strict';
// The only bridge in this program, and only for its own page (status.html). The app's page gets none. The main process
// still checks that every message comes from that page.

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld(
  'hcbUi',
  Object.freeze({
    /** draw(page) at once and at every change. */
    onPage: (draw) => {
      ipcRenderer.on('ui:page', (_event, page) => draw(page));
      ipcRenderer.send('ui:hello');
    },
    act: (id) => ipcRenderer.send('ui:act', String(id)),
  }),
);
