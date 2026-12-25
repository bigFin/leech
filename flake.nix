{
  description = "Leech disk explorer for Linux";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs =
    { self, nixpkgs, ... }:
    {
      packages = nixpkgs.lib.mapAttrs (system: shells: {
        report = nixpkgs.legacyPackages.${system}.writeShellScriptBin "leech-nix-report" ''
          exec ${nixpkgs.legacyPackages.${system}.python3}/bin/python3 -I ${./tools/nix-report.py} "$@"
        '';
        default = import ./package.nix {
          report = self.packages.${system}.report;
          withNixReport = true;
          pkgs = nixpkgs.legacyPackages.${system};
          shell = shells.default;
        };
        without-nix-report = import ./package.nix {
          withNixReport = false;
          pkgs = nixpkgs.legacyPackages.${system};
          shell = shells.default;
        };
      }) self.devShells;
      devShells = nixpkgs.lib.genAttrs [ "x86_64-linux" "aarch64-linux" ] (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          inherit (pkgs) lib;
          llvm = pkgs.llvmPackages;
          wgpu = pkgs.wgpu-native;
          desktopLibraries = with pkgs; [
            wayland
            libxcb
            libxkbcommon
            freetype
            harfbuzz
            fontconfig
            dbus
            vulkan-loader
            wgpu
          ];
          desktopRunpath = lib.makeLibraryPath desktopLibraries;
          desktopSearch = lib.concatMapStringsSep " " (p: "-L${lib.getLib p}/lib") desktopLibraries;

          uiHeaders = {
            glibc = "${lib.getDev pkgs.glibc}/include";
            wayland = "${lib.getDev pkgs.wayland}/include";
            libxcb = "${lib.getDev pkgs.libxcb}/include";
            libxkbcommon = "${lib.getDev pkgs.libxkbcommon}/include";
            freetype = "${lib.getDev pkgs.freetype}/include";
            harfbuzz = "${lib.getDev pkgs.harfbuzz}/include";
            fontconfig = "${lib.getDev pkgs.fontconfig}/include";
            dbus = "${lib.getDev pkgs.dbus}/include";
            dbusArch = "${lib.getLib pkgs.dbus}/lib/dbus-1.0/include";
            webgpu = "${lib.getDev wgpu}/include";
          };
          headerRoots = [
            "clang"
          ]
          ++ builtins.attrNames uiHeaders
          ++ [
            "freetype/freetype2"
            "harfbuzz/harfbuzz"
            "dbus/dbus-1.0"
          ];

          # Blood recognizes headers under the selected compiler's prefix.
          # Copy rather than symlink them so canonical paths stay in that prefix.
          bloodToolchain = pkgs.runCommand "leech-blood-clang" { } ''
            mkdir -p "$out/bin" "$out/include"
            resourceDir="$(${llvm.clang}/bin/clang -print-resource-dir)"
            cp -RL "$resourceDir/include" "$out/include/clang"
            ${lib.concatStringsSep "\n" (
              lib.mapAttrsToList (name: dir: ''cp -RL ${dir} "$out/include/${name}"'') uiHeaders
            )}

            cat > "$out/bin/clang" <<'WRAPPER'
            #!${pkgs.bash}/bin/bash
            # Name the UI libraries even when Blood builds without .deplibs.
            linkFlags=(-fuse-ld=lld ${desktopSearch} -Wl,-rpath,${desktopRunpath})
            linkLibs=(-Wl,--push-state,--no-as-needed -lvulkan -Wl,--pop-state
                      -lwayland-client -lxkbcommon -lxcb -lxcb-randr -lwgpu_native
                      -lharfbuzz -lfontconfig -lfreetype -ldbus-1)
            # The UI emits optional ELF library names with inline assembly.
            # Use its portable branch for those sources and link explicitly.
            uiFlags=()
            uiPatchRoot=
            for arg in "$@"; do
              case "$arg" in
                -c|-S|-E|-M|-MM|-fsyntax-only) linkFlags=(); linkLibs=() ;;
                */linux/*.c) uiFlags=(-U__ELF__) ;;
              esac
              case "$arg" in
                */ba006ec0627757f1e1b53ea642fc2f28ef4b506ee068c5f06714096e9d806da4/linux/shell_linux.c|\
                */ba006ec0627757f1e1b53ea642fc2f28ef4b506ee068c5f06714096e9d806da4/linux/wgpu_linux.c)
                  uiPatchRoot="$(realpath -- "$(dirname -- "$arg")/..")" ;;
              esac
            done
            run=(exec)
            if [[ -n "$uiPatchRoot" ]]; then
              # Patch only Clang's view. Blood still verifies the original pinned
              # dependency; neither its mounted sources nor its cache are edited.
              set -e
              overlay="$(mktemp -d)"
              trap 'rm -rf -- "$overlay"' EXIT
              run=()
              mkdir "$overlay/linux"
              cp "$uiPatchRoot"/linux/{shell_linux.c,ui_linux.h,wgpu_linux.c} "$overlay/linux/"
              chmod u+w "$overlay"/linux/*
              ${pkgs.patch}/bin/patch --batch --forward --fuzz=0 --silent -d "$overlay" -p1 < ${./tools/blood-ui-linux-materials.patch}
              ${pkgs.jq}/bin/jq -n --arg src "$uiPatchRoot/linux" --arg dst "$overlay/linux" '
                {version: 0, "use-external-names": false, roots: [
                  {type: "directory", name: $src, contents: [
                    ("shell_linux.c", "ui_linux.h", "wgpu_linux.c") as $file |
                    {type: "file", name: $file, "external-contents": ($dst + "/" + $file)}
                  ]}
                ]}' > "$overlay/overlay.json"
              uiFlags+=(-ivfsoverlay "$overlay/overlay.json")
            fi
            # Ignore the shell's automatic include flags so the copies win.
            # Nix's Clang adds flags that are unused for syntax-only checks.
            export NIX_CFLAGS_COMPILE=
            "''${run[@]}" ${llvm.clang}/bin/clang -Qunused-arguments -nostdinc -DUI_LINUX_HAS_WGPU=1 \
              ${lib.concatMapStringsSep " " (root: "-isystem @prefix@/include/${root}") headerRoots} \
              "''${uiFlags[@]}" "''${linkFlags[@]}" "$@" "''${linkLibs[@]}"
            WRAPPER
            substituteInPlace "$out/bin/clang" --replace-fail @prefix@ "$out"
            chmod +x "$out/bin/clang"
          '';
        in
        {
          default =
            assert lib.versions.major wgpu.version == "29";
            (pkgs.mkShell.override { stdenv = llvm.stdenv; }) {
              packages = [
                llvm.lld
                pkgs.pkg-config
                (lib.getBin pkgs.glib)
                pkgs.xdg-utils
                pkgs.zenity
                self.packages.${system}.report
              ];
              buildInputs = desktopLibraries;

              BLOOD_CC = "${bloodToolchain}/bin/clang";

            };
        }
      );
    };
}
