# Leech 🩸

**[Explore the interactive disk map →](https://leech-mac.vercel.app/)**

A native disk explorer written with [Blood](https://github.com/anomalyco/blood). Leech uses Metal on macOS, Vulkan on Linux and Direct3D 12 on Windows.

## Install with Homebrew

On macOS 15 or later, the [formula](https://github.com/cyriltovena/homebrew-tap) provides the app and the terminal command for Intel and Apple silicon. Quit Leech and its menu bar helper before you switch. If you installed the cask, run `brew uninstall --cask cyriltovena/tap/cyriltovena-leech` first. Move any manual copy out of Applications.

```sh
brew install cyriltovena/tap/leech && leech --link-app
```

Open Leech from your Applications folder, Raycast or Spotlight. The link in `~/Applications` follows upgrades and never replaces an existing app. If you already use the formula, upgrade it and run `leech --link-app` once.

Run `leech "$HOME"` to scan your home folder or `leech /` for **This Mac**. macOS can restrict access to some folders. Leech reports skipped folders. Press **⌘R** to rescan.

The Mac app has an ad hoc signature and no Apple notarization. macOS can block the first launch.

- **Upgrade** — Quit Leech and its menu bar helper. Run `brew update`, then `brew upgrade cyriltovena/tap/leech`.
- **Uninstall** — Turn off **Start at login** and quit both processes. Run `leech --unlink-app && brew uninstall cyriltovena/tap/leech`.

<details>
<summary><strong>Alternative: install the app only</strong></summary>

Use `brew install --cask cyriltovena/tap/cyriltovena-leech` for a copy in `/Applications` without the terminal command. Choose just one method. Use `brew upgrade --cask cyriltovena/tap/cyriltovena-leech` to update or `brew uninstall --cask cyriltovena/tap/cyriltovena-leech` to remove it.

</details>

## Mac updates

In the map window, choose **Leech → Check for Updates…** to see the latest stable [GitHub release](https://github.com/cyriltovena/leech/releases) and its plain-text notes. [Transfusion](https://github.com/cyriltovena/transfusion) checks the running copy. No scan data goes to GitHub. [View the update panel](docs/updates.png).

For a verified Homebrew install, Leech checks the cask or formula with `brew info` when a newer release exists. **Install Update** uses Homebrew only if the unpinned package matches the release. A separately signed direct app can use Sparkle. Loose binaries, pinned packages and unsupported apps keep the release link.

Updates are manual by default. Select **Automatically install updates when Leech is idle** to check when the map opens and daily while it stays open. Clear the checkbox to stop future automatic updates. Leech waits for scans, worktree checks and cleanup before it starts an install or restart. Choose **Update Ready… → Restart Leech** when you are ready.

## Mac menu bar

Choose **Leech → Show Leech in Menu Bar**, or run `leech --menu-bar`. Click the drop to check the free space on your startup disk. [View the panel](docs/menu-bar.png). The value refreshes once a minute, when the Mac wakes and when you open the panel. You can close the map without stopping the menu bar.

- **Scan now** scans **This Mac** once, using the same data volume as `leech /`. You can cancel the scan. A completed **This Mac** map scan also updates the estimate. Scans of individual folders leave it unchanged. Opening the panel never starts a scan.
- **Cleanup estimate** counts suggested folders before map filters. The meter shows used space in burgundy, the cleanup estimate in bright red and free space in white. It excludes personal selections, Git worktrees and the Trash. A partial scan missed some paths. The estimate can differ from the space you recover.
- **Review in Leech** opens the **This Mac** map. Moving items to the Trash clears the old estimate. Emptying the Trash is separate.
- **Start at login** is optional in the packaged app. **Quit menu bar** stops the current session.

Leech stores only the summary, the scan time and a free space reading in `~/Library/Application Support/com.github.cyriltovena.leech`. It suggests a new scan if available space drops by at least 10 GB. It never schedules a background disk scan.

## Linux with Nix

From this checkout, run the graphical explorer or print a scan summary:

```sh
nix run .
nix run . -- "$HOME" --time
```

Leech starts in your home directory. If it is unavailable, Leech starts at the filesystem root. An explicit path takes priority.

Use **Folder…** (`Ctrl+O`) to choose a directory, **Home** to return to your home directory, or **Volumes** to scan a different mount. The picker uses Zenity. **Reveal** asks the desktop file manager to select the item and falls back to opening its parent.

The flake supplies Blood 0.0.23, Clang, wgpu-native and the desktop tools. The graphical view needs a Vulkan driver and a Wayland or X11 session. On x86-64 the Blood compiler requires x86-64-v3. Tested on x86-64 NixOS with Wayland.

The Nix build enables liquid tiles and the 3D view through Vulkan. If a material cannot load, Leech falls back to flat tiles or hides the 3D control. The flake applies `tools/blood-ui-linux-materials.patch` to the pinned Blood UI at compile time. Use `nix develop` for local builds; the stock Linux UI lacks the material registration function. Scans count allocated blocks, skip mounted subdirectories and do not follow directory symlinks. Scan each mounted volume separately. Reflinks can count more than once. The desktop actions use xdg-open and GIO Trash.

The Linux scan lists the Nix store, Cargo registry and Git downloads, Flatpak installations and common distribution package caches for inspection. These totals include installed software and shared data. Leech disables Trash for those trees and their enclosing caches. Use the owning package manager to check what can be removed.

For local development with Blood 0.0.23 already installed, run `nix develop`, then `blood pkg fetch` and `blood test`.

To smoke-test the packaged renderer without a desktop session, run:

```sh
nix build
python3 tools/linux-smoke.py result/bin/leech
```

The smoke needs Python 3 and a Vulkan driver. To use Mesa's software driver (Lavapipe), set `VK_DRIVER_FILES` to the path of its `lvp_icd` JSON file before running the script. The script checks scan totals and the 2D cleanup tile, then opens 3D on a second sample and verifies cutaway shading rather than just a complete frame.

### Optional Cachix binary cache

Leech builds from source by default and does not configure or trust any Cachix cache. If your repository maintainer publishes a cache, get its URL and signing public key from a source you trust. To opt in, add both to your Nix configuration (replace the placeholders and keep your existing entries):

```conf
extra-substituters = https://<cache-name>.cachix.org
extra-trusted-public-keys = <cache-signing-public-key>
```

On a multi-user Nix installation, ask your administrator to add these to the daemon configuration if your user cannot set them. A cache hit requires the same `x86_64-linux` package output and locked dependencies as a published build. If that output is not cached, `nix run .` can still build it locally.

To publish from your own repository, create a Cachix cache you control and a write token scoped to that cache. In GitHub's Actions settings, set the repository variable `LEECH_CACHIX_CACHE` to the cache name (not a URL) and the repository secret `CACHIX_AUTH_TOKEN` to the token. Only enable this in a repository where you trust the people who can push to `main` or edit workflows.

The Linux workflow uploads the tested package and its runtime dependencies only after a successful build and scan/Vulkan smoke test on a push to `main` or a manual **Linux** run from `main`. Pull requests, tags and other branches do not publish. Leave the variable unset or remove it to disable publication; when it is set, a missing token or failed upload fails the workflow.

## Windows preview

Use Windows 10 or 11 on a processor that supports x86-64-v3; AVX2 alone is not sufficient. Extract the Windows zip from [Releases](https://github.com/cyriltovena/leech/releases). Open **Leech.exe** to scan your user profile. If the profile is unavailable, Leech starts on the system drive. The preview is unsigned. If Windows reports a missing VCRUNTIME140.dll, install the [Microsoft Visual C++ x64 runtime](https://aka.ms/vc14/vc_redist.x64.exe).

Choose **This PC** to see drives, **Folder…** (`Ctrl+O`) to start at the current folder, or **Home** to return to your profile. Select a drive or folder and click **Scan**. Leech keeps your current map if you cancel or the folder is inaccessible. You can also drag a folder onto the executable or pass a path in PowerShell.

```powershell
.\Leech.exe "D:\Projects"
```

The Windows preview includes the live map, the 3D view, search, filters, worktree inspection and **Show in File Explorer**. It skips reparse points and offline placeholders. The sizes are logical file lengths, so sparse files and hard links can inflate totals. Review files in Explorer. Leech does not delete files on Windows. The map compiles its shaders with the `d3dcompiler_47.dll` that ships with Windows. If that fails, Leech draws flat tiles or hides the 3D control.

For an unprotected, tagged cache already in the scan, a local Cargo project’s `build.target-dir` can identify a direct child of the project or its parent as a Rust build. Names must match exactly. The directory may be shared. Leech does not follow the configured path or infer past environment or command-line overrides.

## Explore your disk

Leech draws the disk as it scans. Larger tiles use more space. Red shows folders worth a closer look, such as build output, package caches and local model downloads. On the flat map, file extensions set the glass color. Videos use plum, images use rose, audio uses violet, archives and disk images use amber, and documents use taupe. Other files and folders use neutral glass. These colors do not affect cleanup.

On macOS and Windows, move the pointer over a file to light up the veins in the glass. The footer shows the path and size of the tile under the pointer.

![Leech flat map with sample files and three folders to review](docs/treemap.jpg)

Switch to **3D** to follow a large file through its parent folders. Each layer has its own size scale.

![Leech showing the path from a sample workspace to node_modules](docs/leech.png)

## Find and review files and folders

- Search by path or category. Combine categories with size and age filters. **Matches only** resizes the map to show the results.
- Click a file or a folder title to inspect it. Double-click a folder to enter it. Press Escape to clear your selection or go up a level.
- On macOS, right-click or Control-click for the context menu. **Open** enters a folder in Leech. The sidebar **Open** button (⌘O) opens it in Finder. **Reveal** selects the item in Finder. **Copy Path** (⌥⌘C) copies the full path.
- On the macOS **All files** map, ⌘-click to add or remove items. Select a folder or its contents, never both. Press Delete or choose **Move to Trash…** to review paths and the total size. Use **Back** to edit the list. Only the final confirmation moves items.
- Manual cleanup covers eligible local folders and large files in your home folder. A folder includes all its contents. Leech blocks system locations, standard home folders themselves, hidden paths, app bundles, detected Git checkouts, shared files and incomplete folders. Use Xcode to manage simulator runtimes.

![Leech showing a folder and a file in the cleanup review](docs/review.jpg)

- In **Cleanup**, check multiple folders across pages. In 3D, open **Review folders** first. Select **Review** to see the paths and combined size. Use **Back** to edit the selection.
- Click **This Mac** to clear the file trace and return to the root. Drag the 3D map to turn it.

**Check each path before you move it.** Leech uses file and folder names to identify cleanup candidates. A match can still contain files you need. On macOS, the confirmation moves the selected files or folders to the Trash. Each move can succeed or fail independently. Leech never empties the Trash. The size estimate can differ from the space you recover.

## Git worktrees

Worktrees are for inspection only. Run Git checks only on repositories you trust. Local checks use cached remote information. The optional GitHub check uses an authenticated `gh` CLI to look up the commit and pull requests on GitHub. Leech does not fetch, push or remove worktrees.

## Build for Windows

Use Blood 0.0.23 on Linux or macOS to generate the Windows build files.

```sh
blood pkg fetch
blood build leech.main --release --emit-ir --target x86_64-pc-windows-msvc -o ir-win
```

Copy the Blood distribution license and notices into that directory as shown in the [Windows workflow](.github/workflows/windows.yml). Transfer the directory and checkout to Windows. Run `./tools/windows.ps1` in PowerShell 7 with Clang, LLD and the Visual Studio C++ tools. The script builds the app and tests a scan and two Direct3D frames, one of them in 3D.

The pinned Blood UI has no custom Direct3D shaders. The script applies `tools/blood-ui-windows-materials.patch` to the copy of the UI sources in `ir-win` before it compiles them. The patch is specific to the pinned revision, so review it when you upgrade Blood. A plain `blood build` on Windows skips the patch and draws flat tiles.

## Build for macOS

Use an Apple silicon Mac with macOS 15 or later, Xcode Command Line Tools 16.3 or later and [Blood](https://blood-lang.org). The project pins Blood 0.0.23 and the UI library revision.

```sh
git clone https://github.com/cyriltovena/leech.git
cd leech
export BLOOD_TOOLCHAIN=0.0.23
blood pkg fetch
blood build leech.main --release -o leech
./leech "$HOME"
```

## Build a local macOS app

The package script builds a universal app for Intel and Apple silicon Macs on macOS 15 or later. Run it on Apple silicon.

```sh
BLOOD_TOOLCHAIN=0.0.23 ./scripts/package-macos.sh
mkdir -p "$HOME/Applications"
mv -i dist/Leech.app "$HOME/Applications/"
```

For upgrades, quit Leech and replace the previous app in Finder. Press **⌘Space** and type **Leech** to open it. Launching without a folder starts the This Mac scan. To scope a scan, use `open -n "$HOME/Applications/Leech.app" --args "$HOME/Documents"`.

Pass an existing macOS release executable to preserve its architectures and skip compilation, for example `./scripts/package-macos.sh ./leech`. The app is ad hoc signed for local use. Public distribution requires separate signing and notarization for normal Gatekeeper acceptance.

## Development

```sh
blood test
blood check
blood lint
```

Run `./leech "$HOME" --time` to print scan statistics without opening a window. The optional `--render` mode writes raw BGRA frames to standard output. Use sample folders for recordings because paths and file names are visible.

[MIT license](LICENSE)

## Homebrew release

Set `VERSION` in `updates.blood` for both the standalone binary and the app bundle. Run `./scripts/release-macos.sh` on Apple silicon with the pinned Blood toolchain. Set `BLOOD_ROOT` to its install directory if needed. Attach both universal archives (the CLI and the separate `-app.tar.gz` bundle) and both checksums from `dist/` to the matching stable GitHub release. The formula and cask both use the app archive. The CLI archive is available for standalone use. The tap checks for updates twice an hour.

Keep both Homebrew archives free of Sparkle and the Transfusion plug-in. For a direct distribution, use [Transfusion’s separate staging and signing steps](https://github.com/cyriltovena/transfusion/tree/v0.1.0-alpha.9#release-automation-for-direct-apps) on a copy of `dist/Leech.app` with repository `cyriltovena/leech`. Keep the direct ZIP and signed feed separate from the tap archives.
