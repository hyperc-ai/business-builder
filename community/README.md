# Business Builder, community edition: for developers

The same app HyperC hosts for its members (`bizbuilder/`), started on your own computer inside a desktop window. The app is not
changed for this. Everything the edition needs is in this directory and wraps the app from outside.

For what the app is, how to install it and what it can reach on your computer, read the README at the root of the public
repository. For how the parts talk to each other, read [DESIGN.md](DESIGN.md).

| Directory | What it is |
|---|---|
| `hcb_community/` | the Python package around the app: start and stop, sign-in, your own models, the data gateway, the jail |
| `winposix/` | what Windows lacks for an app written for Linux and macOS |
| `runtime/` | builds the folder with Python, all packages, Codex, DSH and the app, one per system, from a lock file |
| `desktop/` | the Electron window around it, and the installers ([more](desktop/README.md)) |
| `release/` | the search for secrets, in the source and in an installer |
| `tests/` | tests of all of this |

All commands below are run from the root of the repository.

## Run from source

You need Python 3.14 (3.12 on Windows; not the free-threaded build, which has no wheels here), Node.js 22 and git.

```
python3.14 -m venv community/.venv
community/.venv/bin/python -m pip install --require-hashes --no-deps -r community/runtime/locks/linux-x64.txt
community/.venv/bin/python -m pip install --require-hashes --no-deps -r community/release/test-requirements.txt
community/.venv/bin/python -m pip install --no-deps --no-build-isolation -e . -e community
```

The last line makes the command `hcb`, which robots call, and lets the app run from this checkout. On a Mac take `mac-arm64.txt`.
On Windows build the runtime instead (below): the app needs `winposix` and a bash there.

The app alone, in your browser. It prints its address in a line that starts with `HCB_READY`. Ctrl+C stops it.

```
community/.venv/bin/python -m hcb_community --home /tmp/hcb/home --work /tmp/hcb/work
```

**Always name both folders while you develop.** Without them the app uses `~/.hyperc-business` and `~/hyperc-business`, where your
real businesses are. Codex and DSH are taken from `PATH`, or from a built runtime when `HCB_COMMUNITY_RUNTIME` names one.
`--smoke` starts it, asks for some of its pages, prints `HCB_SMOKE` with the answers and stops.

The same in the desktop window:

```
cd community/desktop
npm ci
HCB_HOME=/tmp/hcb/home HCB_WORKDIR=/tmp/hcb/work HCB_DESKTOP_USER_DATA=/tmp/hcb/desktop \
  HCB_COMMUNITY_PYTHON=$PWD/../.venv/bin/python npm start
```

## Test

```
community/.venv/bin/python -m pytest -q community/tests
community/.venv/bin/python -m pytest -q community/winposix/tests
npm --prefix community/desktop test
npm --prefix community/desktop run smoke
```

The last one is for Linux and needs `xvfb`: it presses everything in the desktop app with a stand-in for the backend. The tests
make their own folders and never call HyperC or a model provider. Tests with a browser need Playwright's Chromium once:
`community/.venv/bin/python -m playwright install --only-shell chromium`.

The tests of the app itself (`bizbuilder/`) are not published: HyperC runs them on every release before it comes here.

## Build an installer

Each system builds its own installer. The runtime comes first:

```
python3 community/runtime/build.py --platform linux-x64 --out community/runtime/out/linux-x64
python3 community/runtime/smoke.py community/runtime/out/linux-x64
cd community/desktop
npm ci
npm run dist:linux
npm run check:fuses
npm run smoke:packaged
```

| System | `--platform` | Command | Result in `community/desktop/dist/` |
|---|---|---|---|
| Linux, x64 | `linux-x64` | `npm run dist:linux` | `.AppImage` and `.deb` |
| Windows, x64 | `win-x64` | `npm run dist:win` | `.exe`, for one user, no administrator |
| macOS 14 or newer, Apple chip | `mac-arm64` | `npm run dist:mac` | `.dmg` and `.zip` |

A build needs Python 3.12 or newer, about 6 GB of free disk and, the first time, the network. `build.py` downloads only what
`runtime.lock.json` and `locks/` name, and checks every file against its SHA-256. `runtime/update_lock.py` is the one place where
versions are chosen; after another version of Git run its `sources` too. npm packages must be two weeks old:
`npm --prefix community/desktop run check:deps`.

The Windows runtime holds bash, git and the Unix tools of Git for Windows, most of them under the GPL. Who passes that
installer on has to offer their source code beside it. This collects it (about 480 MB):

```
python3 community/runtime/sources.py --out community/desktop/dist
```

The installers are not signed. On a Mac, `CSC_LINK` or `CSC_NAME` with a Developer ID certificate signs one, and
`desktop/electron-builder.config.js` says what notarizing needs.

## Releases

Every release is built by `.github/workflows/release.yml` from its tag, on GitHub's machines. To look for secrets and
leftovers in an installer, unpack it, then name the folder and the source it was made from:

```
./HyperC-Business-Builder-<version>-linux-x86_64.AppImage --appimage-extract            # makes squashfs-root/
dpkg-deb -x HyperC-Business-Builder-<version>-linux-amd64.deb unpacked
python3 community/release/scan_bundle.py unpacked --export . --without-names
```
