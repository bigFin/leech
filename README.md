# Leech 🩸

A native disk explorer built with [Blood](https://github.com/anomalyco/blood). Leech uses Metal on macOS, Vulkan on Linux and Direct3D 12 on Windows.

## Install with Homebrew

On an Apple silicon Mac with macOS 15 or later, install Leech and scan your home folder.

```sh
brew install cyriltovena/tap/leech
leech "$HOME"
```

Pass a folder to limit the scan. Use `leech /` for **This Mac**. macOS can restrict access to some folders. Leech reports skipped folders. Press **⌘R** to rescan.

The [Homebrew formula](https://github.com/cyriltovena/homebrew-tap) installs a prebuilt command with an ad hoc signature. The binary has no Apple notarization.

## Linux with Nix

From this checkout, run the graphical explorer or print a scan summary:

```sh
nix run . -- "$HOME"
nix run . -- "$HOME" --time
```

Use **Folder…** (`Ctrl+O`) to choose a directory, **Home** to return to your home directory, or **Volumes** to scan a different mount. The picker uses Zenity. **Reveal** asks the desktop file manager to select the item and falls back to opening its parent.

The flake supplies Blood 0.0.22, Clang, wgpu-native and the desktop tools. The graphical view needs a Vulkan driver and a Wayland or X11 session. On x86-64 the Blood compiler requires x86-64-v3. Tested on x86-64 NixOS with Wayland.

The Nix build enables liquid tiles and the 3D view through Vulkan. If a material cannot load, Leech falls back to flat tiles or hides the 3D control. The flake applies `tools/blood-ui-linux-materials.patch` to the pinned Blood UI at compile time. Use `nix develop` for local builds; the stock Linux UI lacks the material registration function. Scans count allocated blocks, skip mounted subdirectories and do not follow directory symlinks. Scan each mounted volume separately. Reflinks can count more than once. The desktop actions use xdg-open and GIO Trash.

The Linux scan lists the Nix store, Cargo registry and Git downloads, Flatpak installations and common distribution package caches for inspection. These totals include installed software and shared data. Leech disables Trash for those trees and their enclosing caches. Use the owning package manager to check what can be removed.

For local development with Blood 0.0.22 already installed, run `nix develop`, then `blood pkg fetch` and `blood test`.

### Compare folders and scan over SSH

On Linux, choose **Split** and load a second folder or volume on the right. **Shared scale** sizes the maps in proportion to their contents. Select a file or folder to copy it to the folder open in the other pane. Leech verifies the copy before making it visible, refuses to overwrite an existing target, and leaves the source in place. Moving is disabled. Package-managed paths are not eligible for copy. Copy is not a full filesystem backup: it does not promise to preserve hard links or all metadata.

Use **Remote…** to scan a host that already has Leech installed, or launch with `leech --ssh user@host:/path`. The connection uses your SSH configuration in batch mode. Remote scans are read-only: they cannot start local cleanup, copies, or split comparisons. Recent-file filters also work in a remote scan.

### Inspect Nix storage

Select **Nix store** in the search row to see what keeps store paths alive. **Refresh** (Ctrl+R) takes a new snapshot. **Back to map** (Esc) returns to the same search. The report covers the local store regardless of the folder on the map. It uses the host’s Nix commands and never deletes a generation or runs a collection.

```sh
nix run .#report
nix run .#report -- --all
nix run .#report -- --json
```

A closure includes its dependencies, so adding closure sizes counts shared paths repeatedly. The report uses Nix archive (NAR) sizes. Actual disk space freed depends on filesystem allocation, compression, and hard links. A generation can be old and still be needed for rollback or kept alive by other roots. Reports may include local paths; review them before sharing.

### What if I removed a Nix root?

Open **Nix store → What if?** and select old generations or persistent root links. Search and page through the list without losing your selection. **Selected** shows just your choices. Optionally enter a package name or store path, then select **Preview**. Use **Edit selection** to compare another combination. Refresh clears the selection.

The preview counts each path once and subtracts everything reachable from remaining roots. Another link to the same target can keep an entire closure alive. The result estimates newly unrooted NAR bytes, separate from garbage already eligible for collection. Nix retention settings and processes can affect actual collection. The preview never modifies the store. It skips active and unverified generations and rejects stale selections.

Use **Show on map** to highlight paths the preview would free. Build `.#without-nix-report` if you do not want to bundle the report helper.

For the full list of paths, repeat `--exclude-root` with the exact aliases from your report. Replace these example generation numbers with your own:

```sh
nix run .#report -- --exclude-root /nix/var/nix/profiles/system-10-link \
  --exclude-root /nix/var/nix/profiles/system-11-link --why bash --all
nix run .#report -- --why bash --json
```

## Windows preview

Use Windows 10 or 11 on a processor that supports x86-64-v3; AVX2 alone is not sufficient. Extract the Windows zip from [Releases](https://github.com/cyriltovena/leech/releases). Open **Leech.exe** to scan your user profile. The preview is unsigned. If Windows reports a missing VCRUNTIME140.dll, install the [Microsoft Visual C++ x64 runtime](https://aka.ms/vc14/vc_redist.x64.exe). You can also drag a folder onto the executable or use PowerShell.

```powershell
.\Leech.exe "D:\Projects"
```

The Windows preview includes the live flat map, search, filters, worktree inspection and **Show in File Explorer**. It skips reparse points and offline placeholders. The sizes are logical file lengths, so sparse files and hard links can inflate totals. Review files in Explorer. Leech does not delete files on Windows. The 3D view requires macOS or the Linux Vulkan build.

## Explore your disk

Leech draws the disk as it scans. Larger tiles use more space. Red shows folders worth a closer look, such as build output, package caches and local model downloads. Switch to **3D** to follow a large file through its parent folders. Each layer has its own size scale.

![Leech showing the path from a sample workspace to node_modules](docs/leech.png)

## Find and review folders

- Search by path or category. Combine categories with size and age filters. **Matches only** resizes the map to show the results.
- Click a folder to inspect it. On macOS, use **Open** (⌘O) to browse its contents in Finder, **Reveal** to select it in its parent folder, or **Copy Path** (⌥⌘C) to copy its full path. With no item selected, the shortcuts use the current map folder.
- In **Cleanup**, check multiple folders across pages. In 3D, open **Review folders** first. Select **Review** to see the paths and combined size. Use **Back** to edit the selection.
- Click **This Mac** to clear the file trace and return to the root. Drag the 3D map to turn it.

**Check each path before you move it.** Leech uses file and folder names to identify cleanup candidates. A match can still contain files you need. The confirmation moves the selected folders to the macOS Trash. Each move can succeed or fail independently. Leech never empties the Trash. The size estimate can differ from the space you recover.

## Git worktrees

Worktrees and individual large files are for inspection only. Run Git checks only on repositories you trust. Local checks use cached remote information. The optional GitHub check uses an authenticated `gh` CLI to look up the commit and pull requests on GitHub. Leech does not fetch, push or remove worktrees.

## Build for Windows

Use Blood 0.0.22 on Linux or macOS to generate the Windows build files.

```sh
blood pkg fetch
blood build leech.main --release --emit-ir --target x86_64-pc-windows-msvc -o ir-win
```

Copy the Blood distribution license and notices into that directory as shown in the [Windows workflow](.github/workflows/windows.yml). Transfer the directory and checkout to Windows. Run `./tools/windows.ps1` in PowerShell 7 with Clang, LLD and the Visual Studio C++ tools. The script builds the app and tests a scan and a Direct3D frame.

## Build for macOS

Use an Apple silicon Mac with macOS 15 or later, Xcode Command Line Tools 16.3 or later and [Blood](https://blood-lang.org). The project pins Blood 0.0.22 and the UI library revision.

```sh
git clone https://github.com/cyriltovena/leech.git
cd leech
blood pkg fetch
blood build leech.main --release -o leech
./leech "$HOME"
```

## Build a local macOS app

With the prerequisites above, run these commands from the repository root.

```sh
./scripts/package-macos.sh
mkdir -p "$HOME/Applications"
mv -i dist/Leech.app "$HOME/Applications/"
```

For upgrades, quit Leech and replace the previous app in Finder. Press **⌘Space** and type **Leech** to open it. Launching without a folder starts the This Mac scan. To scope a scan, use `open -n "$HOME/Applications/Leech.app" --args "$HOME/Documents"`.

Pass an existing arm64 release executable to the script to skip compilation, for example `./scripts/package-macos.sh ./leech`. The app is ad hoc signed for local use. Public distribution requires separate signing and notarization for normal Gatekeeper acceptance.

## Development

```sh
blood test
blood check
blood lint
```

Run `./leech "$HOME" --time` to print scan statistics without opening a window. The optional `--render` mode writes raw BGRA frames to standard output. Use sample folders for recordings because paths and file names are visible.

[MIT license](LICENSE)
