# Resink Catalog desktop app

The Local Catalog as one desktop app: one installer, one icon, no service to manage. The window is a small
[Tauri v2](https://v2.tauri.app/) app (Rust) that shows the existing web UI (`web/`) in the system's own webview. The
catalog itself is the existing Python engine (`resink-catalog serve`), packaged by PyInstaller as a folder inside the
app.

## Platforms

| System | Chip | Installer |
| --- | --- | --- |
| macOS 11 or later | Apple chips (arm64) | `.dmg` |
| Windows 10 / 11 | x64 | NSIS `-setup.exe`, installed for the current user |
| Linux (Debian 12, Ubuntu 22.04 or later) | x64 | `.deb` |

**Intel Macs are not supported.** The engine is built from `uv.lock` with wheels only, and one of its libraries
(cryptography, needed by `mcp`) has no wheel for macOS on Intel at the locked version. Supporting Intel Macs would mean
compiling it from source, which broke the engine in an earlier test (two OpenSSL copies). Intel Mac users can install
the command line from the repository (see the main README); it is not on PyPI yet.

The builds are **unsigned**. macOS and Windows warn before opening an unsigned app downloaded from the internet. No
build is published: CI keeps them 3 days as workflow artifacts, for testing.

The CI test builds of macOS are sealed ad hoc (`RESINK_ADHOC_SEAL=1`, `macos/sign.sh`): no certificate and no Apple
account, but a complete seal, so a downloaded copy shows "Apple could not verify ..." with **Open Anyway** in System
Settings, Privacy & Security, rather than "damaged". A CI step marks a copy of the DMG as downloaded and records what
Gatekeeper says (`results/gatekeeper.txt`).

## How it works

1. The app starts the engine first: `<engine> serve --port 0 --no-browser --exit-with-parent`, with its stdin a pipe
   that the app holds open. Then it opens a plain start window ("Starting the catalog…"), so the webview's set-up
   and the engine's start (about 1.5 s) overlap.
2. The engine prints `resink-catalog <version> listening on http://127.0.0.1:<port>/#token=<token>` as its first line.
   The app reads the port and the access token from it and never writes that line anywhere.
3. When `/healthz` answers, the app opens the UI window on `http://127.0.0.1:<port>/`. The URL has no token: the
   window's initialization script, held in memory only, puts the token into `sessionStorage` for exactly that origin,
   where the web UI looks for it (`web/src/token.ts`). A token in the URL would end up in the webview's disk cache.
4. Quitting the app closes the engine's stdin; with `--exit-with-parent` the engine then stops gracefully (and
   releases the catalog lock), and the app kills it if it has not stopped after 6 seconds. If the app itself is
   killed, the operating system closes the pipe and the engine stops on its own. A pipe works the same on Linux,
   macOS and Windows; on Windows the engine polls it instead of reading it, because a blocked read on a pipe stalls
   other calls on the same handle and the server never finished starting.

Other things the app does:

- **A plain error page.** When the engine cannot start, or stops while the app is open, the window shows a plain
  message ("The catalog engine stopped unexpectedly. Your tables keep their last finished version. If an import was
  running, it did not finish: import that file again."), a **Restart engine** button, and
  the engine's own output (a traceback, say) and the log folder behind **Details**. When the engine says why it
  stopped (`error: the catalog is being restored; ...`), that sentence is the message.

- **Outside addresses open in the system browser.** A click on an outside `http` or `https` link, a link that opens
  a new tab, and the cloud sign-in for push open in the default browser, never inside the app's window and never in
  a second app window. Other schemes (`file:`, `javascript:`, ...) are refused. Download CSV saves to the Downloads
  folder (never over an existing file) and shows the file in the file manager. On Linux the shell lets the page's
  `window.open()` through without a fresh click (Sign in opens the page once the engine has the URL). WebKitGTK
  saves downloads itself into the XDG Downloads folder (`xdg-user-dir DOWNLOAD`), which every desktop login
  defines (the app creates the folder when a download starts and it is missing); without that setting WebKit
  tries `/` and the log says "download failed in the webview: ... Permission denied".
- **An upgrade while the app runs is noticed.** Every 10 seconds, and whenever the app is opened again, the running
  app compares its own version with `app-version.txt` at the path it was started from. When a newer version has
  been installed there (`dpkg -i`, a new bundle dragged to /Applications, the Windows installer), it asks once:
  "Resink Catalog 0.0.4 is installed. This window still runs version 0.0.3." with **Restart now** and **Later**.
  Restart now stops the engine and starts the new version, which waits until the old one has exited. There is no
  automatic updater yet.
- **Windows: an upgrade does not stop Claude.** Claude starts `resink-catalog-engine.exe mcp` from the installed
  engine folder and keeps it running, and a running program's files cannot be replaced. Before it copies anything,
  the installer looks for engines started from its own install folder by something other than the app. It never
  stops them: it asks "Claude is using Resink Catalog. Quit Claude completely (also from the taskbar), then click
  Retry." with **Retry** and **Cancel**. A silent install (`/S`) stops with an error and changes nothing. The app
  itself is closed as before; its own engine ends with it, and engines of another install folder do not count
  (`shell/src-tauri/windows/hooks.nsh`).
- **The command line and the app together.** `resink-catalog import`, `backup`, `serve` and `mcp` work while the app
  is open on the same catalog, and the app sees what they import. `restore` and `cleanup` need the catalog to
  themselves; they refuse with "the catalog at ... is open in another program: the Resink Catalog app, ...
  Close it (quit the app) and run restore again".
- **Choosing files and folders, and dropping them.** The engine's page gets exactly one shell function,
  `window.resinkDesktop.pickPath("folder" | "file")`: the system's own open window (files: CSV, Parquet, SQLite),
  the chosen path or `null`. It returns a path, nothing else; the engine reads the file through its own API.
  Files and folders dropped on the window arrive as the window event `resink:paths-dropped` (`detail`: the paths);
  the webview never sees the drop, so a drop cannot navigate the window. How that is kept to the engine's page:
  - IPC from a web page needs a capability that lists its URL. No capability file lists one; the app adds one at
    run time for exactly `http://127.0.0.1:<the engine's port>`, for `pick_path` only (`grant_engine_page`).
  - `pick_path` checks the calling page again (`engine_page`: http, 127.0.0.1, the running engine's port) and the
    drop is delivered only while the window shows that page.
  - Other origins cannot load in the window (see above); the checks let one in through a test hook and show it
    gets no `resinkDesktop` and every command refused ("not allowed by ACL"), as do the start page's commands
    and the dialog and file plugins for the engine's page.
  A person must try once per system: the real open window (it opens over the app, the file types filter,
  Cancel gives `null`), and a real drop of a file and of a folder from the file manager.
- **Single instance.** Opening the app a second time focuses the first window; there is only ever one engine.
- **The same catalog as the command line.** The app uses the default catalog folder (`~/.resink-catalog`, or
  `RESINK_CATALOG_HOME`), so `resink-catalog` commands and MCP clients see the same tables.
- **MCP.** The engine inside the app is also the MCP server: for Claude Code,
  `claude mcp add resink-catalog -- "<engine>" mcp`, where `<engine>` is the path below.
- **Logs.** `desktop.log` (start-up timings and lifecycle, never a URL or the token) and `engine.log` (the engine's
  output after its first line), in the app's log folder: `~/Library/Logs/ai.resink.catalog` (macOS),
  `%LOCALAPPDATA%\ai.resink.catalog\logs` (Windows), `~/.local/share/ai.resink.catalog/logs` (Linux).

Where the engine is installed:

| System | Engine |
| --- | --- |
| macOS | `/Applications/Resink Catalog.app/Contents/Helpers/resink-catalog-engine.app/Contents/MacOS/resink-catalog-engine` |
| Windows | `%LOCALAPPDATA%\Resink Catalog\engine\resink-catalog-engine.exe` |
| Linux | `/usr/lib/Resink Catalog/engine/resink-catalog-engine` |

## Layout

```
desktop/
  engine/build.sh          the engine folder: product wheel + uv.lock libraries (wheels only) -> PyInstaller
  engine/build-tools.txt   the PyInstaller version
  engine/engine.spec       the PyInstaller spec, and the parts of PyArrow the engine never loads, left out
  engine/entry.py          the engine's entry point: the CLI, plus a self-check of the packaged libraries
  shell/                   the Tauri app (Rust in src-tauri/, the start page in ui/)
  build-app.sh             the app around an engine folder: .deb, .app + .dmg, or NSIS
  linux/                   Docker build and test environment for Linux (also used by CI)
  macos/sign.sh            signs every Mach-O file, the engine and the app; does nothing without a certificate
  macos/engine.entitlements  the engine's hardened-runtime entitlements (to be confirmed with a real certificate)
  ci/install-mac.sh        installs a .dmg as a user does (drag to /Applications)
  tests/checks.py          the checks: install, start, import, MCP, quit, killed app or engine, upgrade, token, sizes
  tests/push_check.py      sign in, import Parquet and CSV, push, sign out: the packaged engine and the fake cloud
```

## macOS bundle

```
Resink Catalog.app/Contents/
  MacOS/resink-catalog-desktop             the app (Tauri)
  Helpers/resink-catalog-engine.app/       the engine, a bundle of its own (PyInstaller's macOS layout):
    Contents/MacOS/resink-catalog-engine     its executable
    Contents/Frameworks/                     every library (and Python), linked to the data in Resources
    Contents/Resources/                      every data file, linked to the libraries in Frameworks
  Resources/                               the app's icon only: no code
```

Apple expects code in `MacOS`, `Frameworks` or `Helpers`, never in `Resources`; the engine bundle keeps its symbolic
links (Tauri would copy each one as a second file, so `build-app.sh` nests the engine after Tauri built the app).
Every file can then be signed for distribution, inside out: `desktop/macos/sign.sh` does that with a Developer ID,
the hardened runtime and a secure timestamp, and does nothing without `APPLE_SIGNING_IDENTITY`. No build is signed
or notarised today.

## Build

Needs Node 24, uv, Rust (stable) and the
[Tauri prerequisites](https://v2.tauri.app/start/prerequisites/) of your system.

```sh
desktop/engine/build.sh /tmp/engine-out                         # the engine folder, then its self-check
desktop/build-app.sh /tmp/engine-out app,dmg /tmp/app-out       # macOS; nsis on Windows (Git Bash), deb on Linux
```

On Linux everything runs in Docker instead (no Rust or WebKitGTK on the machine):

```sh
desktop/linux/run.sh            # build in Debian 12, then install the .deb in a clean Debian 12 desktop and check
desktop/linux/run.sh clean      # remove this script's containers, images and volumes (resink-desktop-*)
```

## Checks

`.github/workflows/desktop.yml` builds and checks the app on all three systems when `desktop/`, the engine's
dependencies (`uv.lock`, `pyproject.toml`) or the server start code change, and by hand (workflow_dispatch). It has
read-only permissions, uses no secrets, and every job and step has a timeout. Apple chip runners are sometimes
scarce; a job that is not picked up is rerun at most twice.

`desktop/tests/checks.py` never touches your own catalog: every run uses a fresh `RESINK_CATALOG_HOME`.
