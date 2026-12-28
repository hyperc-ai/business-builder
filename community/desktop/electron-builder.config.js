'use strict';
// Installers for the three systems. Each is built on its own system (npm run dist:linux, dist:win, dist:mac):
//   dist/HyperC-Business-Builder-<version>-linux-x86_64.AppImage and -linux-amd64.deb
//   dist/HyperC-Business-Builder-<version>-win-x64.exe        installs for one user, asks for no administrator
//   dist/HyperC-Business-Builder-<version>-mac-arm64.dmg and .zip
//
// The runtime (Python, Codex and the app itself) is built before by community/runtime and lies beside app.asar as
// resources/runtime. HCB_RUNTIME_DIR names it; otherwise community/runtime/out/<platform> is taken.

const fs = require('node:fs');
const path = require('node:path');

const NAME = 'HyperC Business Builder';
const SHORT = 'hyperc-business-builder'; // the program's name, and its folder on Linux

/** The system being built for: the one named on the command line, else this one. */
function target(argv = process.argv, platform = process.platform) {
  const has = (...flags) => argv.some((arg) => flags.includes(arg));
  if (has('--win', '-w', '--windows')) return 'win-x64';
  if (has('--mac', '-m', '-o', '--macos')) return 'mac-arm64';
  if (has('--linux', '-l')) return 'linux-x64';
  return { win32: 'win-x64', darwin: 'mac-arm64' }[platform] || 'linux-x64';
}

/** The folder of the built runtime. A build without one would make an installer that cannot start. */
function runtimeDir(platform, env = process.env) {
  const dir = path.resolve(env.HCB_RUNTIME_DIR || path.join(__dirname, '..', 'runtime', 'out', platform));
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(dir, 'runtime.json'), 'utf8'));
  } catch {
    throw new Error(`No runtime in ${dir}. Build it with community/runtime first, or set HCB_RUNTIME_DIR.`);
  }
  if (manifest.platform !== platform) throw new Error(`The runtime in ${dir} is for ${manifest.platform}, not ${platform}.`);
  return dir;
}

function config(platform = target(), env = process.env) {
  const linux = platform === 'linux-x64';
  const developerId = Boolean(env.CSC_LINK || env.CSC_NAME);
  return {
    appId: 'com.hyperc.businessbuilder.community',
    // On Linux this names the folder under /opt. Scripts start with "#!<path>", and such a line cannot hold a space.
    productName: linux ? SHORT : NAME,
    copyright: 'Copyright © 2026 HyperC',
    directories: { output: 'dist', buildResources: 'packaging' },
    files: ['src/**', 'assets/**', 'package.json'],
    // Copied whole, compiled Python files (*.pyc) included: they save most of the first start.
    extraResources: [{ from: runtimeDir(platform, env), to: 'runtime', filter: ['**/*'] }],
    artifactName: 'HyperC-Business-Builder-${version}-${os}-${arch}.${ext}',
    npmRebuild: false, // no compiled modules here
    publish: null, // the app only tells of a new version (src/updates.js); it installs nothing before the installers are signed

    // Burned into the packed Electron, so that no other program can turn it into a Node runtime (ELECTRON_RUN_AS_NODE,
    // NODE_OPTIONS, --inspect) and act with this app's name and rights; it loads only the app.asar it came with, and
    // checks it on macOS and Windows. scripts/check-fuses.js reads them back from a build.
    electronFuses: {
      runAsNode: false,
      enableNodeOptionsEnvironmentVariable: false,
      enableNodeCliInspectArguments: false,
      enableCookieEncryption: true,
      onlyLoadAppFromAsar: true,
      enableEmbeddedAsarIntegrityValidation: true,
      grantFileProtocolExtraPrivileges: false,
      loadBrowserProcessSpecificV8Snapshot: false,
    },
    afterPack: './scripts/after-pack.js',

    linux: {
      target: [{ target: 'AppImage', arch: ['x64'] }, { target: 'deb', arch: ['x64'] }],
      executableName: SHORT,
      icon: 'packaging/icons',
      category: 'Office',
      synopsis: 'Businesses run by robots, on your own computer',
      description: 'HyperC Business Builder, community edition: the app and its robots run on your own computer, signed in to HyperC’s services, with your own models beside HyperC’s.',
      maintainer: 'HyperC <support@hyperc.com>',
      syncDesktopName: true, // the .desktop file is named as package.json says, which is also the window's class
      desktop: { entry: { Name: NAME, StartupWMClass: SHORT, StartupNotify: 'true' } },
    },
    // The AppImage project's static start-up code. The default one needs libfuse2, which systems no longer install.
    toolsets: { appimage: '1.0.3' },
    deb: {
      appArmorProfile: 'packaging/apparmor-profile.tpl',
      afterRemove: 'packaging/after-remove.tpl',
      packageCategory: 'misc',
      // Electron's own list, and what the runtime's programs are linked with
      depends: ['libgtk-3-0', 'libnotify4', 'libnss3', 'libxss1', 'libxtst6', 'xdg-utils', 'libatspi2.0-0', 'libuuid1', 'libsecret-1-0', 'libgbm1', 'libasound2', 'libatomic1', 'libstdc++6', 'zlib1g'],
      recommends: ['bubblewrap', 'libappindicator3-1'],
    },

    win: { target: [{ target: 'nsis', arch: ['x64'] }], icon: 'packaging/icon.ico', executableName: NAME },
    nsis: {
      oneClick: true,
      perMachine: false,
      createDesktopShortcut: true,
      createStartMenuShortcut: true,
      shortcutName: NAME,
      uninstallDisplayName: `${NAME} (community)`,
      deleteAppDataOnUninstall: false, // businesses are never touched by an uninstall
      include: 'packaging/installer.nsh', // a clean stop before an update, and what an uninstall says and leaves
    },

    mac: {
      target: [{ target: 'dmg', arch: ['arm64'] }, { target: 'zip', arch: ['arm64'] }],
      icon: 'packaging/icon.icns',
      category: 'public.app-category.business',
      minimumSystemVersion: '14.0',
      // Without a certificate: signed ad hoc, and the member allows it once in System Settings (Open Anyway).
      ...(developerId ? {} : { identity: '-' }),
      hardenedRuntime: developerId,
      gatekeeperAssess: false,
      entitlements: 'packaging/entitlements.mac.plist',
      entitlementsInherit: 'packaging/entitlements.mac.plist',
      sign: './scripts/mac-sign.js',
      notarize: developerId && Boolean(env.APPLE_API_KEY || env.APPLE_ID || env.APPLE_KEYCHAIN_PROFILE),
    },
    dmg: { title: `${NAME} \${version}` },
  };
}

module.exports = () => config();
module.exports.config = config;
module.exports.target = target;
module.exports.runtimeDir = runtimeDir;
