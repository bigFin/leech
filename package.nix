{ pkgs, shell }:
let
  inherit (pkgs) lib;
  arm = pkgs.stdenv.hostPlatform.isAarch64;
  blood = pkgs.llvmPackages.stdenv.mkDerivation {
    pname = "blood";
    version = "0.0.23";
    src = pkgs.fetchurl {
      url = "https://github.com/anomalyco/blood/releases/download/v0.0.23/blood-0.0.23-linux-${
        if arm then "arm64" else "x86_64"
      }.tar.gz";
      sha256 =
        if arm then
          "d91624e00ac7560d213b17b6e0e44bd147710971a15a4fbd6985bf6efb506d7e"
        else
          "22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a";
    };
    sourceArchive = pkgs.fetchurl {
      url = "https://codeload.github.com/anomalyco/blood/tar.gz/refs/tags/v0.0.23";
      sha256 = "0c2fd699b09525d0cae2f31167295baea5dd85db3b13fd4337db675c0cb7272c";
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
        outputHash = "sha256-k+nLsBI7OAgTxuKZfwueVd6as89k5TThXZWIOUp1tPQ=";
      }
      ''
        export HOME=$TMPDIR/home XDG_CACHE_HOME=$TMPDIR/cache
        mkdir -p "$HOME" project
        cd project
        cp ${./package.blood} package.blood
        cp ${./package.lock} package.lock
        blood pkg fetch
        mv "$XDG_CACHE_HOME/blood/v1/pkgs" "$out"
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
    mkdir -p "$HOME" "$XDG_CACHE_HOME/blood/v1"
    cp -R ${deps} "$XDG_CACHE_HOME/blood/v1/pkgs"
    chmod -R u+w "$XDG_CACHE_HOME/blood/v1/pkgs"
    blood pkg fetch --offline
    blood build leech.main --release -o leech
  '';
  doCheck = true;
  checkPhase = ''
    blood test
  '';
  installPhase = ''
    install -Dm755 leech $out/bin/leech
    install -Dm644 ${./LICENSE} $out/share/licenses/leech/LICENSE
    install -Dm644 ${./tools/blood-ui.LICENSE} $out/share/licenses/leech/Blood-UI.LICENSE
    install -Dm644 ${./packaging/Leech.svg} "$out/share/icons/hicolor/scalable/apps/leech.svg"
    install -Dm644 ${./packaging/leech.desktop} "$out/share/applications/leech.desktop"
    substituteInPlace "$out/share/applications/leech.desktop" \
      --replace-fail 'Exec=leech %f' "Exec=$out/bin/leech %f"
    wrapProgram $out/bin/leech --prefix PATH : ${
      lib.makeBinPath [
        pkgs.git
        pkgs.glib
        pkgs.xdg-utils
        pkgs.zenity
      ]
    }
  '';
  doInstallCheck = true;
  nativeInstallCheckInputs = [ pkgs.desktop-file-utils ];
  installCheckPhase = ''
    runHook preInstallCheck
    desktop-file-validate "$out/share/applications/leech.desktop"
    test -s "$out/share/icons/hicolor/scalable/apps/leech.svg"
    runHook postInstallCheck
  '';
  meta.mainProgram = "leech";
}
