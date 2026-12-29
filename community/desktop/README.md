# The desktop app

Electron around the community edition. It starts one child, `python -m hcb_community` (DESIGN.md, section 3), shows the
page it serves on 127.0.0.1, and stops it with everything it started. No runtime dependencies; nothing here talks to a
network except the member's browser and mail program, that page, `src/updates.js` and `src/updater.js`.

| | |
|---|---|
| `src/main.js` | windows, tray, menus, links, downloads, permissions, sign-in |
| `src/backend.js`, `src/processes.js` | start, watch, start again, stop; leave no process behind |
| `src/runtime.js` | where Python is; an AppImage copies it once to `~/.local/share/hyperc-business-builder/runtime/current` |
| `src/ui/` | the one own page: starting, stopped, not answering, stopping, cannot start |
| `src/updates.js` | asks GitHub once a day whether a newer version is out, unless the member turned it off |
| `src/updater.js` | downloads that version, checks it and puts it in this one's place, when the member says so |
| `src/policy.js` | which address may open where, and what a page may do |
| `packaging/`, `electron-builder.config.js`, `scripts/after-pack.js`, `scripts/mac-sign.js` | installers |
| `scripts/make-icons.js` | draws the app's own mark (Ċ) for every icon; the same shape is in `src/ui/status.html` |

## Run it from a checkout

```
npm ci && node node_modules/electron/install.js
HCB_COMMUNITY_PYTHON=/path/to/python npm start     # any Python with the app's packages
HCB_COMMUNITY_RUNTIME=/path/to/runtime npm start   # or a runtime built by community/runtime
```

`HCB_HOME` and `HCB_WORKDIR` name other folders for the app's data. `HCB_DESKTOP_USER_DATA` does so for the window's own
settings and logs, and a second copy with its own three folders runs beside the first. `HCB_DESKTOP_DEBUG=1` logs more.

## Tests

```
npm test                  # the supervisor against a real child process, and the rest without Electron
npm run smoke             # real Electron with a fake backend; Linux, needs xvfb-run
SMOKE_PYTHON=/path/to/python npm run smoke -- "real app"     # with the real backend
npm run smoke:packaged    # a finished package, on any of the three systems
```

`node test/helpers/fake-runtime.js <folder>` makes a runtime of a few kilobytes for trying the packages
(`HCB_RUNTIME_DIR=<folder> npm run dist:linux`).

## Updates

Nothing is downloaded or installed before the member presses a button: **Update now** starts the download, **Install and restart** ends the
app and starts the new version. The file comes from this repository's release and must have the SHA-256 that the release's `SHA256SUMS`
names, which must also be the one GitHub counted. It is checked again right before it is installed.

| | How the new version gets there |
|---|---|
| Windows | the downloaded installer runs with `--updated`. It asks the app to quit, which stops the robots, and starts the new version |
| AppImage | the new file takes the old one's place under the old one's name, then the app starts again. The folder must be writable |
| `.deb` | `pkexec` asks for the password. Root copies the file to a folder of its own, checks that copy and gives it to `apt-get` |
| Mac, a source checkout, an unpacked folder | the app opens the download page. macOS lets only a signed app replace itself safely |

The checksum lies in the same release as the file. It finds a file that is damaged or was exchanged on its way; it would not help
against somebody who can publish releases here. That needs signed installers.

`npm run smoke` goes through an update with a stand-in for GitHub ("update now").

- .deb: the running app goes on with its AppArmor profile (`packaging/after-remove.tpl`), sees within two minutes that
  `resources/runtime-id.json` changed, and offers to restart.
- AppImage: a newer file that is opened while the old one runs says so. The first start of each version copies its runtime. When
  the app cannot start, **Repair** makes that copy again.
- Windows: the installer starts the app with `--quit`, which asks the running one to stop its robots and waits for its end
  (`packaging/installer.nsh`). An uninstall takes "Start when I log in" away and says which folders stay.

## Never tried on the system itself

- macOS: everything, the offer to move the app to Applications when it runs from the .dmg or a temporary path included.
- Windows: only under Wine. Not tried: a real shutdown or logout (the app gives its robots four seconds then), installing with
  SmartScreen and Defender.
- Linux: installing the .deb was tried in a container, which cannot load an AppArmor profile.

## Installers

`npm run dist:linux`, `dist:win` or `dist:mac`, each on its own system, then `npm run check:fuses`. The runtime comes from
`HCB_RUNTIME_DIR`, else `community/runtime/out/<platform>`.

- macOS: signed ad hoc unless `CSC_LINK` or `CSC_NAME` names a Developer ID. Notarised when `APPLE_API_KEY`, `APPLE_ID` or
  `APPLE_KEYCHAIN_PROFILE` is set too.
- Linux: the .deb brings an AppArmor profile, so that Chromium's sandbox and the robots' work on Ubuntu 24.04 and later. An
  AppImage cannot bring one.
- `releasesPage` in `package.json` is the address behind "Get the newest version" (Help menu). The menu item is hidden while it is empty.
