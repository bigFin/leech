{
  pkgs,
  shell,
  report ? null,
  withNixReport ? (report != null),
}:
assert withNixReport -> report != null;
let
  inherit (pkgs) lib;
  arm = pkgs.stdenv.hostPlatform.isAarch64;
  blood = pkgs.llvmPackages.stdenv.mkDerivation {
    pname = "blood";
    version = "0.0.22";
    src = pkgs.fetchurl {
      url = "https://github.com/anomalyco/blood/releases/download/v0.0.22/blood-0.0.22-linux-${
        if arm then "arm64" else "x86_64"
      }.tar.gz";
      sha256 =
        if arm then
          "2a40114ff137097ea3910351f8859762712af567d5d4387ccf92ed15071da468"
        else
          "f2189452575967f00d754e8a9c67dc6a915f9d8e8110b65514dcf52547e20b7b";
    };
    sourceArchive = pkgs.fetchurl {
      url = "https://codeload.github.com/anomalyco/blood/tar.gz/refs/tags/v0.0.22";
      sha256 = "1jqg9yfax4ajikpqa42iwbsgckm25dxrr3fyh911gq6cfrh12ppa";
    };
    dontUnpack = true;
    dontFixup = true;
    dontStrip = true;
    installPhase = ''
      mkdir -p $out/bin
      tar xf $src -C $out/bin blood
      patchelf --set-interpreter ${pkgs.stdenv.cc.bintools.dynamicLinker} $out/bin/blood
      # The precompiled standard library is tied to the original ELF image.
      export HOME=$TMPDIR/home
      export BLOOD_CC=${pkgs.llvmPackages.clang}/bin/clang
      mkdir -p "$HOME" compiler-src
      tar xf $sourceArchive --strip-components=1 -C compiler-src
      cd compiler-src
      $out/bin/blood build --std-store $out/bin/std-store
    '';
    nativeBuildInputs = [
      pkgs.patchelf
      pkgs.llvmPackages.clang
    ];
  };
  deps =
    pkgs.runCommand "leech-blood-deps"
      {
        nativeBuildInputs = [
          blood
          pkgs.git
          pkgs.cacert
        ];
        outputHashMode = "recursive";
        outputHash = "sha256-qbcXmrfDfL/abhWmrlpQ/Bqd+kmjXRWbaESzAvJMqas=";
      }
      ''
        export HOME=$TMPDIR/home XDG_CACHE_HOME=$TMPDIR/cache
        mkdir -p "$HOME"
        cp ${./package.blood} package.blood
        cp ${./package.lock} package.lock
        blood pkg fetch
        mv "$XDG_CACHE_HOME/blood/pkgs" "$out"
        rm -rf "$out/git" "$out/ffi-symbols"
      '';
in
pkgs.llvmPackages.stdenv.mkDerivation {
  pname = "leech";
  version = "unstable";
  src = lib.cleanSourceWith {
    src = ./.;
    filter = p: t: t == "regular" && (lib.hasSuffix ".blood" p || baseNameOf p == "package.lock");
  };
  nativeBuildInputs = [
    blood
    pkgs.llvmPackages.lld
    pkgs.makeWrapper
    pkgs.git
  ];
  BLOOD_CC = shell.BLOOD_CC;
  buildPhase = ''
    export HOME=$TMPDIR/home XDG_CACHE_HOME=$TMPDIR/cache
    mkdir -p "$HOME" "$XDG_CACHE_HOME/blood"
    cp -R ${deps} "$XDG_CACHE_HOME/blood/pkgs"
    chmod -R u+w "$XDG_CACHE_HOME/blood/pkgs"
    blood pkg fetch --offline
    blood build leech.main --release -o leech
  '';
  doCheck = true;
  checkPhase = ''
    blood test
    ${lib.optionalString withNixReport ''
      cp ${./tools/nix-report.py} nix-report.py
      cp ${./tools/test_nix_report.py} test_nix_report.py
      ${pkgs.python3}/bin/python3 -B -m unittest test_nix_report
    ''}
  '';
  installPhase = ''
    install -Dm755 leech $out/bin/leech
    install -Dm644 ${./LICENSE} $out/share/licenses/leech/LICENSE
    install -Dm644 ${./tools/blood-ui.LICENSE} $out/share/licenses/leech/Blood-UI.LICENSE
    wrapProgram $out/bin/leech --prefix PATH : ${
      lib.makeBinPath (
        lib.optionals withNixReport [ report ]
        ++ [
          pkgs.coreutils
          pkgs.git
          pkgs.glib
          pkgs.xdg-utils
          pkgs.zenity
        ]
      )
    }
  '';
  meta.mainProgram = "leech";
}
